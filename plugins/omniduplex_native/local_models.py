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
