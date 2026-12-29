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


def test_media_snapshots_stay_available_to_observer_but_not_public():
    from copy import deepcopy
    from app.performance import Collector

    records = []
    performance = []
    collector = Collector("test-session", records.append, history=True, latency=performance.append)
    collector.upload({"type":"conversation.item.create","item":{"id":"input","type":"message",
                      "role":"user","content":[{"type":"input_text","text":"fixture"}]}}, 1.0)
    collector.observe({"type":"response.created","response":{"id":"reply"}}, 1.1)
    native = {
        "omniduplex_input_item_id":"input",
        "model_turn_id":2,
        "stage_metrics":{"2":{"omni_observed_first_ms":80}},
        "omniduplex_request_trace":{"request_ref":"a"*64,"stages":{
            "2":{"omni_observed_submit_ms":0,"omni_observed_first_ms":80,
                 "omni_observed_finish_ms":90}}},
        "response_request_metrics":{"other":10},
    }
    playback = {"sent_ms":20,"committed_ms":0,"played_ms":0}
    for kind, delta, stamp in (("response.output_audio_transcript.delta","fixture",1.2),
                               ("response.output_audio.delta","AAAAAA==",1.3)):
        event = {"type":kind,"response_id":"reply","item_id":"output","delta":delta,
                 "format":"pcm16","sample_rate_hz":24000,"event_id":"fixture-id",
                 "metadata":{"vllm_omni":deepcopy(native),"epoch":1,"playback":playback,
                             "audio_text_marks":[],"end_of_turn":False}}
        before = deepcopy(event)
        seen = []
        def observe(value):
            seen.append(value)
            collector.observe(value,stamp)
        raw = json.dumps(event, separators=(",",":"))
        public = json.loads(protocol.to_public(raw,observer=observe,
            parsed_audio=event if kind.endswith("audio.delta") else None))
        assert event == before and seen == [before]
        expected = deepcopy(before)
        expected["metadata"]["vllm_omni"].pop("stage_metrics")
        expected["metadata"]["vllm_omni"].pop("omniduplex_request_trace")
        assert public == expected
    terminal = {"type":"response.done","response":{"id":"reply","status":"completed",
                "metadata":{"vllm_omni":native}}}
    # This terminal is deliberately forwarded with the complete summary.
    assert json.loads(protocol.to_public(json.dumps(terminal))) == terminal
    # The collector must have observed the intermediate deltas even if the
    # terminal has no usable snapshot (cancellation/late terminal case).
    collector.observe({"type":"response.done","response":{"id":"reply","status":"completed"}},1.4)
    row = next(value for kind,value in records if kind=="response")
    assert row["ttft_ms"] == 200 and row["ttfa_ms"] == 300
    assert row["stages"]["2"]["omni_observed_first_ms"] == 80
    assert row["trace_detail"]["native_requests"][0]["stages"]["2"]["omni_observed_finish_ms"] == 90
    assert any(event["type"]=="console.performance.first_packet" for event in performance)


def test_compaction_all_provenance_locations_and_only_media_deltas():
    from copy import deepcopy
    def metadata():
        return {"vllm_omni":{"stage_metrics":{"fixture":1},"omniduplex_request_trace":{"fixture":2},
                "omniduplex_input_item_id":"input"}}
    event = {"type":"response.output_audio_transcript.delta","delta":"text",**metadata(),
             "metadata":metadata(),"response":{"metadata":{**metadata(),"duplex_event":metadata()}}}
    source = deepcopy(event)
    public = json.loads(protocol.to_public(json.dumps(event)))
    assert event == source
    for value in (public,public["metadata"],public["response"]["metadata"],
                  public["response"]["metadata"]["duplex_event"]):
        assert value["vllm_omni"] == {"omniduplex_input_item_id":"input"}
    for kind in ("response.done","response.speak","response.output_audio_transcript.done",
                 "response.output_text.delta","playback.acknowledged","overlap.decision"):
        raw = json.dumps({**source,"type":kind})
        assert protocol.to_public(raw) == raw
