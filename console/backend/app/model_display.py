"""Canonical display data, not model binding or protocol identities."""
import re
from typing import Annotated, Literal
from pydantic import BaseModel, Field

Role = Literal["asr", "judge", "llm", "tts", "codec"]
MODEL_FIELD = "omniduplex_local_models"
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?")
PublicModels = dict[Role, Annotated[str, Field(max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?$")]]
ROLES = {"asr", "judge", "llm", "tts", "codec"}


class ModelRoutes(BaseModel):
    local: PublicModels = Field(default_factory=dict)
    managed: PublicModels = Field(default_factory=dict)


class LocalModelInventory(BaseModel):
    cascade: ModelRoutes = Field(default_factory=ModelRoutes)
    aura: ModelRoutes = Field(default_factory=ModelRoutes)


def local_models(value):
    if not isinstance(value, dict):
        return {}
    return {role: name for role in ROLES if isinstance(name := value.get(role), str)
            and len(name) <= 120 and MODEL_ID.fullmatch(name)
            and not any(p.lower().startswith(("od_sk_", "sk-")) for p in name.split("/"))}


def model_label(provider, model_id):
    if not model_id:
        return None
    if not provider:
        return model_id.replace("/", " / ", 1) if "/" in model_id else f"本地推理 / {model_id}"
    if model_id.lower().startswith(provider.lower() + "/"):
        model_id = model_id[len(provider)+1:]
    return f"{provider} / {model_id}"
