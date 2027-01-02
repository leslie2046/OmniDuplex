"""Head-side authority for independent Native Stage max_num_seqs reattachment.

Only the local typed capacity record authorizes a scheduler change. Remote
registration is never allowed to replace the Head's topology or other config.
"""
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import threading

from omniduplex_native import inference_capacity as cap, remote_stages

REPORT = Path("/run/omniduplex-stage-capacity-contract.json")
PROFILE = ("cascade_shared", "cascade_judge_9b")
_manager = None
_report = None
_report_lock = threading.RLock()


# The worker-side session state budget is derived upstream from the Head's
# startup duplex_session (legacy policy), not the Stage scheduler limit.
# Obtain it from the existing private master deployment-id query so a
# pending Head change never leaks into a single Stage restart.
_HEAD_QUERY_FIELD = "_od_worker_session_budget"
_remote_budget = None


def install_head_worker_budget(master, plans):
    from omniduplex_native import cluster_config, cluster_registry
    if cluster_config.enabled():
        return cluster_registry.start_master(master, plans)
    project, profile = os.getenv("OMNI_CAPACITY_PROJECT"), os.getenv("OMNI_CAPACITY_PROFILE")
    if os.getenv("OMNI_CAPACITY_SERVICE") != "head" or not project or profile not in PROFILE:
        return
    values = {}
    for plan in plans:
        if plan.stage_id not in cap.NATIVE[profile].values() or len(plan.replicas) != 1:
            continue
        value = getattr(plan.replicas[0].stage_cfg.model_config, "duplex_max_sessions", None)
        if type(value) is int and value > 0:
            values[str(plan.stage_id)] = value
    master._od_worker_budget = {"project": project, "profile": profile, "stages": values}


def deployment_query_response(master):
    result = {"deployment_id": master.deployment_id}
    budget = getattr(master, "_od_worker_budget", None)
    if budget is not None:
        result[_HEAD_QUERY_FIELD] = budget
    return remote_stages.advertise(result)


def remember_head_worker_budget(response):
    global _remote_budget
    remote_stages.check_master(response)
    _remote_budget = (response.get("deployment_id"), response.get(_HEAD_QUERY_FIELD)) if isinstance(response, dict) else None


def apply_head_worker_budget(stage_cfg, deployment_id):
    project, profile = os.getenv("OMNI_CAPACITY_PROJECT"), os.getenv("OMNI_CAPACITY_PROFILE")
    service = os.getenv("OMNI_CAPACITY_SERVICE")
    if not project or profile not in PROFILE or service not in cap.NATIVE[profile]:
        return
    record = cap.configured()
    if _remote_budget is None or _remote_budget[0] != deployment_id:
        raise ValueError("stage_capacity_head_budget_unverified")
    budget = _remote_budget[1]
    if budget is None:
        if record is not None and "head" in record["values"]:
            raise ValueError("stage_capacity_head_budget_unavailable")
        return  # Old Head and unmodified admission baseline.
    sid = cap.NATIVE[profile][service]
    if (not isinstance(budget, dict) or set(budget) != {"project", "profile", "stages"}
            or budget["project"] != project or budget["profile"] != profile
            or stage_cfg.stage_id != sid or not isinstance(budget["stages"], dict)):
        raise ValueError("stage_capacity_head_budget_identity_mismatch")
    value = budget["stages"].get(str(sid))
    if type(value) is not int or not 1 <= value <= cap.max_value(profile, "head"):
        raise ValueError("stage_capacity_head_budget_invalid")
    # Apply before constructing the actual worker VllmConfig. Registration
    # compares the resulting full model_config, including this exact field.
    stage_cfg.model_config.duplex_max_sessions = value


