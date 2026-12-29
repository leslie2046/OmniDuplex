"""Public model coordinates from the exact profile loaded by the Native process."""
import re

FIELD = "omniduplex_local_models"
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,119})?")
STAGES = {
    "omniduplex_cascade_judged": {0: "asr", 1: "judge", 2: "llm", 3: "tts", 4: "codec"},
    "aura_omni": {0: "asr", 1: "llm", 2: "tts", 3: "codec"},
}
_current = {}


def configure(profile):
    global _current
    roles = STAGES.get(profile.get("pipeline"), {})
    _current = {}
    for stage in profile.get("stages", []):
        role = roles.get(stage.get("stage_id"))
        name = stage.get("model")
        # Never advertise a placeholder for an API Stage or an internal model path.
        if (role and stage.get("backend") != "api" and isinstance(name, str) and MODEL_ID.fullmatch(name)
                and len(name) <= 120 and not any(part.lower().startswith(("od_sk_", "sk-")) for part in name.split("/"))):
            _current[role] = name


def public_models():
    return dict(_current)



def select_cascade_models(profile, environ):
    """Apply explicit deployment selections before model advertisement/startup.

    The same environment is passed to all distributed Native processes.
    Other pipelines and all unrelated YAML fields remain unchanged.
    """
    if profile.get("pipeline") != "omniduplex_cascade_judged":
        return False
    asr_models = ("Qwen/Qwen3-ASR-0.6B", "Qwen/Qwen3-ASR-1.7B")
    tts_models = ("Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice", "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice")
    asr = environ.get("OMNI_LOCAL_ASR_MODEL", asr_models[0])
    tts = environ.get("OMNI_LOCAL_TTS_MODEL", tts_models[0])
    if asr not in asr_models or tts not in tts_models:
        raise ValueError("Unsupported local Cascade model selection")
    stages = profile.get("stages", [])
    targets = {0: asr, 3: tts, 4: tts}
    for stage_id in targets:
        matches = [stage for stage in stages if stage.get("stage_id") == stage_id]
        if len(matches) != 1 or matches[0].get("backend") == "api":
            raise ValueError("Missing local Cascade stage")
    changed = False
    for stage in stages:
        if stage.get("stage_id") in targets:
            model = targets[stage["stage_id"]]
            changed |= stage.get("model") != model
            stage["model"] = model
    return changed
