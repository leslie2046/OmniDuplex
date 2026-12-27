import json
from app import protocol


def test_preparsed_audio_no_second_decode_and_same_wire(monkeypatch):
    event={"type":"response.output_audio.delta","delta":"AAAA","response_id":"fixture"}
    raw=json.dumps(event)
    seen=[]
    expected=protocol.to_public(raw,observer=seen.append)
    assert seen==[event]
    seen.clear()
    monkeypatch.setattr(protocol,"parse_event",lambda _raw: (_ for _ in ()).throw(AssertionError("duplicate JSON decode")))
    assert protocol.to_public(raw,observer=seen.append,parsed_audio=event)==expected
    assert seen==[event]


def test_preparsed_audio_redaction_still_reparses():
    token="odr1_"+("a"*80)+"."+("b"*64)
    event={"type":"response.output_audio.delta","delta":"AAA", "metadata":{"error":token}}
    raw=json.dumps(event)
    seen=[]
    expected=protocol.to_public(raw)
    assert protocol.to_public(raw,observer=seen.append,parsed_audio=event)==expected
    assert seen and token not in json.dumps(seen)
    assert token not in expected