def initialize_head_contract(manager, pools, frontend_count=1):
    global _manager, _report
    project, profile = os.getenv("OMNI_CAPACITY_PROJECT"), os.getenv("OMNI_CAPACITY_PROFILE")
    if os.getenv("OMNI_CAPACITY_SERVICE") != "head" or not project or profile not in PROFILE or frontend_count != 1:
        return
    _manager = manager
    pid = os.getpid()
    stages = {}
    for service, sid in cap.NATIVE[profile].items():
        if sid >= len(pools):
            continue
        value = getattr(getattr(pools[sid].stage_vllm_config, "scheduler_config", None), "max_num_seqs", None)
        if type(value) is int and 1 <= value <= cap.max_value(profile, service):
            stages[service] = {"value": value, "revision": None, "attachment": None, "nonce": None}
    _report = {"protocol": 1, "project": project, "profile": profile, "pid": pid,
               "start": cap.process_start(pid), "stages": stages}
    _publish()


def _publish():
    if _report is None:
        return
    tmp = REPORT.with_name(REPORT.name + "." + str(os.getpid()))
    try:
        tmp.write_text(json.dumps(_report, separators=(",", ":")))
        os.replace(tmp, REPORT)
    except OSError:
        # Missing attestation must fail the Agent's verification, not break startup.
        pass


def loaded_head_contract():
    data = json.loads(REPORT.read_text())
    if (data["protocol"] != 1 or data["project"] != os.getenv("OMNI_CAPACITY_PROJECT")
            or data["profile"] != os.getenv("OMNI_CAPACITY_PROFILE")
            or data["start"] != cap.process_start(data["pid"])):
        raise ValueError("stale_head_capacity_contract")
    return {k: data[k] for k in ("protocol", "project", "profile", "stages")}


def prepare_remote_capacity(ctx, registered, replica_id, serialize):
    """Return a temporary typed client context and an attachment commit token.

    The pinned upstream wire config is serialized from the worker's actual
    typed plan; accept only the authorized Native scheduler field. Keep
    all other Head plan fields authoritative. An old or unrelated registration
    cannot authorize a new capacity.
    """
    if _report is None or ctx.stage_type != "llm":
        return ctx, None
    profile = _report["profile"]
    service = next((k for k, v in cap.NATIVE[profile].items() if v == ctx.stage_id), None)
    if service is None:
        return ctx, None
    if not isinstance(registered, dict):
        return ctx, None
    scheduler = registered.get("scheduler_config")
    topology = registered.get("stage_pipeline_config")
    if not isinstance(scheduler, dict) or not isinstance(topology, dict):
        return ctx, None  # legacy/other registration: no attestation
    value = scheduler.get("max_num_seqs")
    if type(value) is not int or not 1 <= value <= cap.max_value(profile, service):
        return ctx, None
    if topology.get("stage_id") != ctx.stage_id:
        raise ValueError("stage_capacity_identity_mismatch")
    old_value = ctx.vllm_config.scheduler_config.max_num_seqs
    record = cap.configured()
    if record is None or record["values"].get(service) != value:
        if value != old_value:
            raise ValueError("stage_capacity_not_authorized")
        return ctx, None
    identity = registered.get('_od_stage_capacity')
    if (not isinstance(identity, dict) or set(identity) != {'project','profile','service','revision','nonce'}
            or identity['project'] != _report['project'] or identity['profile'] != profile
            or identity['service'] != service or type(identity['revision']) is not int
            or identity['revision'] != record['revision'] or not isinstance(identity['nonce'], str)
            or len(identity['nonce']) != 32 or any(c not in '0123456789abcdef' for c in identity['nonce'])):
        if old_value != value:
            raise ValueError('stage_capacity_registration_unverified')
        return ctx, None
    # A stable, typed Head plan is authoritative. Check topology and model,
    # cache/connector/runtime/scheduler plans rather than importing any remote
    # configuration except the specifically approved scheduler capacity.
    local = serialize(ctx.stage_cfg)
    if not isinstance(local, dict):
        raise ValueError("stage_capacity_head_config_unavailable")
    for key in ("stage_pipeline_config", "model_config", "cache_config", "connector_config",
                "scheduler_config", "load_config", "pooling_config", "lora_config",
                "compilation_config", "quantization_config", "speculative_config", "kernel_config", "weight_transfer_config"):
        left, right = local.get(key), registered.get(key)
        if key in ("stage_pipeline_config", "model_config", "cache_config", "connector_config", "scheduler_config") and (not isinstance(left, dict) or not isinstance(right, dict)):
            if old_value == value: return ctx, None
            raise ValueError("stage_capacity_config_incomplete")
        if key == "scheduler_config":
            left = {k: v for k, v in left.items() if k != "max_num_seqs"}
            right = {k: v for k, v in right.items() if k != "max_num_seqs"}
        if left != right:
            if old_value == value: return ctx, None
            raise ValueError("stage_capacity_config_mismatch:" + key)
    # Parallel topology must not silently change. Remote local-rank details
    # may differ from the Head, which keeps its existing values.
    lp, rp = local.get("parallel_config"), registered.get("parallel_config")
    if not isinstance(lp, dict) or not isinstance(rp, dict) or any(
            lp.get(k) != rp.get(k) for k in ("tensor_parallel_size", "pipeline_parallel_size", "data_parallel_size")):
        if old_value == value: return ctx, None
        raise ValueError("stage_capacity_parallel_mismatch")
    if old_value != value and (_manager is None or _manager._admission_count() != 0):
        raise ValueError("stage_capacity_inflight_sessions")
    vc = copy.deepcopy(ctx.vllm_config)
    vc.scheduler_config.max_num_seqs = value
    # Do not change the authoritative Head context until this client attaches.
    fresh = replace(ctx, vllm_config=vc)
    return fresh, (ctx, service, value, record["revision"], replica_id, identity["nonce"], old_value != value)


