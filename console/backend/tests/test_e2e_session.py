import pytest

from app.e2e_session import MODEL, NATIVE_MODEL, VoiceSession, validate_defaults


def start(session):
    event = session.upload({"type":"session.update", "session":{"model":MODEL}})
    assert event["session"]["model"] == NATIVE_MODEL
    assert event["session"]["turn_detection"] is None
    assert session.confirm({"type":"session.updated","session":event["session"]})
    return event


def test_model_native_session_and_voice():
    s = VoiceSession({"instructions":"你好"})
    e = start(s)
    assert e["session"]["instructions"] == "你好"
    assert s.upload({"type":"input_audio_buffer.append","audio":"AAAAAA=="})["audio"] == "AAAAAA=="
    with pytest.raises(ValueError):
        s.upload({"type":"session.update","session":{}})


@pytest.mark.parametrize("options", [
    {"temperature":0.2}, {"tools":[]}, {"turn_detection":{"type":"server_vad"}},
    {"modalities":["text"]}, {"overlap_policy":"semantic_interrupt"},
    {"extra_body":{"force_listen_count":True}}, {"ref_audio":"AAAA"},
    {"model":"cascade"}, {"sample_rate_hz":24000},
])
def test_rejects_unavailable_capabilities(options):
    with pytest.raises(ValueError):
        VoiceSession({}).upload({"type":"session.update","session":options})


@pytest.mark.parametrize("kind", ["response.create", "input_audio_buffer.commit",
    "conversation.item.create", "speech.create", "playground.output.update"])
def test_no_cascade_events(kind):
    s = VoiceSession({})
    start(s)
    with pytest.raises(ValueError):
        s.upload({"type":kind})


def test_not_ready_and_video_required():
    s = VoiceSession({})
    e = s.upload({"type":"session.update","session":{}})
    with pytest.raises(ValueError):
        s.upload({"type":"input_audio_buffer.append","audio":"AAAAAA=="})
    e["session"]["capabilities"] = {"requires_video_input":True}
    with pytest.raises(ValueError):
        s.confirm({"type":"session.created","session":e["session"]})
    assert not s.ready


def test_locked_prompt_and_defaults():
    for bad in ({"temperature":0.1},{"allow_override":1},{"instructions":123}):
        with pytest.raises(ValueError):
            validate_defaults(bad)
    s=VoiceSession({"allow_override":False,"instructions":"original"})
    with pytest.raises(ValueError):
        s.upload({"type":"session.update","session":{"instructions":"changed"}})
    assert start(s)["session"]["instructions"] == "original"


@pytest.mark.parametrize("fields", [
    {"audio":"AAAA"}, {"audio":"***"}, {"audio":"AAAAAA==","sample_rate_hz":24000},
    {"audio":"AAAAAA==","duration_ms":500}, {"audio":"AAAAAA==","video_frames":[]},
])
def test_invalid_pcm(fields):
    s=VoiceSession({})
    start(s)
    with pytest.raises(ValueError):
        s.upload({"type":"input_audio_buffer.append",**fields})


def response(s, rid, item, samples=24):
    import base64
    assert s.observe({"type":"response.created","response":{"id":rid}})
    event={"type":"response.output_audio.delta","response_id":rid,"item_id":item,
           "delta":base64.b64encode(bytes(samples*2)).decode(),"sample_rate_hz":24000}
    assert s.observe(event)
    return event


def test_cancel_ack_boundaries_and_next_response():
    s=VoiceSession({})
    start(s)
    old=response(s,"old","item-old",25)
    ack={"type":"playback.ack","response_id":"old","item_id":"item-old",
         "played_ms":1,"committed_ms":1}
    with pytest.raises(ValueError):
        s.upload({**ack,"played_ms":2,"committed_ms":2})
    with pytest.raises(ValueError):
        s.upload({**ack,"item_id":"foreign"})
    assert s.upload(ack)==ack
    assert s.upload(ack) is None
    assert s.upload({"type":"response.cancel","response_id":"old"})
    assert not s.observe(old)
    assert s.upload({"type":"output_audio_buffer.clear","response_id":"old"})
    assert s.observe({"type":"response.done","response":{"id":"old","status":"cancelled"}})
    fresh=response(s,"new","item-new")
    assert s.upload(ack) is None
    assert s.upload({"type":"response.cancel","response_id":"old"}) is None
    assert not s.observe(old)
    assert s.observe(fresh)
    assert s.observe({"type":"response.done","response":{"id":"new","status":"completed"}})


def test_schema_and_dedicated_route():
    from app.model_schema import catalog
    from app.config import Settings
    profile=catalog().profiles[MODEL]
    assert profile.models == [NATIVE_MODEL] and not profile.parameters
    values=dict(_env_file=None,database_url="postgresql+psycopg://localhost/fake",
                origin="https://console.test",oidc_issuer="https://oidc.test",
                oidc_client_id="test",oidc_client_secret="test",
                e2e_upstream="ws://e2e:8090/v1/realtime")
    cfg=Settings(**values)
    assert cfg.upstreams_for(MODEL)==(values["e2e_upstream"],)
    assert cfg.e2e_max_sessions==1
    with pytest.raises(ValueError):
        Settings(**values,cascade_upstream=values["e2e_upstream"])
    with pytest.raises(ValueError):
        Settings(**{**values,"e2e_upstream":"ws://e2e:8090/other"})


def test_draining_old_response_does_not_cancel_latest():
    s=VoiceSession({})
    start(s)
    old=response(s,"old","old-item")
    response(s,"new","new-item")
    assert s.upload({"type":"response.cancel","response_id":"old"}) is None
    assert s.upload({"type":"playback.ack","response_id":"old","item_id":"old-item",
                     "played_ms":1,"committed_ms":1})
    assert s.observe({**old,"metadata":{"epoch":2}})
    assert s.observe({"type":"response.done","response":{"id":"old","status":"completed"}})
    assert s.upload({"type":"output_audio_buffer.clear","response_id":"old"})
    assert not s.observe(old)
    assert s.upload({"type":"response.cancel","response_id":"new"})
