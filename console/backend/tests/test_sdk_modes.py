"""Public Realtime SDK fields are owned by the authenticated Cascade Gateway."""
import json

import pytest

from app.protocol import SEMANTIC_INTERRUPT, native_event
from app.session_defaults import SessionPolicy


def update(policy, session, *, supported=True):
    return json.loads(native_event(
        {"type": "session.update", "session": session}, policy.model, policy, semantic_route=supported,
    ))["session"]


@pytest.mark.parametrize("modes", [[], ["audio"], ["text", "text"], ["video"], ["audio", "video"], "text", None])
def test_invalid_input_modes(modes):
    with pytest.raises(ValueError):
        update(SessionPolicy("cascade", {}, sdk=True), {"input_modalities": modes})


@pytest.mark.parametrize("session", [
    {"input_modalities": ["text"]},
    {"overlap_policy": "semantic_interrupt"},
])
def test_options_require_first_unlocked_sdk_update(session):
    for policy in (SessionPolicy("cascade", {}, sdk=False), SessionPolicy("aura", {}, sdk=True),
                   SessionPolicy("cascade", {"allow_override": False}, sdk=True)):
        with pytest.raises(ValueError):
            update(policy, session.copy())
    policy = SessionPolicy("cascade", {}, sdk=True)
    update(policy, {})
    with pytest.raises(ValueError):
        update(policy, session.copy())


@pytest.mark.parametrize("fields", [
    {"modalities": ["text"]}, {"turn_detection": None},
    {"turn_detection": {"interrupt_response": True}}, {"turn_detection": {"create_response": False}},
    {"audio": {"input": {"turn_detection": None}}}, {"playback_commit_policy": "commit_all_on_done"},
    {"extra_body": {SEMANTIC_INTERRUPT: True}},
])
def test_incompatible_semantic_requests_fail(fields):
    with pytest.raises(ValueError):
        update(SessionPolicy("cascade", {}, sdk=True), {"overlap_policy": "semantic_interrupt", **fields})


def test_semantic_session_uses_native_mapping_and_cannot_drop_to_listen_only():
    policy = SessionPolicy("cascade", {"overlap_policy": "barge_in_on_speech"}, sdk=True)
    with pytest.raises(ValueError, match="semantic_interrupt_route_unavailable"):
        update(policy, {"overlap_policy": "semantic_interrupt"}, supported=False)
    policy = SessionPolicy("cascade", {"overlap_policy": "barge_in_on_speech"}, sdk=True)
    base = {"overlap_policy": "semantic_interrupt", "input_modalities": ["audio", "text"]}
    for fields in (base, {"instructions": "next"}):
        session = update(policy, fields)
        assert "input_modalities" not in session
        assert session["overlap_policy"] == "listen_only"
        assert session["turn_detection"]["interrupt_response"] is False
        assert session["turn_detection"]["create_response"] is True
        assert session["playback_commit_policy"] == "ack_only"
        assert session["extra_body"][SEMANTIC_INTERRUPT] is True
    with pytest.raises(ValueError):
        update(policy, {"overlap_policy": "listen_only"})


@pytest.mark.parametrize("inputs", [["text"], ["text", "audio"]])
@pytest.mark.parametrize("outputs", [["text"], ["text", "audio"]])
def test_input_is_independent_of_reply(inputs, outputs):
    policy = SessionPolicy("cascade", {"vad_mode": "semantic_vad"}, sdk=True)
    session = update(policy, {"input_modalities": inputs, "modalities": outputs})
    assert "input_modalities" not in session
    assert session["modalities"] == outputs
    assert (session["turn_detection"] is None) == (inputs == ["text"])


