"""Real HTTP sampler boundary and deterministic command fixtures (no GPU needed)."""
from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
import json
from http.server import HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
import subprocess

import httpx

from app.access import now
from app.config import InferenceMonitor
from app.inference_runtime import Snapshot
from tests.test_access import setup, signin

spec = spec_from_file_location("monitor_agent", Path(__file__).resolve().parents[3] / "scripts/inference-monitor.py")
agent = module_from_spec(spec)
spec.loader.exec_module(agent)
TOKEN = "fixture-monitor-token-" + "a" * 32
PROJECT = "omniduplex-stages"
PROFILE = "cascade_judge_9b"


def sample(profile=PROFILE, *, workers=(), readiness=None):
    services = ("head", "llm", "talker", *workers)
    ids = [letter*64 for letter in "abcdef"[:len(services)]]
    calls = []
    def runner(args):
        calls.append(args)
        if args[:len(agent.DOCKER)] == agent.DOCKER and args[len(agent.DOCKER)] == "ps":
            assert args[-1] == "label=com.docker.compose.project=" + PROJECT
            return "\n".join(ids)
        if args[:len(agent.DOCKER)] == agent.DOCKER and args[len(agent.DOCKER)] == "inspect":
            assert args[-len(ids):] == ids
            assert ".Config.Env" not in args[5] and ".Config.Cmd" not in args[5]
            return "\n".join(json.dumps({"id":i,"project":PROJECT,"profile":profile,
                "service":service,"state":"exited" if service=="talker" else "running",
                "health":None if service=="talker" else "healthy","restarts":1,"started_at":"2026-01-01T00:00:00.000000000Z"})
                for i,service in zip(ids,services))
        if args[:len(agent.DOCKER)+1] == [*agent.DOCKER, "exec"]:
            assert args[len(agent.DOCKER)+1] == "a"*12
            return json.dumps(readiness)
        assert args[0] == "nvidia-smi"
        return "0, GPU-11111111-1111-1111-1111-111111111111, NVIDIA L20, 46068, 25000, 72, 51, 103.5\n1, GPU-22222222-2222-2222-2222-222222222222, NVIDIA L20, 46068, 3000, 0, N/A, [N/A]\n"
    data = agent.collect(PROJECT, PROFILE, runner, readiness=readiness is not None)
    assert len(calls) == (4 if readiness is not None else 3)
    return data


def native_snapshot():
    return {"version":1,"sampled_at":now().timestamp(),"warmup_pending":False,"stages":[
        {"stage_id":sid,"mode":"coordinator","attached":1,"routable":1}
        for sid in range(len(agent.PROFILES[PROFILE]) - 1)]}


def test_sampler_real_values_missing_stages_and_unknown_sensor():
    snap = Snapshot.model_validate_json(json.dumps(sample()))
    assert snap.docker_status == "ok" and snap.gpu_status == "ok"
    by_service = {s.service:s.replicas for s in snap.stages}
    assert by_service["head"][0].health == "healthy"
    assert by_service["talker"][0].state == "exited"
    assert by_service["asr"] == []
    assert snap.gpus[0].memory_used_mib == 25000
    assert len(snap.gpus[0].device_ref) == 64 and snap.gpus[0].device_ref != snap.gpus[1].device_ref
    assert "GPU-11111111" not in snap.model_dump_json()
    assert agent.sample_gpus(lambda _: "0, N/A, GPU, 100, 50, 20, 40, 2")[1][0]["device_ref"] is None
    assert snap.gpus[1].temperature_c is None and snap.gpus[1].power_w is None
    assert sample("aura")["docker_status"] == "profile_mismatch"
    def failing(args):
        raise subprocess.TimeoutExpired(args, 4)
    result = agent.collect(PROJECT, PROFILE, failing)
    assert result["docker_status"] == result["gpu_status"] == "unavailable"
    assert result["stages"] == result["gpus"] == []
    assert agent.sample_gpus(lambda _: "0, GPU-11111111-1111-1111-1111-111111111111, GPU, 100, 50, 200, 40, 2")[0] == "unavailable"


def test_api_workers_stay_separate_from_native_stages():
    from pydantic import ValidationError
    import pytest
    from app.inference_runtime import service_replicas
    data = sample(workers=("asr-api", "llm-api", "tts-api"))
    snap = Snapshot.model_validate_json(json.dumps(data))
    assert [s.service for s in snap.stages] == list(agent.PROFILES[PROFILE])
    assert service_replicas(snap,"asr-api")[0].id == "d"*12
    assert snap.api_asr_worker[0].health == "healthy"
    assert service_replicas(snap,"llm-api")[0].id == "e"*12
    assert snap.api_llm_worker[0].health == "healthy"
    assert service_replicas(snap,"tts-api")[0].id == "f"*12
    assert snap.api_tts_worker[0].health == "healthy"
    assert Snapshot.model_validate_json(json.dumps(sample())).api_asr_worker is None
    for bad in ({**data,"api_asr_worker":[]},
                {**data,"api_tts_worker":[]},
                {**data,"api_asr_worker":[data["stages"][0]["replicas"][0]]},
                {**data,"api_tts_worker":data["api_llm_worker"]},
                {**data,"profile":"aura","stages":[s for s in data["stages"] if s["service"]!="judge"]},
                {**data,"docker_status":"unavailable","stages":[]}):
        with pytest.raises(ValidationError):
            Snapshot.model_validate_json(json.dumps(bad))

