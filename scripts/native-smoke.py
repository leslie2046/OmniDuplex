#!/usr/bin/env python3
"""Independent native Realtime integration check. Requires websockets.

Default checks a text-only turn, then a hot update and a second text turn.
With --wav, send 16 kHz mono PCM16 audio at real-time pace and measure
transcripts before explicit commit. --require-streaming-asr fails if none
arrive: post-commit decoding alone is not live streaming ASR.
"""
import argparse
import asyncio
import base64
import json
import time
import uuid
import wave
from urllib.parse import urlencode

import websockets


def event(kind, **fields):
    return {"type": kind, "event_id": uuid.uuid4().hex, **fields}


async def run(args):
    suffix = urlencode({"duplex": 1, "autostart": 0, "model": args.model})
    url = args.url + ("&" if "?" in args.url else "?") + suffix
    async with websockets.connect(url, max_size=16 * 1024 * 1024) as ws:
        queue = asyncio.Queue()
        trace = []

        async def receive():
            async for raw in ws:
                msg = json.loads(raw)
                now = time.monotonic()
                trace.append((now, msg))
                await queue.put((now, msg))

        async def send(kind, **fields):
            await ws.send(json.dumps(event(kind, **fields)))

        async def until(types, timeout=None):
            deadline = time.monotonic() + (args.timeout if timeout is None else timeout)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Waiting for " + str(types))
                now, msg = await asyncio.wait_for(queue.get(), remaining)
                if msg.get("type") == "error":
                    raise RuntimeError(json.dumps(msg.get("error", msg), ensure_ascii=False))
                if msg.get("type") in types:
                    return now, msg

        async def response(start, *, audio=False):
            first_text = first_audio = None
            while True:
                at, msg = await until({"response.output_text.delta", "response.text.delta",
                    "response.output_audio_transcript.delta", "response.audio_transcript.delta",
                    "response.output_audio.delta", "response.audio.delta", "response.done",
                    "response.listen"})
                kind = msg["type"]
                if kind.endswith("transcript.delta") or kind in {"response.text.delta", "response.output_text.delta"}:
                    if msg.get("delta") and first_text is None:
                        first_text = at
                elif kind in {"response.output_audio.delta", "response.audio.delta"}:
                    if msg.get("delta") or msg.get("audio"):
                        first_audio = first_audio or at
                elif kind == "response.listen":
                    raise AssertionError("Expected answer, got listen: " + str(msg))
                elif kind == "response.done":
                    status = msg.get("response", {}).get("status")
                    if status != "completed":
                        raise AssertionError("Unexpected response status: " + str(status))
                    if audio and first_audio is None:
                        raise AssertionError("Missing audio output")
                    if not audio and first_text is None:
                        raise AssertionError("Missing text output")
                    print(json.dumps({"ttft_ms": None if first_text is None else round((first_text-start)*1000),
                                      "ttfa_ms": None if first_audio is None else round((first_audio-start)*1000),
                                      "total_ms": round((at-start)*1000)}))
                    return

        async def text_turn(text):
            start = time.monotonic()
            await send("conversation.item.create", item={"id": "item_"+uuid.uuid4().hex,
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]})
            await send("response.create")
            await response(start)

        reader = asyncio.create_task(receive())
        try:
            await send("session.update", session={"model": args.model, "modalities": ["text"],
                "instructions": "Answer in a short sentence.", "input_audio_format":"pcm16",
                "output_audio_format":"pcm16", "sample_rate_hz":16000, "turn_detection":None,
                "extra_body":{"auto_response":False}})
            await until({"session.created"})
            await text_turn(args.text)
            await send("session.update", session={"instructions":"Respond briefly in Chinese.",
                "modalities":["text"], "extra_body":{"tts_speaker":"Vivian"}})
            await until({"session.updated"})
            await text_turn(args.text)
            if args.wav:
                await send("session.update", session={"modalities":["audio","text"]})
                await until({"session.updated"})
                with wave.open(args.wav, "rb") as wav:
                    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1,2,16000):
                        raise ValueError("WAV must be mono PCM16 at 16 kHz")
                    begin = time.monotonic()
                    while True:
                        frame = wav.readframes(1600)
                        if not frame:
                            break
                        await send("input_audio_buffer.append", audio=base64.b64encode(frame).decode("ascii"))
                        await asyncio.sleep(len(frame)/32000)
                commit = time.monotonic()
                before = [m for ts,m in trace if begin <= ts < commit and
                          "input_audio_transcription" in m.get("type","") and m["type"].endswith(".delta")]
                await send("input_audio_buffer.commit")
                await send("response.create")
                await response(commit, audio=True)
                print(json.dumps({"precommit_transcript_deltas": len(before)}))
                if args.require_streaming_asr and not before:
                    raise AssertionError("No native transcript delta before audio commit")
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:8090/v1/realtime")
    parser.add_argument("--model", default="Qwen/Qwen3-ASR-1.7B")
    parser.add_argument("--text", default="你好，请简短介绍自己。")
    parser.add_argument("--wav")
    parser.add_argument("--require-streaming-asr", action="store_true")
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()
    if args.require_streaming_asr and not args.wav:
        parser.error("--require-streaming-asr requires --wav")
    asyncio.run(run(args))
