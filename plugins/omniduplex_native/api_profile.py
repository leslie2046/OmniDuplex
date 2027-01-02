"""Server-owned API profile helpers; no credentials in native YAML or client payload."""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from omniduplex_native.api_llm import chat_messages
from omniduplex_native.api_routes import ROUTE_INFO, LLM_THINKING_INFO, LLM_THINKING_CLAIM, signing_key

STAGE_ENV = "OMNIDUPLEX_INTERNAL_API_STAGE"
TIMEOUT_ENV = "OMNIDUPLEX_INTERNAL_API_TIMEOUT"
REQUEST_KEY = "omniduplex_api_chat_json"


def shared(stage_id=2):
    return stage_id == 2 and os.environ.get("OMNIDUPLEX_SHARED_LLM") == "1"


def use_api(info):
    return enabled() or (shared() and ROUTE_INFO in info)


def enabled(stage_id=None):
    active = os.environ.get(STAGE_ENV)
    return active is not None and (stage_id is None or active == str(stage_id))


def api_stage(config):
    stages = [s for s in config.get("stages", []) if s.get("backend") == "api"]
    if not stages:
        return None
    if (len(stages) != 1 or stages[0].get("stage_id") != 2 or
            config.get("pipeline") != "omniduplex_cascade_judged"):
        raise ValueError("API backend currently requires one judged LLM stage at index 2")
    stage = stages[0]
    spec = stage["api"]
    if spec.get("protocol") != "openai":
        raise ValueError("Invalid API LLM profile protocol")
    return stage, spec


def apply_stage_defaults(config):
    pipeline = config.get("pipeline")
    if pipeline != "omniduplex_cascade_judged":
        return False
    changed = False
    for stage in config.get("stages", []):
        if stage["stage_id"] == 0:
            key = "OD_ASR_DEFAULTS"
        elif stage["stage_id"] == 1:
            key = "OD_JUDGE_DEFAULTS"
        else:
            continue
        if key not in os.environ:
            continue
        values = json.loads(os.environ[key])
        if not isinstance(values, dict) or set(values) != {"temperature", "max_tokens"}:
            raise ValueError(key)
        temperature, tokens = values["temperature"], values["max_tokens"]
        if (type(temperature) not in (int, float) or not 0 <= temperature <= 2
                or type(tokens) is not int or not 1 <= tokens <= 2048):
            raise ValueError(key)
        stage["default_sampling_params"].update(values)
        changed = True
    return changed


def prepare_profile(config, argv):
    """Supply the upstream parser with model metadata for the HTTP stage."""
    os.environ.pop(STAGE_ENV, None)
    os.environ.pop(TIMEOUT_ENV, None)
    changed = apply_stage_defaults(config)
    from omniduplex_native.remote_stages import prepare_stages
    changed = prepare_stages(config) or changed
    from omniduplex_native.api_tts_profile import configure as configure_tts
    changed = configure_tts(config, argv) or changed
    api = api_stage(config)
    if shared():
        if (api or config.get("pipeline") != "omniduplex_cascade_judged"
                or "--stage-id" not in argv or argv[argv.index("--stage-id") + 1] != "none"
                or not signing_key()):
            raise ValueError("Shared cascade requires a signed, distributed local Head")
        os.environ[TIMEOUT_ENV] = "60"
    if api is None:
        return write_profile(config, argv) if changed else None
    stage, spec = api
    del stage["api"], stage["backend"]
    stage.update(model="Qwen/Qwen3-1.7B", async_chunk=False, max_num_seqs=1,
                 trust_remote_code=True, max_model_len=8192, max_num_batched_tokens=1024,
                 devices="0")
    if "--headless" in argv:
        if argv[argv.index("--stage-id") + 1] == "2":
            raise ValueError("API LLM stage requires the llm-api worker")
    else:
        if "--stage-id" not in argv or argv[argv.index("--stage-id") + 1] != "none":
            raise ValueError("API LLM profile requires the distributed Head deployment")
        if not signing_key():
            raise ValueError("API LLM Head requires a route signing key")
        os.environ[STAGE_ENV] = "2"
        os.environ[TIMEOUT_ENV] = str(float(spec.get("timeout", 60)))
    return write_profile(config, argv)


def write_profile(config, argv):
    import yaml
    directory = TemporaryDirectory(prefix="omniduplex-api-profile-")
    path = Path(directory.name) / "prepared-llm.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    argv[argv.index("--deploy-config") + 1] = str(path)
    return directory


def api_prompt(info, history, exchanges=()):
    """Send structured messages instead of rendering a remote chat template.

    Bound the serialized context conservatively by UTF-8 bytes; provider's
    context limit is authoritative. Drop only complete old user-led turns.
    """
    from omniduplex_native.prompt import complete_turns
    from omniduplex_native.provider_turn_failure import TurnFailure

    turns = complete_turns(history, info.get("cascade_history_turns"))
    if not turns:
        raise ValueError("No user turn to send to API LLM")
    tools = info.get("cascade_tools", [])
    while True:
        messages = chat_messages(info["instructions"], [m for turn in turns for m in turn], exchanges)
        payload = {"messages": messages, "tools": tools}
        if ROUTE_INFO in info:
            payload["route"] = json.loads(info[ROUTE_INFO])
            if LLM_THINKING_INFO in info:
                payload[LLM_THINKING_CLAIM] = json.loads(info[LLM_THINKING_INFO])
        elif signing_key():
            raise ValueError("API route authorization required")
        raw = json.dumps(payload, ensure_ascii=False)
        payload_bytes, budget_bytes = len(raw.encode("utf-8")), int(info["cascade_prompt_budget"]) * 3
        if payload_bytes <= budget_bytes:
            break
        if len(turns) == 1:
            logging.getLogger(__name__).warning(
                "API LLM current turn exceeds context budget (payload_bytes=%s, budget_bytes=%s)",
                payload_bytes, budget_bytes,
            )
            raise TurnFailure("request_context_budget_exceeded",
                              "Current user turn and tool context exceed API context budget")
        turns.pop(0)
    # The literal placeholder is only for the existing ingress processor.
    # The API client never forwards placeholder tokens or interprets them as usage.
    return {"prompt": "Remote LLM request", "additional_information": {**info, REQUEST_KEY: raw}}
