"""R01 staging integration with a mock provider, never a real supplier outage."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import re
import secrets
import time

try:
    from .realtime_acceptance_cancel import Probe
    from .realtime_acceptance_faults import _failed_turn, _tail
    from .realtime_r01_provider_fixture import R01ProviderFixture, validate_host
except ImportError:
    from realtime_acceptance_cancel import Probe
    from realtime_acceptance_faults import _failed_turn, _tail
    from realtime_r01_provider_fixture import R01ProviderFixture, validate_host


@dataclass(frozen=True)
class Configuration:
    key: str = field(repr=False)
    token: str = field(repr=False)
    port: int
    host: str = "127.0.0.1"


def preflight(*, mode, confirmed, api_key, reserved_keys, token, port, require, host="127.0.0.1"):
    require(mode == "staging" and confirmed == 1,
            "r01_fixture_route_unconfirmed", blocked=True)
    require(isinstance(api_key, str) and re.fullmatch(r"od_sk_[A-Za-z0-9_-]{4,512}",api_key)
            and api_key not in {k for k in reserved_keys if k},
            "r01_dedicated_fixture_app_key_required", blocked=True)
    require(isinstance(token,str) and re.fullmatch(r"od_fixture_[0-9a-f]{64}",token)
            and len(set(token.removeprefix("od_fixture_")))>=8, "r01_fixture_token_required", blocked=True)
    require(type(port) is int and 1024 <= port <= 65535, "r01_fixture_port_invalid", blocked=True)
    require(validate_host(host), "r01_fixture_host_invalid", blocked=True)
    return Configuration(api_key,token,port,host)


class PeerProbe(Probe):
    def __init__(self, fixture, require):
        super().__init__(asyncio.Event())
        self.fixture, self.require = fixture, require
        self.prefix_observed = False

    def observe_text(self, accumulated):
        require = self.require
        if not self.prefix_observed:
            require(self.fixture.peer_prefix.startswith(accumulated),
                    "r01_peer_prefix_mismatch")
            if accumulated == self.fixture.peer_prefix:
                require(self.fixture.peer_observed(),"r01_fixture_peer_proof_missing")
                self.prefix_observed = True


async def run_case(runner, ev, api):
    req=api.require
    conf=runner.r01_config
    cfg={**api.SESSION_CONFIG,"max_output_tokens":64,"input_modalities":["text"]}
    fixture=R01ProviderFixture(conf.token,marker=secrets.token_hex(16),port=conf.port,host=conf.host)
    ev.checks["scope"]="deployed_gateway_native_worker_controlled_mock_provider"
    try:
        async with fixture:
            async with runner.session(ev,key=conf.key,session_config=cfg) as a:
                a.strict_cancel_tail=True
                cap=a.session_readback.get("max_output_tokens", a.session_readback.get("max_tokens"))
                req(type(cap) is int and 0<cap<=64,
                    "r01_output_cap_unconfirmed",blocked=True)
                sid=a.session_id
                # An unverified route can only receive this one limited synthetic
                # generation. No fault stimulus until fixture and client proof.
                probe=Probe(asyncio.Event())
                await a.turn(fixture.probe_prompt,fixture.probe_answer,probe=probe)
                req(fixture.probe_observed(),"r01_fixture_route_proof_missing",blocked=True)
                ev.checks["authenticated_fixture_route_observed"]=True
                async with runner.session(ev,key=conf.key,session_config=cfg) as b:
                    b.strict_cancel_tail=True
                    require_cap=b.session_readback.get("max_output_tokens", b.session_readback.get("max_tokens"))
                    req(type(require_cap) is int and 0<require_cap<=64,
                        "r01_output_cap_unconfirmed",blocked=True)
                    req(a.session_id!=b.session_id,"r01_duplicate_session")
                    peer=PeerProbe(fixture,req)
                    df=asyncio.create_task(_failed_turn(runner,ev,api,a,prompt=fixture.fault_prompt,expect_no_delta=True))
                    pb=asyncio.create_task(b.turn(fixture.peer_prompt,fixture.peer_answer,probe=peer))
                    fault_at=None
                    try:
                        # Observe either result promptly. Peer cannot finish
                        # before correlated failure: fixture holds its suffix.
                        completed,_=await asyncio.wait((df,pb),return_when=asyncio.FIRST_COMPLETED)
                        req(df in completed and pb not in completed,
                            "r01_peer_or_fault_order_invalid")
                        df.result()
                        fault_at=time.monotonic()
                        req(peer.prefix_observed and peer.first_delta is not None
                            and peer.terminal_at is None and peer.first_delta<fault_at,
                            "r01_concurrent_peer_not_observed")
                        req(fixture.fault_observed(),"r01_fixture_fault_proof_missing")
                        await asyncio.gather(pb,_tail(a,api))
                    finally:
                        for task in (df,pb):
                            if not task.done(): task.cancel()
                        await asyncio.gather(df,pb,return_exceptions=True)
                    req(peer.terminal_status=="completed" and peer.last_delta>fault_at
                        and peer.terminal_at>peer.last_delta, "r01_peer_did_not_survive")
                    ev.checks["peer_stream_survived_fault"]=True
                    recovery=Probe(asyncio.Event())
                    await a.turn(fixture.recovery_prompt,fixture.recovery_answer,probe=recovery)
                    req(a.session_id==sid and ev.events["session.created"]==2
                        and ev.events["session.updated"]==2, "r01_session_reopened")
                    req(recovery.response_id not in (peer.response_id,probe.response_id)
                        and len(runner.responses)>=4, "r01_reused_response")
                    ev.checks["same_socket_recovered"]=True
                    ev.checks["no_late_output_observed"]=True
        req(fixture.assert_complete(),"r01_fixture_evidence_incomplete")
        ev.checks["controlled_provider_fault_verified"]=True
    finally:
        ev.checks["fixture_proof"]=fixture.summary()
        ev.checks["real_supplier_fault_verified"]=False
