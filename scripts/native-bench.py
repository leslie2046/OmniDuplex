#!/usr/bin/env python3
"""Concurrent native Realtime admission and turn benchmark (requires websockets).

Explicit commits bypass Smart Turn. Direct Native metrics use the benchmark client clock, not Gateway metrics; voice first-packet latency starts at final ASR.
Audio is sent at real-time pace. No model or server configuration is modified.
"""
import argparse
import asyncio
import base64
import json
import math
import time
import uuid
import wave
from urllib.parse import urlencode

import websockets


def load_audio(path):
    if not path:
        return None
    with wave.open(path, "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected mono PCM16 WAV at 16 kHz")
        data = wav.readframes(wav.getnframes())
    if not data:
        raise ValueError("Empty WAV")
    return data


def percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    return round(values[max(0, math.ceil(len(values) * q) - 1)], 1)


async def worker(index, args, pcm, ready, go, results):
    session = {"client": index, "admitted": False, "turns": []}
    results[index] = session
    suffix = urlencode({"duplex": 1, "autostart": 0, "model": args.model})
    url = args.url + ("&" if "?" in args.url else "?") + suffix
    announced = False
    try:
        async with websockets.connect(url, max_size=16 * 1024 * 1024,
                                      open_timeout=args.timeout) as ws:
            async def send(kind, **fields):
                await ws.send(json.dumps({"type": kind, "event_id": uuid.uuid4().hex, **fields}))

            async def receive(deadline):
                msg = json.loads(await asyncio.wait_for(ws.recv(), max(0.001, deadline - time.monotonic())))
                if msg.get("type") == "error":
                    raise RuntimeError(json.dumps(msg.get("error", msg), ensure_ascii=False))
                return time.monotonic(), msg

            await send("session.update", session={
                "model": args.model, "modalities": ["text", "audio"] if pcm else ["text"],
                "instructions": "简短回答用户的问题。对于要求原样返回的编号，只返回该编号。",
                "input_audio_format": "pcm16", "output_audio_format": "pcm16",
                "sample_rate_hz": 16000, "turn_detection": None,
                "extra_body": {"auto_response": False}})
            deadline = time.monotonic() + args.timeout
            while True:
                _, msg = await receive(deadline)
                if msg.get("type") == "session.created":
                    session["session_id"] = msg.get("session", {}).get("id")
                    break
            session["admitted"] = True
            ready.put_nowait(index)
            announced = True
            await go.wait()

            for turn in range(args.rounds):
                marker = "BENCH" + uuid.uuid4().hex[:12].upper()
                row = {"round": turn + 1, "ok": False}
                session["turns"].append(row)
                try:
                    if pcm:
                        feed_start = time.monotonic()
                        for offset in range(0, len(pcm), 1600):
                            chunk = pcm[offset:offset+1600]
                            await send("input_audio_buffer.append",
                                       audio=base64.b64encode(chunk).decode("ascii"))
                            await asyncio.sleep(max(0, feed_start + (offset + len(chunk))/32000 - time.monotonic()))
                        start = time.monotonic()
                        await send("input_audio_buffer.commit")
                    else:
                        start = time.monotonic()
                        await send("conversation.item.create", item={
                            "id": "item_" + uuid.uuid4().hex, "type": "message", "role": "user",
                            "content": [{"type": "input_text", "text": "请只原样返回编号 " + marker}]})
                    await send("response.create")
                    deadline = start + args.timeout
                    first_text = first_audio = None
                    metric_start = None if pcm else start
                    output = []
                    audio_bytes = 0
                    while True:
                        at, msg = await receive(deadline)
                        kind = msg.get("type")
                        if kind in {"conversation.item.input_audio_transcription.completed", "conversation.item.input_audio_transcription.done", "input_audio_transcript.done", "asr.transcript"}:
                            transcript = msg.get("transcript") or msg.get("text") or msg.get("delta")
                            if isinstance(transcript,str) and transcript.strip() and metric_start is None:
                                metric_start = at
                        elif kind in {"response.output_text.delta", "response.text.delta",
                                    "response.output_audio_transcript.delta", "response.audio_transcript.delta"}:
                            delta = msg.get("delta", "")
                            if isinstance(delta,str) and delta.strip():
                                first_text = first_text or at
                                output.append(delta)
                        elif kind in {"response.output_audio.delta", "response.audio.delta"}:
                            delta = msg.get("delta") or msg.get("audio")
                            if delta:
                                first_audio = first_audio or at
                                audio_bytes += len(base64.b64decode(delta))
                        elif kind == "response.listen":
                            raise RuntimeError("Unexpected response.listen")
                        elif kind == "response.done":
                            status = msg.get("response", {}).get("status")
                            row.update(metric_source="native_direct_client",
                                       ttft_ms=round((first_text-metric_start)*1000, 1) if first_text is not None and metric_start is not None and first_text>=metric_start else None,
                                       ttfa_ms=round((first_audio-metric_start)*1000, 1) if first_audio is not None and metric_start is not None and first_audio>=metric_start else None,
                                       total_ms=round((at-start)*1000, 1), audio_bytes=audio_bytes,
                                       text="".join(output), status=status)
                            if status != "completed" or (pcm and not audio_bytes) or (not pcm and not first_text):
                                raise RuntimeError("Incomplete response: " + str(status))
                            if not pcm:
                                row["expected_marker"] = marker
                                row["marker_match"] = marker in row["text"]
                                if not row["marker_match"]:
                                    raise RuntimeError("Expected unique marker missing (possible instruction failure or isolation issue)")
                            row["ok"] = True
                            break
                except Exception as exc:
                    row["error"] = str(exc)
                    break
                finally:
                    print(json.dumps({"client": index, **row}, ensure_ascii=False), flush=True)
    except Exception as exc:
        session["error"] = str(exc)
    finally:
        if not announced:
            ready.put_nowait(index)


