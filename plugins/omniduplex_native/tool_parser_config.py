"""Declared Native tool adapters; never infer a parser from model names."""
from collections.abc import Mapping

FIELD = "omniduplex_tool_parser"
# These adapters have verified the existing streaming speech scanner's
# tool-call envelope (or provide structured calls via the remote API).
STREAM_SAFE = frozenset({"qwen3_xml", "qwen3_json", "openai_api"})


def declared_parser(model_config, *, override=None, lookup):
    """Choose and validate the deployment declaration against vLLM's registry.

    A missing/explicit null declaration disables native tools. An operator's
    nonempty existing OMNI_TOOL_PARSER override takes precedence. Adapter
    compatibility with the actual chat template remains a deployment contract.
    """
    metadata = getattr(model_config, "hf_overrides", None)
    declaration = metadata.get(FIELD) if isinstance(metadata, Mapping) else None
    value = override if override else declaration
    if value is None:
        return None
    if (not isinstance(value, str) or not value or value != value.strip()
            or value == "openai_api"):
        raise ValueError("Invalid Native tool parser declaration")
    try:
        parser = lookup(value)
        if parser is None:
            raise ValueError
    except Exception:
        raise ValueError(f"Native tool parser is not registered: {value}") from None
    return value


def supports_streaming_speech(parser):
    return parser in STREAM_SAFE
