"""Trusted request-scoped failures. Never place provider bodies on the wire."""

_CODES = frozenset({
    "api_asr_turn_failed", "api_llm_turn_failed", "api_tts_turn_failed", "request_context_budget_exceeded",
    "native_tts_input_stream_closed",
})
_STAGE_CODES = {"llm":"api_llm_turn_failed", "tts":"api_tts_turn_failed"}
_PREFIX = "omniduplex_provider_turn:"
_MESSAGES = {
    "api_asr_turn_failed":"API ASR request failed",
    "api_llm_turn_failed":"API LLM request failed",
    "api_tts_turn_failed":"API TTS request failed",
    "native_tts_input_stream_closed":"Native TTS input stream closed before turn completion",
    "request_context_budget_exceeded":"Current turn exceeds the API context budget",
}


class TurnFailure(ValueError):
    """A validated operation failed, while its connection remains usable."""
    def __init__(self, code, message=None):
        if code not in _CODES:
            raise ValueError("Invalid recoverable turn failure code")
        self.code = code
        super().__init__(message or _MESSAGES[code])


def stage_marker(stage):
    return _PREFIX + _STAGE_CODES[stage]


def stage_failure(reason):
    if isinstance(reason, str) and reason.startswith(_PREFIX):
        code = reason[len(_PREFIX):]
        if code in _CODES:
            return TurnFailure(code)
    return None