def test_text_input_protects_subsequent_messages_and_allows_function_results():
    policy = SessionPolicy("cascade", {"overlap_policy": "semantic_interrupt"}, sdk=True)
    first = update(policy, {"input_modalities": ["text"], "modalities": ["text", "audio"]})
    assert first["turn_detection"] is None
    assert SEMANTIC_INTERRUPT not in first.get("extra_body", {})
    assert not update(policy, {"instructions": "next"}).get("turn_detection")
    for event in ({"type": "input_audio_buffer.commit"}, {"type": "input_audio_buffer.append", "audio": "AAAA"},
                  {"type": "conversation.item.create", "item": {"type": "message", "role": "user",
                                                              "content": [{"type": "input_audio", "audio": "AAAA"}]}}):
        with pytest.raises(ValueError, match="text_input_only"):
            native_event(event, policy=policy)
    with pytest.raises(ValueError, match="text_input_only"):
        update(policy, {"audio": {"input": {"turn_detection": {"type": "server_vad"}}}})
    for item in ({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
                 {"type": "function_call_output", "call_id": "demo", "output": "{}"}):
        native_event({"type": "conversation.item.create", "item": item}, policy=policy)


@pytest.mark.parametrize("tool", [
    {"type": "mcp", "server_url": "https://example.invalid"},
    {"type": "function", "name": "clock", "server_url": "https://example.invalid"},
    {"type": "function", "name": "clock", "execution": {"type": "mcp"}},
])
def test_client_tools_are_functions_only(tool):
    with pytest.raises(ValueError, match="unsupported_tools"):
        update(SessionPolicy("cascade", {}, sdk=True), {"input_modalities": ["text"], "tools": [tool]})


def test_explicit_inputs_exclude_video_and_keep_application_output_defaults():
    policy = SessionPolicy("cascade", {"output_audio": False}, sdk=True)
    assert update(policy, {"input_modalities": ["text"]})["modalities"] == ["text"]
    with pytest.raises(ValueError, match="text_input_only"):
        native_event({"type": "conversation.item.create", "item": {
            "content": [{"type": "input_audio", "audio": "AAAA"}],
        }}, policy=policy)
    policy = SessionPolicy("cascade", {}, sdk=True)
    update(policy, {"input_modalities": ["text", "audio"]})
    with pytest.raises(ValueError, match="unsupported_input_modality"):
        native_event({"type": "input_audio_buffer.append", "audio": "AAAA", "video_frames": ["frame"]}, policy=policy)


def test_semantic_only_request_and_late_negotiation():
    session = update(SessionPolicy("cascade", {}, sdk=True), {"overlap_policy": "semantic_interrupt"})
    assert session["extra_body"][SEMANTIC_INTERRUPT] is True
    assert session["modalities"] == ["text", "audio"]
    policy = SessionPolicy("cascade", {}, sdk=True)
    native_event({"type": "input_audio_buffer.append", "audio": "AAAA"}, policy=policy)
    with pytest.raises(ValueError, match="sdk_override_unavailable"):
        update(policy, {"input_modalities": ["text"]})


def test_function_registration_does_not_authorize_mcp_configuration():
    function = {"type": "function", "name": "clock", "parameters": {"type": "object"}}
    assert update(SessionPolicy("cascade", {}, sdk=True), {"tools": [function]})["tools"] == [function]
    for fields in ({"mcp_servers": []}, {"extra_body": {"mcp": True}},
                   {"tools": [function, {"type": "mcp", "name": "another"}]}):
        with pytest.raises(ValueError):
            update(SessionPolicy("cascade", {}, sdk=True), fields)

@pytest.mark.parametrize("policy", ["barge_in_on_speech", "listen_only", "semantic_interrupt"])
@pytest.mark.parametrize("override", [False, True])
def test_text_overlap_is_independent_of_vad(policy, override):
    settings = SessionPolicy("cascade", {} if override else {"overlap_policy": policy}, sdk=True)
    wire = update(settings, {"input_modalities": ["text"], **({"overlap_policy": policy} if override else {})})
    assert wire["turn_detection"] is None
    assert wire["overlap_policy"] == "listen_only"
    assert wire["playback_commit_policy"] == "ack_only"
    assert wire["extra_body"]["omniduplex_text_overlap"] == policy
    assert update(settings, {"instructions": "next"})["extra_body"]["omniduplex_text_overlap"] == policy
    with pytest.raises(ValueError):
        update(SessionPolicy("cascade", {}, sdk=True), {"extra_body": {"omniduplex_text_overlap": policy}})


@pytest.mark.parametrize("default", [None, "semantic_interrupt", "listen_only", "barge_in_on_speech"])
@pytest.mark.parametrize("override,interrupt", [("listen_only",False),("barge_in_on_speech",True)])
@pytest.mark.parametrize("nested", [False, True])
def test_effective_override_synchronizes_vad_bit(default, override, interrupt, nested):
    defaults = {} if default is None else {"overlap_policy":default}
    policy = SessionPolicy("cascade", defaults, sdk=True)
    detector = {"type":"server_vad", "create_response":False, "interrupt_response":not interrupt,
                "silence_duration_ms":789}
    encoded = {"audio":{"input":{"turn_detection":detector}}} if nested else {"turn_detection":detector}
    result = update(policy,{"overlap_policy":override, **encoded})
    assert result["overlap_policy"] == override
    assert result["turn_detection"] == {**detector,"interrupt_response":interrupt}
    assert result["turn_detection"]["create_response"] is False
    assert SEMANTIC_INTERRUPT not in result.get("extra_body", {})
    assert "turn_detection" not in update(policy,{"instructions":"next"})
    replacement = "barge_in_on_speech" if not interrupt else "listen_only"
    with pytest.raises(ValueError, match="turn_detection_required_for_overlap_override"):
        update(policy,{"overlap_policy":replacement})
    changed = update(policy,{"overlap_policy":replacement,"turn_detection":dict(detector)})
    assert changed["turn_detection"] == {**detector,"interrupt_response":not interrupt}

@pytest.mark.parametrize("default", ["listen_only", "barge_in_on_speech"])
def test_locked_app_controls_vad_bit(default):
    policy = SessionPolicy("cascade", {"allow_override":False,"overlap_policy":default}, sdk=True)
    result = update(policy,{"overlap_policy":"listen_only" if default != "listen_only" else "barge_in_on_speech",
        "turn_detection":{"type":"server_vad", "create_response":False}})
    assert result["overlap_policy"] == default
    assert result["turn_detection"]["interrupt_response"] is (default == "barge_in_on_speech")
    assert result["turn_detection"]["create_response"] is False


def test_implicit_or_disabled_detector_is_not_invented_without_voice_negotiation():
    policy = SessionPolicy("cascade", {}, sdk=True)
    assert "turn_detection" not in update(policy,{"overlap_policy":"listen_only"})
    with pytest.raises(ValueError, match="turn_detection_required_for_overlap_override"):
        update(policy,{"overlap_policy":"barge_in_on_speech"})
    policy = SessionPolicy("cascade", {}, sdk=True)
    voice = update(policy,{"input_modalities":["text","audio"],"overlap_policy":"listen_only"})
    assert voice["turn_detection"] == {"type":"semantic_vad", "interrupt_response":False}
    update(policy,{"turn_detection":None})
    with pytest.raises(ValueError, match="turn_detection_required_for_overlap_override"):
        update(policy,{"overlap_policy":"listen_only"})
    text = update(SessionPolicy("cascade", {}, sdk=True),{"overlap_policy":"barge_in_on_speech","turn_detection":None})
    assert text["turn_detection"] is None
    assert text["extra_body"]["omniduplex_text_overlap"] == "barge_in_on_speech"


def test_invalid_override_and_conflicting_detectors_rejected():
    for fields in ({"overlap_policy":"unrecognized","turn_detection":{"type":"server_vad"}},
                   {"overlap_policy":"listen_only","turn_detection":None,"audio":{"input":{"turn_detection":{"type":"server_vad"}}}}):
        with pytest.raises(ValueError):
            update(SessionPolicy("cascade", {}, sdk=True), fields)