def commit_remote_capacity(pool, client):
    plan = getattr(client, "_od_capacity_contract", None)
    if plan is None:
        return
    ctx, service, value, revision, replica_id, nonce, changed = plan
    # Supported deployment is one replica per Native Stage. The old client
    # must have been detached before a capacity-changing attach is committed.
    if (pool.stage_id != ctx.stage_id or type(replica_id) is not int
            or any(c is not None for c in pool.clients)
            or _manager is None or _manager._admission_count() != 0):
        if changed:
            raise ValueError("stage_capacity_not_drained")
        return
    record = cap.configured()
    if (record is None or record["revision"] != revision
            or record["values"].get(service) != value):
        if changed:
            raise ValueError("stage_capacity_revision_changed")
        return
    # Change only the cached capacity field in the original typed Head plan
    # and the StagePool, which may share that plan's VllmConfig.
    previous = []
    try:
        for scheduler in (ctx.stage_cfg.scheduler_config, ctx.vllm_config.scheduler_config,
                          pool.stage_vllm_config.scheduler_config):
            if any(scheduler is existing for existing, _ in previous):
                continue
            previous.append((scheduler, scheduler.max_num_seqs))
            scheduler.max_num_seqs = value
    except Exception:
        for scheduler, old in reversed(previous):
            scheduler.max_num_seqs = old
        raise
    client._od_capacity_contract_committed = (service, value, revision, nonce)
    return previous


def rollback_remote_capacity(client, previous):
    if previous is not None:
        for scheduler, value in reversed(previous):
            scheduler.max_num_seqs = value
        client._od_capacity_contract_committed = None


def report_remote_capacity_attached(client):
    committed = getattr(client, "_od_capacity_contract_committed", None)
    if committed is None or _report is None:
        return
    service, value, revision, nonce = committed
    # Independent Stage registrations can complete together. Serialize the
    # shared report update and atomic publication; never lose a peer attestation.
    with _report_lock:
        _report["stages"][service] = {"value": value, "revision": revision, "attachment": secrets.token_hex(16), "nonce": nonce}
        _publish()
