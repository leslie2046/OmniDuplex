import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.protocol import native_event
from app.session_defaults import (
    SMART_TURN_PRESETS, ServiceSessionDefaults, SessionDefaults, SessionPolicy, SmartTurnParameters, legacy_smart_turn,
)


def forwarded(defaults, session, *, model="cascade", policy=None):
    return json.loads(native_event({"type": "session.update", "session": {"model": model, **deepcopy(session)}},
                                  model, policy or SessionPolicy(model, defaults)))["session"]


@pytest.mark.parametrize(("preset", "timing"), [("fast", (300, 900)), ("balanced", (500, 1500)), ("patient", (1000, 3000))])
def test_preset_is_the_exact_native_turn_policy(preset, timing):
    result = forwarded({"smart_turn": {"preset": preset, "preset_version": "console_v1"}}, {})
    assert result["turn_detection"] == {
        "type": "semantic_vad", "create_response": True, "eagerness": "auto",
        **SMART_TURN_PRESETS[preset].model_dump(),
    }
    assert (result["turn_detection"]["candidate_silence_ms"], result["turn_detection"]["max_silence_ms"]) == timing
    assert "smart_turn" not in result and "extra_body" not in result
    assert "preset_version" not in result["turn_detection"]


def test_unchanged_legacy_and_server_vad_do_not_get_new_fields():
    assert "turn_detection" not in forwarded({}, {})
    assert legacy_smart_turn(None) is None
    legacy = forwarded({"silence_ms": 700}, {})["turn_detection"]
    assert legacy == {"type": "semantic_vad", "create_response": True, "eagerness": "auto",
                      "candidate_silence_ms": 700, "max_silence_ms": 3000}
    vad = forwarded({"vad_mode": "server_vad", "silence_ms": 700, "smart_turn": {"preset": "fast"}}, {})
    assert vad["turn_detection"] == {"type": "server_vad", "create_response": True, "silence_duration_ms": 700}
    aura = forwarded({"smart_turn": {"preset": "fast"}}, {}, model="aura")
    assert "turn_detection" not in aura


def test_client_lock_and_override_follow_existing_mode_and_text_policy():
    custom = {"candidate_silence_ms": 730, "max_silence_ms": 4100, "completion_threshold": .65}
    defaults = {"vad_mode": "semantic_vad", "overlap_policy": "listen_only", "silence_ms": 700,
                "smart_turn": {"preset": "custom", "parameters": custom}}
    locked = SessionPolicy("cascade", {**defaults, "allow_override": False})
    for request in ({"type": "server_vad", "silence_duration_ms": 125},
                    {"type": "semantic_vad", "eagerness": "high", "candidate_silence_ms": 300,
                     "max_silence_ms": 600, "completion_threshold": .2}):
        t = forwarded(None, {"turn_detection": request}, policy=locked)["turn_detection"]
        assert t == {"type": "semantic_vad", "eagerness": "auto", "create_response": True,
                     "interrupt_response": False, **custom}
    assert forwarded(None, {"turn_detection": None, "modalities": ["text"]}, policy=locked)["turn_detection"] is None
    open_policy = SessionPolicy("cascade", defaults)
    t = forwarded(None, {"turn_detection": {"type": "semantic_vad", "candidate_silence_ms": 600,
                                            "completion_threshold": .7}}, policy=open_policy)["turn_detection"]
    assert t["candidate_silence_ms"] == 600 and t["max_silence_ms"] == 4100 and t["completion_threshold"] == .7
    t = forwarded(defaults, {"turn_detection": {"type": "server_vad", "silence_duration_ms": 450}})["turn_detection"]
    assert t == {"type": "server_vad", "silence_duration_ms": 450, "create_response": True,
                 "interrupt_response": False}


@pytest.mark.parametrize("bad", [
    {"candidate_silence_ms": 31}, {"candidate_silence_ms": "32"}, {"candidate_silence_ms": 8001},
    {"max_silence_ms": 399}, {"max_silence_ms": 30001}, {"completion_threshold": 0},
    {"completion_threshold": 1.01}, {"completion_threshold": float("nan")}, {"completion_threshold": True},
    {"model_path": "/other"}, {"eagerness": "low"},
])
def test_reject_invalid_custom_settings(bad):
    with pytest.raises(ValidationError):
        SmartTurnParameters.model_validate({"candidate_silence_ms": 400, "max_silence_ms": 3000,
                                            "completion_threshold": .5, **bad})


