"""Run inside Dockerfile.unified against the pinned, patched vLLM-Omni."""
import asyncio
from contextlib import ExitStack
from itertools import product
import json
import os
import socket
from pathlib import Path
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vllm.utils.network_utils import get_open_ports_list
from vllm_omni.engine import stage_engine_startup as startup
from vllm_omni.engine.stage_pool import StagePool

from omniduplex_native import cluster_config as cfg, cluster_registry as cr
from omniduplex_native.cluster_admission import API_ADDRESS


HEAD, WORKER = "127.0.0.2", "127.0.0.1"
PROFILE = "f" * 64


def data(mode):
    # Replace only the private IPv4 addresses after validating the real manifest.
    d = cfg.read(Path(__file__).resolve().parents[1] / "deploy/native/cluster-example/cluster.json")
    for spec in d["nodes"].values():
        spec["address"] = WORKER
    d["pipelines"][mode]["api"] = mode == "cascade"
    return d


def wire(sid):
    return {"stage_pipeline_config": {"stage_id": sid}, "model_config": {"model": "local"},
            "scheduler_config": {"max_num_seqs": 1}}


def contribute(mode, port, names):
    startup._DEFAULT_STARTUP_TIMEOUT_S = 6
    d = data(mode)
    slots = cfg.placements(d, mode)
    slots.update({k+"-extra": v for k, v in slots.items()})
    options = dict(omni_master_address=HEAD, omni_master_port=port)
    generation = startup.fetch_deployment_id(**options, stage_init_timeout=6)
    case = unittest.TestCase()
    for slot in names:
        plan = slots[slot]
        for sid in plan["stages"]:
            os.environ.update(_OD_CLUSTER_SLOT=slot, _OD_CLUSTER_STAGE=str(sid), _OD_CLUSTER_PLACEMENT=cfg.digest(plan))

            def send(value):
                return startup.register_stage_with_omni_master(
                    **options, omni_stage_id=sid, replica_id=None, replica_bind_address=WORKER, omni_stage_config=value)

            with patch.dict(os.environ, _OD_CLUSTER_GENERATION="old"), case.assertRaisesRegex(RuntimeError, "rejected"):
                send(wire(sid))
            with case.assertRaisesRegex(RuntimeError, "rejected"):
                send({**wire(sid), "model_config": {"model": "other"}})
            reply = send(wire(sid))
            case.assertEqual(reply.deployment_id, generation)
            with case.assertRaisesRegex(RuntimeError, "rejected"):
                send(wire(sid))
            case.assertTrue(reply.input_address.startswith("tcp://" + HEAD + ":"))


