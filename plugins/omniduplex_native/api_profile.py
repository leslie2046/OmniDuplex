"""Server-owned API profile helpers; no credentials in native YAML or client payload."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from omniduplex_native.api_llm import ApiLLMConfig, chat_messages

STAGE_ENV = "OMNIDUPLEX_INTERNAL_API_STAGE"
CONFIG_ENV = "OMNIDUPLEX_INTERNAL_API_CONFIG"
REQUEST_KEY = "omniduplex_api_chat_json"


def enabled(stage_id=None):
    active = os.environ.get(STAGE_ENV)
    return active is not None and (stage_id is None or active == str(stage_id))


def config_from_env():
    spec = json.loads(os.environ[CONFIG_ENV])
    return ApiLLMConfig(os.environ.get(spec["base_url_env"], ""),
                        os.environ.get(spec["model_env"], ""),
                        os.environ.get(spec["api_key_env"], ""),
                        timeout=float(spec.get("timeout", 60)),
                        include_usage=bool(spec.get("include_usage", True)))


def prepare_profile(config, argv):
    """Strip extension fields for upstream parser; keep only model metadata.

    Qwen3-1.7B is already required by Judge. No EngineCore is launched for
    this metadata-only stage. The worker processes never resolve credentials.
    """
    os.environ.pop(STAGE_ENV, None)
    os.environ.pop(CONFIG_ENV, None)
    stages = [s for s in config.get("stages", []) if s.get("backend") == "api"]
    if not stages:
        return None
    if (len(stages) != 1 or stages[0].get("stage_id") != 2 or
            config.get("pipeline") != "omniduplex_cascade_judged"):
        raise ValueError("API backend currently requires one judged LLM stage at index 2")
    stage = stages[0]
    spec = stage.pop("api")
    stage.pop("backend")
    if spec.get("protocol") != "openai" or any(
            spec.get(k) != v for k, v in (
                ("base_url_env", "OMNI_LLM_API_BASE_URL"),
                ("api_key_env", "OMNI_LLM_API_KEY"),
                ("model_env", "OMNI_LLM_API_MODEL"))):
        raise ValueError("Invalid API profile credential references")
    stage.update(model="Qwen/Qwen3-1.7B", async_chunk=False, max_num_seqs=1,
                 trust_remote_code=True, max_model_len=8192, max_num_batched_tokens=1024,
                 devices="0")
    if "--headless" in argv:
        if argv[argv.index("--stage-id") + 1] == "2":
            raise ValueError("API LLM runs in Head; do not start a local LLM worker")
    else:
        if "--stage-id" not in argv or argv[argv.index("--stage-id") + 1] != "none":
            raise ValueError("API LLM profile requires the distributed Head deployment")
        os.environ[STAGE_ENV] = "2"
        os.environ[CONFIG_ENV] = json.dumps(spec)
        config_from_env()  # Fail before loading any model or starting sockets.
    import yaml
    directory = TemporaryDirectory(prefix="omniduplex-api-profile-")
    path = Path(directory.name) / "cascade_judge_api.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    argv[argv.index("--deploy-config") + 1] = str(path)
    return directory


def api_prompt(info, history, exchanges=()):
    """Send structured messages instead of rendering a remote chat template.

    Bound the serialized context conservatively by UTF-8 bytes; provider's
    context limit is authoritative. Drop only complete old user-led turns.
    """
    from omniduplex_native.prompt import complete_turns
    turns = complete_turns(history)
    if not turns:
        raise ValueError("No user turn to send to API LLM")
    tools = info.get("cascade_tools", [])
    while True:
        messages = chat_messages(info["instructions"], [m for turn in turns for m in turn], exchanges)
        raw = json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False)
        if len(raw.encode("utf-8")) <= int(info["cascade_prompt_budget"]) * 3:
            break
        if len(turns) == 1:
            raise ValueError("Current user turn and tool context exceed API context budget")
        turns.pop(0)
    # The literal placeholder is only for the existing ingress processor.
    # The API client never forwards placeholder tokens or interprets them as usage.
    return {"prompt": "Remote LLM request", "additional_information": {**info, REQUEST_KEY: raw}}