def test_private_http_and_admin_endpoint(setup):
    native = native_snapshot()
    native["stages"].append({"stage_id":5,"mode":"local","attached":1,"routable":1})
    native["local_models"] = {"llm": "Qwen/Demo"}
    data = sample(workers=("asr-api", "llm-api", "tts-api"), readiness=native)
    sampler = SimpleNamespace(payload=json.dumps(data).encode())
    server = HTTPServer(("127.0.0.1",0), agent.handler_for(sampler,TOKEN))
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}" + agent.ENDPOINT
    auth = {"Authorization":"Bearer " + TOKEN}
    try:
        with httpx.Client(trust_env=False, timeout=3) as client:
            assert client.get(url).status_code == 401
            assert client.get(url+"?command=anything",headers=auth).status_code == 404
            assert client.post(url,headers=auth).status_code == 501
            legacy = client.get(url,headers=auth)
            opted_in = client.get(url+"?local_models=1",headers=auth)
            assert legacy.status_code == opted_in.status_code == 200
            assert "local_models" not in legacy.json()["native_readiness"]
            assert opted_in.json()["native_readiness"]["local_models"] == {"llm": "Qwen/Demo"}
        setup.inference_monitors = {"host-a":InferenceMonitor(service="cascade",profile=PROFILE,
                endpoint=url,token=TOKEN,allow_http=True)}
        admin, member = signin(setup,"owner"), signin(setup,"member")
        path = "/api/admin/inference/runtime"
        assert member.get(path).status_code == 403
        response = admin.get(path)
        assert response.is_success, response.text
        view = response.json()["monitors"][0]
        assert view["id"] == "host-a" and view["status"] == "ok"
        assert view["snapshot"]["gpus"][0]["memory_used_mib"] == 25000
        assert view["snapshot"]["api_llm_worker"][0]["id"] == "e"*12
        assert view["snapshot"]["api_tts_worker"][0]["id"] == "f"*12
        assert [stage["stage_id"] for stage in view["snapshot"]["native_readiness"]["stages"]] == [0,1,2,3,4]
        assert all(stage["routable"] == 1 for stage in view["snapshot"]["native_readiness"]["stages"])
        assert TOKEN not in response.text and url not in response.text
        stale = sample()
        stale["sampled_at"] = (now()-timedelta(minutes=3)).isoformat()
        sampler.payload = json.dumps(stale).encode()
        view = admin.get(path).json()["monitors"][0]
        assert view["status"] == "stale" and view["snapshot"] is None
        sampler.payload = b"{}"
        assert admin.get(path).json()["monitors"][0]["status"] == "invalid"
        sampler.payload = b"not JSON"
        assert admin.get(path).json()["monitors"][0]["status"] == "invalid"
        sampler.payload = b"x"*65537
        assert admin.get(path).json()["monitors"][0]["status"] == "invalid"
        sampler.payload = json.dumps(sample()).encode()
        setup.inference_monitors["host-a"].token = type(setup.inference_monitors["host-a"].token)("wrong-"+"a"*32)
        # Existing app holds the same Settings object.
        assert admin.get(path).json()["monitors"][0]["status"] == "unauthorized"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_native_readiness_optional_and_strict():
    data = sample()
    assert Snapshot.model_validate_json(json.dumps(data)).native_readiness is None
    native = native_snapshot()
    def runner(args):
        assert args[:len(agent.DOCKER)+2]==[*agent.DOCKER,"exec","a"*12]
        assert args[-2]=="-c"
        return json.dumps(native)
    assert agent.sample_readiness(PROFILE,data["stages"],runner)==native
    data["native_readiness"]=native
    assert Snapshot.model_validate_json(json.dumps(data)).native_readiness.stages[2].mode=="coordinator"
    base_stages = native["stages"][:]
    adapter = {"stage_id":5,"mode":"local","attached":1,"routable":1}
    native["stages"].append(adapter)
    assert agent.sample_readiness(PROFILE,data["stages"],runner)["stages"] == base_stages
    for tail in ([{**adapter, "mode":"coordinator"}], [{**adapter, "stage_id":6}],
                 [adapter, {**adapter, "stage_id":6}]):
        native["stages"] = base_stages + tail
        assert agent.sample_readiness(PROFILE,data["stages"],runner) is None
    native["stages"] = base_stages
    native["stages"][0]["routable"]=2
    assert agent.sample_readiness(PROFILE,data["stages"],runner) is None
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Snapshot.model_validate_json(json.dumps(data))


def test_stage_memory_stable_membership_and_unknown_values():
    data = sample()
    uuid = "GPU-11111111-1111-1111-1111-111111111111"
    def runner(args):
        if args[0] == "nvidia-smi":
            return f"{uuid}, 101, 500\n{uuid}, 102, N/A\n{uuid}, 103, 700\n{uuid}, 999, 50\n"
        assert args[:len(agent.DOCKER)+1]==[*agent.DOCKER,"top"]
        return "PID\n101\n102\n" if args[len(agent.DOCKER)+1]=="a"*12 else "PID\n103\n"
    calls = {}
    def identity(pid):
        calls[pid]=calls.get(pid,0)+1
        return calls[pid] if pid==103 else 1
    memory = agent.sample_stage_memory(data["stages"],data["gpus"],runner,identity)
    assert memory["stages"]==[{"service":"head","gpu_index":0,"processes":2,
        "known_memory_mib":500,"unknown_processes":1}]
    assert memory["unattributed"]==[{"gpu_index":0,"processes":2,
        "known_memory_mib":750,"unknown_processes":0}]
    data["stage_memory"]=memory
    assert Snapshot.model_validate_json(json.dumps(data)).stage_memory.stages[0].known_memory_mib==500
    import pytest
    from pydantic import ValidationError
    memory["stages"][0]["service"]="talker"
    with pytest.raises(ValidationError):
        Snapshot.model_validate_json(json.dumps(data))
    assert agent.sample_stage_memory(data["stages"],data["gpus"],lambda _: "invalid",identity) is None