class NativeDispatch(unittest.IsolatedAsyncioTestCase):
    """Real coordinator, membership, Orchestrator and StagePool, CPU echo in place of a model."""

    async def test_api_outputs_survive_last_gpu_llm_detach(self):
        """Exercise the native StagePool and Unix-socket Worker with a synthetic provider."""
        from tempfile import TemporaryDirectory
        from unittest.mock import AsyncMock
        import uvicorn
        from vllm_omni.distributed.omni_coordinator.messages import ReplicaStatus
        from omniduplex_native import api_native_stage, api_worker, cluster_admission, cluster_http
        from omniduplex_native import cluster_routes as routes, shared_llm
        from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMOutput
        from omniduplex_native.api_profile import REQUEST_KEY, TIMEOUT_ENV
        from omniduplex_native.api_routes import ROUTE_INFO

        entered, finish = asyncio.Event(), asyncio.Event()
        calls = []

        async def provider(config, messages, *, tools, sampling):
            calls.append((config.model, messages[0]["content"]))
            entered.set()
            await finish.wait()
            yield ApiLLMOutput("answer", (), "stop", 4, 2)

        resolver = Mock(select=AsyncMock(return_value=ApiLLMConfig("http://fixture/v1", "fixture")))
        with TemporaryDirectory() as folder, ExitStack() as stack:
            uds = folder + "/stage.sock"
            stack.enter_context(patch.object(api_worker, "SOCKET_PATH", uds))
            stack.enter_context(patch.object(api_native_stage, "SOCKET_PATH", uds))
            stack.enter_context(patch.dict(os.environ, {"_OD_CLUSTER_PIPELINE": "cascade",
                                                      "OMNIDUPLEX_SHARED_LLM": "1", TIMEOUT_ENV: "4"}))
            server = uvicorn.Server(uvicorn.Config(api_worker.create_app(resolver, provider), uds=uds,
                                                   access_log=False, log_level="error"))
            task = asyncio.create_task(server.serve())
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        self.assertFalse(task.done())
                        await asyncio.sleep(.01)
                d = cfg.read(Path(__file__).resolve().parents[1] / "deploy/native/cluster-example/cluster.json")
                d["pipelines"]["cascade"]["api"] = True
                m = cr.Registry(d, "cascade", "gen", PROFILE, {i: str(i) for i in range(5)}, reader=lambda: d)
                stack.enter_context(patch.object(cr, "_current", m))
                pools = []
                for sid in range(6):
                    addr = f"tcp://{HEAD}:{10000+sid}"
                    local = SimpleNamespace(stage_type="llm", stage_id=sid, default_sampling_params=None,
                                            final_output=False, client_addresses={"input_address": addr},
                                            add_request_async=AsyncMock(), shutdown=Mock())
                    processor = Mock(request_states={})
                    if sid == 2:
                        gpu = local
                        local = shared_llm.wrap_client(local, local, None, 0)
                        processor = shared_llm.SharedProcessor(processor, api_native_stage.ApiOutputProcessor())
                    pool = StagePool(sid, local, output_processor=processor)
                    rep = SimpleNamespace(input_addr=addr, status=ReplicaStatus.UP, last_heartbeat=time.time())
                    pool.attach_hub(SimpleNamespace(get_replicas_for_stage=lambda sid, r=rep: SimpleNamespace(replicas=[r])))
                    pools.append(pool)
                for name, row in cfg.placements(d, "cascade").items():
                    for sid in row["stages"]:
                        m.members[sid, 0] = cr.Member(name, sid, 0, name, row)
                    m.probed.add(name)
                orch = SimpleNamespace(stage_pools=pools, replica_placement=None, request_states={},
                                       duplex_session_config=SimpleNamespace(max_sessions=m.spec["max_sessions"]),
                                       sampling_defaults=lambda: tuple(None for _ in pools))
                cluster_admission.install_placement(orch, 1)
                a, llm = m.admissions, pools[2]
                route = {"route": "odm_" + "a"*60, "model_id": "fixture", "connection_ref": "model:fixture"}
                async def dispatch(request_id):
                    snapshot = await cluster_http.api_status()
                    selected = routes.select(a.offer(snapshot), routes.path("cascade", ["llm"]), [])
                    token = a.prepare(request_id*32, selected, snapshot, token=request_id*64, sampled=a.clock())
                    a.claim(token)
                    a.bind(token, request_id)
                    a.reserve(request_id)
                    rid = a.route(request_id, 2)
                    self.assertEqual(rid, 1)
                    state = SimpleNamespace(session_id=request_id, sampling_params_list=[None]*6)
                    orch.request_states[request_id] = state
                    data = {"route": route, "tools": [], "messages": [{"role": "user", "content": request_id}]}
                    entries = {k: SimpleNamespace(scalar_data=json.dumps(v)) for k, v in
                               [(REQUEST_KEY, data), (ROUTE_INFO, route)]}
                    req = SimpleNamespace(request_id=request_id, external_req_id=request_id, sampling_params=Mock(
                                          n=1, temperature=0, max_tokens=16, top_p=1,
                                          frequency_penalty=0, presence_penalty=0),
                                          additional_information=SimpleNamespace(entries=entries))
                    await llm.submit_update(request_id, state, req, pinned_replica_id=rid)
                    await asyncio.wait_for(entered.wait(), 3)
                    if request_id == "a":
                        self.assertEqual((await cluster_http.api_status())["llm"]["active"], 1)
                        # Lose the last GPU LLM while the first API call is in flight.
                        llm.remove_client(gpu.client_addresses["input_address"])
                        self.assertEqual(a.mark_unavailable(2, 0), [])
                        self.assertTrue(a.valid(token))
                        with self.assertRaises(routes.Rejected):
                            routes.select(a.offer(snapshot), routes.path("cascade"), [])
                        finish.set()
                    raw = await llm.poll_llm_raw_output(rid, timeout_s=3)
                    self.assertIsNotNone(raw)
                    cluster_admission.filter_frames(orch, 2, rid, raw)
                    result, = await llm.process_llm_raw_outputs(rid, raw)
                    self.assertEqual(result.outputs[0].text, "answer")
                    self.assertEqual(result.outputs[0].api_usage, (4, 2))
                    self.assertEqual(a.tickets[token].actual, {2: 1})
                    llm.release_binding(request_id)
                    a.release(request_id)
                await dispatch("a")
                entered.clear()
                await dispatch("b")
                self.assertEqual(calls, [("fixture", "a"), ("fixture", "b")])
                self.assertEqual(resolver.select.await_count, 2)
                gpu.add_request_async.assert_not_called()
                self.assertFalse(a.tickets)
                # Lose the API Worker instead. Keep the API slot reserved and
                # use the next assigned GPU id after a separate readiness probe.
                server.should_exit = True
                await asyncio.wait_for(task, 5)
                down = await cluster_http.api_status()
                self.assertFalse(down["llm"]["ready"])
                addr = f"tcp://{HEAD}:12345"
                gpu.client_addresses = {"input_address": addr}
                new = shared_llm.wrap_client(gpu, gpu, None, 2)
                self.assertIsNone(new.cluster_api)
                llm.add_client(addr, new, replica_id=2)
                rep = SimpleNamespace(input_addr=addr, status=ReplicaStatus.UP, last_heartbeat=time.time())
                llm.attach_hub(SimpleNamespace(get_replicas_for_stage=lambda _: SimpleNamespace(replicas=[rep])))
                m.members[2, 2] = cr.Member("chat", 2, 2, "new", cfg.placements(d, "cascade")["chat"])
                m.probed.add("chat")
                with self.assertRaises(routes.Rejected):
                    routes.select(a.offer(down), routes.path("cascade", ["llm"]), [])
                selected = routes.select(a.offer(down), routes.path("cascade"), [])
                token = a.prepare("c"*32, selected, down, token="c"*64, sampled=a.clock())
                a.claim(token)
                a.bind(token, "local")
                a.reserve("local")
                state = SimpleNamespace(sampling_params_list=[None]*6)
                req = SimpleNamespace(request_id="local")
                await llm.submit_update("local", state, req, pinned_replica_id=a.route("local", 2))
                gpu.add_request_async.assert_awaited_once_with(req)
                self.assertEqual(len(calls), 2)
                llm.release_binding("local")
                a.release("local")
                await llm.clients[1]._transport.aclose()
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 5)

    async def test_both_orchestrators_observe_correct_frames_and_isolate_detach(self):
        for mode in cfg.UNITS:
            with self.subTest(mode=mode), patch.dict(os.environ, _OD_CLUSTER_PIPELINE=mode):
                await self.dispatch(mode)

    async def dispatch(self, mode):
        import msgspec
        import zmq.asyncio
        from vllm_omni.config.stage_config import DuplexSessionRuntimeConfig
        from vllm_omni.distributed.omni_coordinator.messages import ReplicaStatus
        from vllm_omni.distributed.omni_coordinator.omni_coordinator import OmniCoordinator
        from vllm_omni.distributed.omni_coordinator.omni_coord_client_for_stage import OmniCoordClientForStage
        from vllm_omni.engine import OmniEngineCoreOutput, OmniEngineCoreOutputs
        from vllm_omni.engine.duplex_omni_engine import DuplexOmniEngine
        from vllm_omni.engine.duplex_orchestrator import DuplexOrchestratorRequestState
        from vllm_omni.engine.membership_controller import MembershipController
        from omniduplex_native import cluster_admission, cluster_routes as routes

        async def wait(predicate):
            async with asyncio.timeout(15):
                while not predicate():
                    await asyncio.sleep(.05)

        d = cfg.read(Path(__file__).resolve().parents[1] / "deploy/native/cluster-example/cluster.json")
        spec = d["pipelines"][mode]
        stages = range(len(cfg.NAMES[mode]))
        spec["workers"]["extra"] = dict(spec["workers"]["ear" if mode == "cascade" else "brain"])
        m = cr.Registry(d, mode, "generation", PROFILE, {sid: str(sid) for sid in stages}, reader=lambda: d)
        members = {}
        for name, placement in cfg.placements(d, mode).items():
            for sid in placement["stages"]:
                rid = int(name == "extra")
                members[sid, rid] = cr.Member(name, sid, rid, name + str(sid), placement)
        with ExitStack() as stack:
            stack.enter_context(patch.object(cr, "_current", m))
            ctx = stack.enter_context(zmq.asyncio.Context())
            router, pub = [f"tcp://{HEAD}:{p}" for p in get_open_ports_list(count=2)]
            coord = OmniCoordinator(router, pub)
            stack.callback(coord.close)
            peers = {}
            sinks = {}

            def client(sid, rid):
                sender = stack.enter_context(ctx.socket(zmq.PUSH))
                peer = stack.enter_context(ctx.socket(zmq.PULL))
                sender.linger = peer.linger = 0
                host = "tcp://" + HEAD
                addr = f"{host}:{sender.bind_to_random_port(host)}"
                peer.connect(addr)
                sinks[sid, rid] = peer
                marker = OmniCoordClientForStage(router, addr, addr, sid)
                peers[sid, rid] = marker
                stack.callback(marker.close)

                async def send(request):
                    await sender.send(msgspec.msgpack.encode([request.request_id, request.data]))

                return SimpleNamespace(client_addresses={"input_address": addr}, stage_type="llm", final_output=False,
                                       default_sampling_params=None, add_request_async=send, shutdown=lambda: None)
            pools = [StagePool(sid, client(sid, 0), output_processor=Mock()) for sid in stages]
            membership = MembershipController(pools, pub, lambda: None, client)
            stack.callback(membership.shutdown)
            config = DuplexSessionRuntimeConfig(max_sessions=spec["max_sessions"])
            engine = SimpleNamespace(plugin=Mock(), pipeline_config=SimpleNamespace(stages=[]), async_chunk=True,
                                     stage_pools=pools, _client_config=None, duplex_session_config=config)
            engine.plugin.configure_sampling_params.side_effect = lambda defaults, **kw: defaults
            orch = DuplexOmniEngine._create_orchestrator(
                engine, request_async_queue=asyncio.Queue(), output_async_queue=asyncio.Queue(),
                rpc_async_queue=asyncio.Queue(), stage_pools=pools, stage_metadata=[Mock() for _ in stages],
                membership_controller=membership)
            self.assertEqual(engine.duplex_frontend_group_count, 1)
            self.assertEqual(engine.duplex_frontend_max_sessions, spec["max_sessions"])
            membership.install_membership_handlers(output_queue=None, cleanup_callback=None,
                                                    replica_removed_callback=orch._handle_replica_removed)
            m.members.update({k: v for k, v in members.items() if k[1] == 0})
            m.probed.update(spec["workers"])
            membership.start()
            await wait(lambda: len(m.live()) == len(stages))
            m.members[0, 1] = members[0, 1]
            await membership.handle_register(0, 1)
            await wait(lambda: (0, 1) in m.live())
            await wait(lambda: bool(membership._observed_up_attached_addrs))
            a = m.admissions
            selected = routes.select(a.offer({}), routes.path(mode), [], pin={members[0, 1].placement["unit"]: "extra"})
            token = a.prepare("a" * 32, selected, {}, token="c" * 64, sampled=a.clock())
            a.claim(token)
            a.bind(token, "session")
            orch.reserve_session("session")
            state = DuplexOrchestratorRequestState(request_id="request", session_id="session",
                                                    sampling_params_list=list(orch.sampling_defaults()))
            orch.request_states["request"] = state
            for sid in stages:
                rid = orch._session_route(sid, state)
                self.assertEqual(rid, int(sid == 0))
                # Use a payload larger than the shared-memory threshold, across
                # a real TCP socket, with no pointer or filesystem fallback.
                request = SimpleNamespace(request_id="request", data=bytes(128 * 1024))
                await pools[sid].submit_update("request", state, request, pinned_replica_id=rid)
                received = await asyncio.wait_for(sinks[sid, rid].recv(), 3)
                self.assertEqual(msgspec.msgpack.decode(received), ["request", request.data])
                good = OmniEngineCoreOutput(request_id="request", new_token_ids=[1])
                stale = OmniEngineCoreOutput(request_id="retired", new_token_ids=[1])
                raw = OmniEngineCoreOutputs(outputs=[good, stale])
                if sid == 0:
                    alien = OmniEngineCoreOutputs(outputs=[good])
                    cluster_admission.filter_frames(orch, sid, 0, alien)
                    self.assertEqual(alien.outputs, [])
                cluster_admission.filter_frames(orch, sid, rid, raw)
                self.assertEqual(raw.outputs, [good])
                pools[sid].release_binding("request")
            self.assertEqual(a.tickets[token].actual, routes.replicas(selected))
            peers[0, 1].update_info(status=ReplicaStatus.DOWN)
            await wait(lambda: (0, 1) not in m.members)
            self.assertFalse(a.valid(token))
            self.assertTrue(pools[0].is_replica_available(0))
            self.assertEqual(len(m.live()), len(stages))
            orch.release_session("session")
            self.assertFalse(a.tickets)
            await membership.drain_tasks()