def test_named_presets_accept_no_hidden_values_and_env_schema_is_unchanged():
    with pytest.raises(ValidationError):
        SessionDefaults(smart_turn={"preset": "fast", "parameters": SMART_TURN_PRESETS["fast"]})
    with pytest.raises(ValidationError):
        SessionDefaults(smart_turn={"preset": "custom"})
    with pytest.raises(ValidationError):
        ServiceSessionDefaults.model_validate({"smart_turn": {"preset": "fast"}})



def test_tuned_apps_apply_policy_to_native_audio_input_alias():
    defaults = {"vad_mode": "semantic_vad", "allow_override": False, "smart_turn": {"preset": "balanced"}}
    valid = {"type": "semantic_vad", "candidate_silence_ms": 620, "max_silence_ms": 4000}
    payload = {"audio": {"input": {"sample_rate_hz": 16000, "turn_detection": valid}}}
    result = forwarded(defaults, payload)
    assert result["audio"] == {"input": {"sample_rate_hz": 16000}}
    assert result["turn_detection"]["candidate_silence_ms"] == 500
    assert result["turn_detection"]["max_silence_ms"] == 3000
    assert result["turn_detection"]["completion_threshold"] == .5
    text = forwarded(defaults, {"modalities": ["text"], "audio": {"input": {"turn_detection": None}}})
    assert text["turn_detection"] is None
    with pytest.raises(ValueError, match="conflicting_turn_detection"):
        forwarded(defaults, {"turn_detection": {"type": "semantic_vad"}, **payload})
    with pytest.raises(ValueError, match="turn_detection_locked"):
        forwarded(defaults, {"turn_detection": None, "modalities": ["audio", "text"]})


@pytest.mark.parametrize(("preset", "timing"), [("fast", (300, 2000)), ("balanced", (500, 3000)), ("patient", (1500, 8000))])
def test_old_preset_is_unchanged_and_revision_is_app_only(preset, timing):
    legacy = {"smart_turn": {"preset": preset}, "allow_override": False}
    wire = forwarded(legacy, {})["turn_detection"]
    assert (wire["candidate_silence_ms"], wire["max_silence_ms"], wire["completion_threshold"]) == (*timing, .5)
    assert SessionDefaults.model_validate(legacy).model_dump(exclude_none=True) == legacy
    custom = {"candidate_silence_ms": 650, "max_silence_ms": 3000, "completion_threshold": .5}
    with pytest.raises(ValidationError):
        SessionDefaults(smart_turn={"preset": "custom", "parameters": custom, "preset_version": "console_v1"})
    with pytest.raises(ValidationError):
        SessionDefaults(smart_turn={"preset": "balanced", "preset_version": "future"})


@pytest.mark.parametrize("allow_override", [True,False])
@pytest.mark.parametrize("preset", ["fast","balanced","patient"])
def test_performance_client_inherits_actual_application_preset(allow_override, preset):
    # Use the benchmark entry point and real Gateway normalization/policy.
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    from app.wire_profile import WireProfile
    root=Path(__file__).resolve().parents[3]
    runner=runpy.run_path(str(root/"scripts"/"realtime-performance.py"))
    client=runner["Client"]("ws://fixture","od_sk_fixture","api",SimpleNamespace(max_output_tokens=128))
    event={"type":"session.update","session":client.requested_session()}
    WireProfile().normalize_upload(event)
    policy=SessionPolicy("cascade",{"allow_override":allow_override,"vad_mode":"semantic_vad",
        "smart_turn":{"preset":preset,"preset_version":"console_v1"}},sdk=True)
    applied=json.loads(native_event(event,"cascade",policy))["session"]
    for field,expected in SMART_TURN_PRESETS[preset].model_dump().items():
        assert applied["turn_detection"][field] == expected
    assert applied["turn_detection"]["create_response"] is True
    assert applied["extra_body"]["auto_response"] is False
    result=runner["vad_readback"](applied)
    assert result["vad_readback"]=="confirmed" and result["vad_readback_location"]=="top_level"
