#!/usr/bin/env python3
"""Benchmark the private API TTS stage with fixed, paced text deltas."""

import argparse
import asyncio
import json
import math
import time
from uuid import uuid4

from omniduplex_native.api_tts_profile import MAX_TEXT, RATE, SOCKET_PATH, SpeechUpdate
from omniduplex_native.api_tts_routes import descriptor
from omniduplex_native.api_tts_transport import TTSStageTransport


async def measure(args, session):
    request_id = uuid4().hex
    tts = TTSStageTransport(args.socket)
    chunks = [args.text[i:i + args.chunk_chars] for i in range(0, len(args.text), args.chunk_chars)]
    start = time.monotonic()
    sent_eof = None
    first_audio = None
    last_audio = None
    total_bytes = 0
    max_gap = 0

    def ms(value):
        return round(value * 1000, 1)

    async def feed():
        nonlocal sent_eof
        for text in chunks[1:]:
            await asyncio.sleep(args.chunk_ms / 1000)
            await tts.append_text_async(SpeechUpdate(request_id, text))
        await asyncio.sleep(args.hold_ms / 1000)
        sent_eof = time.monotonic()
        await tts.append_text_async(SpeechUpdate(request_id, "", True))

    async def receive():
        nonlocal first_audio, last_audio, total_bytes, max_gap
        while True:
            event = await tts.get_output_async()
            if event.error:
                return {"error": event.error}
            now = time.monotonic()
            if event.output.finish_reason is not None:
                return {"first_audio_ms": ms(first_audio - start) if first_audio else None,
                        "input_eof_ms": ms(sent_eof - start) if sent_eof else None,
                        "audio_before_eof": first_audio is not None and sent_eof is not None and first_audio < sent_eof,
                        "total_ms": ms(now - start), "audio_ms": ms(total_bytes / (2 * RATE)),
                        "max_audio_packet_gap_ms": ms(max_gap), "provider_timings": event.output.timings}
            if last_audio is not None:
                max_gap = max(max_gap, now - last_audio)
            first_audio, last_audio = first_audio or now, now
            total_bytes += len(event.output.pcm)

    await tts.add_request_async(request_id, session, SpeechUpdate(request_id, chunks[0], route=args.route))
    sender = asyncio.create_task(feed())
    try:
        async with asyncio.timeout(args.timeout):
            if args.cancel_ms is not None:
                await asyncio.sleep(args.cancel_ms / 1000)
                before = time.monotonic()
                await tts.abort_requests_async([request_id])
                return {"cancel_cleanup_ms": ms(time.monotonic() - before)}
            return await receive()
    except TimeoutError:
        return {"error": "benchmark timeout"}
    finally:
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)
        await tts.aclose()


async def run(args):
    async def client(index):
        session = uuid4().hex
        return [{"client": index, "round": turn, **await measure(args, session)}
                for turn in range(1, args.rounds + 1)]

    groups = await asyncio.gather(*(client(i) for i in range(1, args.concurrency + 1)))
    rows = [row for group in groups for row in group]
    summary = {"turns": len(rows), "errors": sum("error" in row for row in rows),
               "audio_before_eof": sum(bool(row.get("audio_before_eof")) for row in rows)}
    for key in ("first_audio_ms", "total_ms", "cancel_cleanup_ms"):
        values = sorted(row[key] for row in rows if row.get(key) is not None)
        if values:
            summary[key] = {f"p{percent}": values[math.ceil(len(values) * percent / 100) - 1]
                            for percent in (50, 95)}
    print(json.dumps({"summary": summary, "turns": rows}, ensure_ascii=False, indent=2))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default=SOCKET_PATH)
    parser.add_argument("--route", required=True, type=lambda value: descriptor(json.loads(value)),
                        help="JSON descriptor from the current Console TTS binding")
    parser.add_argument("--text", default="欢迎使用双向流式语音合成我们先听一段没有标点的文字最后把尾部一起读出来")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--chunk-chars", type=int, default=4)
    parser.add_argument("--chunk-ms", type=int, default=80)
    parser.add_argument("--hold-ms", type=int, default=800)
    parser.add_argument("--cancel-ms", type=int)
    parser.add_argument("--timeout", type=int, default=250)
    args = parser.parse_args()
    args.text = args.text.strip()
    if (not args.text.strip() or len(args.text) > MAX_TEXT or not 1 <= args.rounds <= 100
            or not 1 <= args.concurrency <= 128 or args.chunk_chars < 1 or args.timeout < 1
            or min(args.chunk_ms, args.hold_ms, args.cancel_ms or 0) < 0):
        parser.error("Invalid text or benchmark parameters")
    raise SystemExit(asyncio.run(run(args)))
