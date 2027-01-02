"""Paired with test-cluster-transport.sh. Only run in its disposable network."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import numpy as np
import torch
import yaml
import zmq
from vllm.utils.network_utils import get_open_ports_list
from vllm.v1.engine.core import EngineCoreProc
from vllm.v1.serial_utils import MsgpackDecoder, MsgpackEncoder
from vllm_omni.config.resolver import resolve_omni_config
from vllm_omni.distributed.omni_coordinator.messages import ReplicaStatus
from vllm_omni.distributed.omni_coordinator.omni_coord_client_for_hub import OmniCoordClientForHub
from vllm_omni.distributed.omni_coordinator.omni_coord_client_for_stage import OmniCoordClientForStage
from vllm_omni.distributed.omni_coordinator.omni_coordinator import OmniCoordinator
from vllm_omni.engine import OmniEngineCoreOutput, OmniEngineCoreOutputs, OmniEngineCoreRequest
from vllm_omni.engine import stage_engine_startup as startup

from omniduplex_native import cascade, cluster_config as cfg, cluster_registry as cr
from omniduplex_native.stage_capacity_contract import install_head_worker_budget


def endpoint(stack, ctx, kind, address, *, bind):
    sock = stack.enter_context(ctx.socket(kind))
    sock.linger = 1000
    sock.sndtimeo = sock.rcvtimeo = 60000
    if bind:
        sock.bind(address)
    else:
        sock.connect(address)
    return sock


def send_request(tx, rx, sid, rid):
    peer, ready = tx.recv_multipart()
    assert ready == b""
    token = os.urandom(16).hex()
    # Force the out-of-band tensor and ndarray paths on both sides.
    tensor = torch.randn(2048, 64)
    ids = np.arange(8192, dtype=np.int32)
    req = OmniEngineCoreRequest(request_id=token, prompt_token_ids=ids, mm_features=None, sampling_params=None,
                                pooling_params=None, arrival_time=time.time(), lora_request=None,
                                cache_salt=None, data_parallel_rank=None, prompt_embeds=tensor)
    encoded = MsgpackEncoder().encode(req)
    assert len(encoded) >= 2
    tx.send_multipart([peer, *encoded])
    raw = MsgpackDecoder(OmniEngineCoreOutputs).decode(rx.recv_multipart())
    result, = raw.outputs
    assert result.request_id == token and result.new_token_ids == [sid, rid]
    torch.testing.assert_close(result.multimodal_output["sample"], tensor.add(1), rtol=0, atol=0)
    tx.send_multipart([peer, b"ok"])


def receive_request(tx, rx, sid, rid):
    rx.send(b"")
    data = rx.recv_multipart()
    req = MsgpackDecoder(OmniEngineCoreRequest).decode(data)
    assert req.prompt_embeds.shape == (2048, 64)
    np.testing.assert_array_equal(req.prompt_token_ids, np.arange(8192))
    out = OmniEngineCoreOutput(request_id=req.request_id, new_token_ids=[sid, rid],
                               multimodal_output={"sample": req.prompt_embeds.add(1)})
    tx.send_multipart(MsgpackEncoder().encode(OmniEngineCoreOutputs(outputs=[out])))
    assert rx.recv() == b"ok"


def wait_for_heartbeat(hub, sid, addr):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        peers = hub.get_replicas_for_stage(sid).replicas
        if any(r.status == ReplicaStatus.UP and r.input_addr == addr for r in peers):
            return
        time.sleep(.05)
    raise TimeoutError(f"Missing Stage {sid} heartbeat")


def run(node, mode, ctx):
    os.environ["_OD_CLUSTER_PIPELINE"] = mode
    data = cfg.read()
    spec = data["pipelines"][mode]
    slots = cfg.placements(data, mode)
    head = data["nodes"][spec["head"]]["address"]
    profile = yaml.safe_load(Path("/" + mode + ".yaml").read_text())
    os.environ["_OD_CLUSTER_DOMAIN"] = cfg.domain(data, mode)
    os.environ["_OD_CLUSTER_PROFILE"] = cfg.apply_profile(profile, data, mode)
    path = Path("/tmp/profile.yaml")
    path.write_text(yaml.safe_dump(profile, sort_keys=False))
    resolved = resolve_omni_config(
        "Qwen/Qwen3-ASR-0.6B" if mode == "cascade" else "openbmb/MiniCPM-o-4_5",
        trust_remote_code=True, deploy_config_path=str(path), cli_overrides={}, stage_overrides={},
        strategy_config_path=None)
    options = dict(omni_master_address=head, omni_master_port=spec["master_port"])
    # Run the pinned engine startup handshake without constructing a GPU
    # executor. The Head owns no EngineCore locally.
    cpu = SimpleNamespace(cache_config=None, parallel_config=SimpleNamespace(
        data_parallel_size=1, data_parallel_size_local=0, data_parallel_rank=0,
        data_parallel_hybrid_lb=False, data_parallel_external_lb=False, enable_elastic_ep=False))
    with ExitStack() as stack:
        if node == spec["head"]:
            router, pub = [f"tcp://{head}:{p}" for p in get_open_ports_list(count=2)]
            coordinator = OmniCoordinator(router, pub)
            stack.callback(coordinator.close)
            hub = OmniCoordClientForHub(pub)
            stack.callback(hub.close)
            plans = [SimpleNamespace(stage_id=s.stage_id, replicas=[SimpleNamespace(stage_cfg=s)])
                     for s in resolved.stage_configs]
            master = startup.OmniMasterServer(head, spec["master_port"], [p.stage_id for p in plans],
                                               coordinator_router_address=router)
            install_head_worker_budget(master, plans)
            master.start()
            stack.callback(master.stop)
            total = sum(len(p["stages"]) for p in slots.values())
            deadline = time.monotonic() + 120
            reg = cr.registry()
            while len(reg.members) < total:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{mode} registrations {len(reg.members)} of {total}")
                time.sleep(.02)
            for (sid, rid), member in sorted(reg.members.items()):
                assert master.get_replica_host(sid, rid) == data["nodes"][member.placement["node"]]["address"]
                alloc = master.get_allocation(sid, rid)
                with startup.connect_remote_engine_cores(cpu, master, sid, rid) as resources:
                    inbound, = resources.addresses.inputs
                master.release_route_port_reservations(sid, rid)
                sender = endpoint(stack, ctx, zmq.ROUTER, alloc.input_bind_address, bind=True)
                receiver = endpoint(stack, ctx, zmq.PULL, alloc.output_bind_address, bind=True)
                wait_for_heartbeat(hub, sid, inbound)
                send_request(sender, receiver, sid, rid)
                print(f"PASS {mode} node={member.placement['node']} slot={member.slot} stage={sid} replica={rid}",
                      flush=True)
        else:
            generation = startup.fetch_deployment_id(**options, stage_init_timeout=120)
            channels = {}
            for name, slot in slots.items():
                if slot["node"] != node:
                    continue
                for sid in slot["stages"]:
                    os.environ.update(_OD_CLUSTER_SLOT=name, _OD_CLUSTER_STAGE=str(sid),
                                      _OD_CLUSTER_PLACEMENT=cfg.digest(slot))
                    result = startup.register_stage_with_omni_master(
                        **options, omni_stage_id=sid, replica_id=None, omni_stage_config=resolved.stage_by_id(sid),
                        replica_bind_address=data["nodes"][node]["address"])
                    assert result.deployment_id == generation
                    channels[sid, result.replica_id] = result
            for (sid, rid), result in sorted(channels.items()):
                engine = SimpleNamespace(startup_handshake=EngineCoreProc.startup_handshake)
                with EngineCoreProc._perform_handshake(
                        engine, ctx, result.handshake_address, bytes(2), False, True, cpu) as addresses:
                    assert addresses.inputs == [result.input_address]
                    assert addresses.outputs == [result.output_address]
                marker = OmniCoordClientForStage(result.coordinator_router_address,
                                                 result.input_address, result.output_address, sid)
                stack.callback(marker.close)
                tx = endpoint(stack, ctx, zmq.PUSH, result.output_address, bind=False)
                rx = endpoint(stack, ctx, zmq.DEALER, result.input_address, bind=False)
                receive_request(tx, rx, sid, rid)


if __name__ == "__main__":
    cascade.register()
    with zmq.Context() as context:
        for pipeline in cfg.UNITS:
            run(sys.argv[1], pipeline, context)
