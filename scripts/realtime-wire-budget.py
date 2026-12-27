#!/usr/bin/env python3
"""Deterministic wire-size comparison; no network, audio recording or credentials."""
import base64
import json
from math import ceil


def size(event):
    return len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode())


def frame_budget(frame_ms, seconds=60):
    samples = 16000 * frame_ms // 1000
    total_samples = seconds * 16000
    sent = messages = payload = 0
    while sent < total_samples:
        frame = min(samples, total_samples-sent)
        sent += frame
        messages += 1
        payload += size({"type":"input_audio_buffer.append",
                         "audio":base64.b64encode(bytes(frame*2)).decode(),
                         "format":"pcm16","sample_rate_hz":16000,
                         "duration_ms":frame*1000//16000,"audio_end_ms":sent*1000//16000})
    return {"frame_ms":frame_ms,"messages":messages,"json_bytes":payload,
            "raw_pcm_bytes":total_samples*2,"max_extra_packetization_ms":frame_ms-20}


def ack_budget(fragment_ms, interval_ms, seconds=60):
    # Hypothetical fragments only. Actual provider/codec fragment cadence varies.
    count = ceil(seconds*1000/fragment_ms)
    cursors = [min((k+1)*fragment_ms,seconds*1000) for k in range(count)]
    sent, pending = [], None
    for cursor in cursors:
        pending = cursor
        if not sent or cursor - sent[-1] >= interval_ms:
            sent.append(cursor)
            pending = None
    if pending is not None:
        sent.append(pending)
    return {"simulated_fragment_ms":fragment_ms,"ack_interval_ms":interval_ms,
            "messages":len(sent),"last_cursor_ms":sent[-1],
            "json_bytes":sum(size({"type":"playback.ack","response_id":"response_fixture",
                                    "item_id":"item_fixture","played_ms":x,"committed_ms":x}) for x in sent)}


if __name__ == "__main__":
    print(json.dumps({"scope":"offline_synthetic_payload_sizes_not_network_or_latency_measurement",
                      "duration_seconds":60,"input":[frame_budget(ms) for ms in (20,40,60)],
                      "ack":[ack_budget(20,ms) for ms in (20,50,100)],
                      "idle_listen_old_theoretical_max_messages":3000,
                      "idle_listen_new_per_append_messages":0},indent=2))