async def run(args):
    pcm = load_audio(args.wav)
    ready, go = asyncio.Queue(), asyncio.Event()
    results = {}
    tasks = [asyncio.create_task(worker(i, args, pcm, ready, go, results))
             for i in range(1, args.concurrency + 1)]
    try:
        for _ in tasks:
            await asyncio.wait_for(ready.get(), args.timeout + 5)
        admitted = sum(s["admitted"] for s in results.values())
        print(json.dumps({"phase": "admission", "requested": args.concurrency,
                          "admitted": admitted}, ensure_ascii=False), flush=True)
        started = time.monotonic()
        go.set()
        await asyncio.gather(*tasks)
        elapsed = time.monotonic() - started
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    rows = [r for s in results.values() for r in s["turns"]]
    good = [r for r in rows if r["ok"]]
    expected = args.concurrency * args.rounds
    summary = {"requested_sessions": args.concurrency, "admitted_sessions": admitted,
               "expected_turns": expected, "completed_turns": len(good),
               "failed_or_missing_turns": expected-len(good),
               "elapsed_s": round(elapsed, 3),
               "completed_turns_per_s": round(len(good)/max(elapsed, 0.001), 3)}
    for key in ("ttft_ms", "ttfa_ms", "total_ms"):
        vals = [r[key] for r in good if r.get(key) is not None]
        summary[key] = {name: percentile(vals, q) for name, q in
                        (("p50", .50), ("p95", .95), ("p99", .99))}
    report = {"summary": summary, "sessions": list(results.values())}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    return 0 if len(good) == expected and admitted == args.concurrency else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="ws://127.0.0.1:8090/v1/realtime")
    p.add_argument("--model", default="Qwen/Qwen3-ASR-1.7B")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--wav")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--output")
    args = p.parse_args()
    if min(args.concurrency, args.rounds) < 1 or args.timeout <= 0:
        p.error("concurrency, rounds and timeout must be positive")
    raise SystemExit(asyncio.run(run(args)))