class NativeCluster(unittest.TestCase):
    def test_real_shared_memory_isolation_across_colocated_groups(self):
        import yaml
        from vllm_omni.distributed.omni_connectors import load_omni_transfer_config
        from vllm_omni.distributed.omni_connectors.connectors.shm_connector import SharedMemoryConnector

        root = Path(__file__).resolve().parents[1] / "deploy/native"
        profiles = (("cascade", "cascade_judge_9b"), ("minicpm-o", "minicpmo"))
        for (mode, profile), atomic in product(profiles, (False, True)):
            with self.subTest(mode=mode, atomic=atomic), ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, _OD_CLUSTER_PIPELINE=mode))
                source, target = map(str, cfg.UNITS[mode]["speech"])
                spec = yaml.safe_load((root / (profile + ".yaml")).read_text())
                cfg.apply_profile(spec, cfg.read(root / "cluster-example/cluster.json"), mode)
                generation = os.urandom(16).hex()

                def connect(slot, stage):
                    os.environ["_OD_CLUSTER_SLOT"] = slot
                    scope = cfg.connector_scope(generation)
                    transfer = load_omni_transfer_config(config_dict=spec, deployment_scope=scope)
                    extra = transfer.connectors[source, target].extra
                    self.assertEqual(extra["wakeup_scope"], scope)
                    conn = SharedMemoryConnector(dict(extra, stage_id=int(stage), atomic_chunk_shm=atomic))
                    stack.callback(conn.close)
                    return conn

                left = connect("voice", source)
                other_reader = connect("voice-two", target)
                self.assertFalse(left._peer_visible(target))
                reader = connect("voice", target)
                right = connect("voice-two", source)
                self.assertTrue(left._peer_visible(target))
                key = "same-request-0"
                first, _, meta = left.put(source, target, key, {"tokens": [1, 2]})
                self.assertTrue(first)
                self.assertIsNone(other_reader.get(source, target, key))
                self.assertIsNone(other_reader.get(source, target, key, meta))
                second, _, _ = right.put(source, target, key, {"tokens": [3, 4]})
                self.assertTrue(second)
                self.assertEqual(reader.get(source, target, key, meta)[0]["tokens"], [1, 2])
                self.assertEqual(other_reader.get(source, target, key)[0]["tokens"], [3, 4])
                reader.close()
                self.assertFalse(left._peer_visible(target))

    def test_two_pipelines_real_master_dynamic_growth_and_recovery(self):
        # Import the pinned vLLM stack once in a separate Worker process. Its
        # cold imports can take over a minute under CPU-only BuildKit.
        parent, child = socket.socketpair()
        with parent, child, subprocess.Popen(
                [sys.executable, __file__, "worker", str(child.fileno())], pass_fds=[child.fileno()]) as proc:
            child.close()
            parent.settimeout(240)
            try:
                self.registrations(parent)
            finally:
                parent.close()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self.assertEqual(proc.returncode, 0)

    def registrations(self, parent):
        for mode in cfg.UNITS:
            d = data(mode)
            spec = d["pipelines"][mode]
            plans = [SimpleNamespace(stage_id=sid, replicas=[SimpleNamespace(stage_cfg=wire(sid))])
                     for sid in range(len(cfg.NAMES[mode]))]
            port, = get_open_ports_list(count=1)
            added = []
            with patch.dict(os.environ, _OD_CLUSTER_PIPELINE=mode, _OD_CLUSTER_PROFILE=PROFILE,
                            _OD_CLUSTER_DOMAIN=cfg.domain(d, mode), OMNIDUPLEX_SHARED_LLM=str(int(spec["api"]))), \
                    patch.object(cfg, "read", return_value=d), patch.object(cr, "_current", None), \
                    patch.object(startup, "_POLL_PERIOD_MS", 100):
                master = startup.OmniMasterServer(HEAD, port, [p.stage_id for p in plans],
                                                  on_register=lambda sid, rid, alloc: added.append((sid, rid)))
                from omniduplex_native.stage_capacity_contract import install_head_worker_budget
                install_head_worker_budget(master, plans)
                cr.registry().reader = lambda: d
                master.start()

                def run(names):
                    parent.sendall((json.dumps([mode, port, list(names)]) + "\n").encode())
                    self.assertEqual(parent.recv(1), b"1")

                try:
                    run(spec["workers"])
                    self.assertEqual(added, [])
                    generation = master.deployment_id
                    extra = {name + "-extra": row for name, row in spec["workers"].items()}
                    spec["workers"].update(extra)
                    run(extra)
                    self.assertEqual(set(added), {(p.stage_id, 2 if mode == "cascade" and p.stage_id == 2 else 1)
                                                  for p in plans})
                    for pair in added:
                        self.assertEqual(master.get_replica_host(*pair), WORKER)
                        cr.registry().retire(*pair)
                    added.clear()
                    run(extra)
                    self.assertEqual(master.deployment_id, generation)
                    self.assertEqual(set(added), {(p.stage_id, 3 if mode == "cascade" and p.stage_id == 2 else 2)
                                                  for p in plans})
                finally:
                    master.stop()

    def test_api_pin_does_not_require_a_live_gpu(self):
        pool = StagePool.__new__(StagePool)
        pool.clients = [None, object()]
        pool._hub = SimpleNamespace(get_replicas_for_stage=lambda sid: SimpleNamespace(replicas=()))
        pool._od_api_address = API_ADDRESS
        pool._addr_to_replica_id = {API_ADDRESS: 1}
        pool._replica_id_to_addr = {1: API_ADDRESS}
        pool._unavailable_replicas = set()
        pool.stage_id = 2
        self.assertEqual(pool._validate_requested_replica(1), API_ADDRESS)
        self.assertEqual(pool._collect_serviceable_replicas(), [])
        pool._unavailable_replicas.add(1)
        with self.assertRaises(Exception):
            pool._validate_requested_replica(1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        with socket.socket(fileno=int(sys.argv[2])) as parent, parent.makefile("r") as commands:
            for line in commands:
                mode, port, names = json.loads(line)
                with patch.dict(os.environ, _OD_CLUSTER_PIPELINE=mode, _OD_CLUSTER_PROFILE=PROFILE):
                    contribute(mode, port, names)
                parent.sendall(b"1")
    else:
        unittest.main()
