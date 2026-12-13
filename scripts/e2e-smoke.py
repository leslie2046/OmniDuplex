#!/usr/bin/env python3
"""Two-turn MiniCPM-o native audio smoke test. Requires websockets.

Continuous PCM16 input, model-native auto response, no cascade-only commands.
Playback ACKs simulate consumption by a test sink, not real speaker playback.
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

MODEL = "openbmb/MiniCPM-o-4_5"
RATE = 16000
CHUNK = 3200  # 100 ms of mono PCM16
SILENCE = bytes(CHUNK)


def load(path):
    with wave.open(path, "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
            raise ValueError("Use mono PCM16 WAV at 16 kHz: " + path)
        pcm = wav.readframes(wav.getnframes())
    if not pcm:
        raise ValueError("Empty WAV: " + path)
    return pcm


async def run(args):
    suffix = urlencode({"duplex": 1, "autostart": 0, "model": MODEL})
    url = args.url + ("&" if "?" in args.url else "?") + suffix
    async with websockets.connect(url, max_size=16 * 1024 * 1024,
                                  open_timeout=args.timeout) as ws:
        async def send(kind, **fields):
            await ws.send(json.dumps({"type": kind, "event_id": uuid.uuid4().hex, **fields}))

        await send("session.update", session={
            "model": MODEL, "modalities": ["audio", "text"],
            "input_audio_format": "pcm16", "output_audio_format": "pcm16",
            "turn_detection": None, "overlap_policy": "listen_only",
            "playback_commit_policy": "ack_only",
            "extra_body": {"auto_response": True, "force_listen_count": 0},
        })
        async def receive():
            event = json.loads(await ws.recv())
            if event.get("type") == "error":
                raise RuntimeError(str(event.get("error", event)))
            return event

        async def handshake():
            while True:
                event = await receive()
                if event.get("type") == "session.created":
                    return event

        session = await asyncio.wait_for(handshake(), args.timeout)
        caps = session.get("session", {}).get("capabilities", {})
        print("Session created; capabilities:", json.dumps(caps, ensure_ascii=False), flush=True)
        if caps.get("requires_video_input") is True:
            raise RuntimeError("This runtime requires video; audio-only smoke cannot proceed")

        seen = set()
        responses = asyncio.Queue()
        async def read_events():
            durations = {}
            while True:
                event = await receive()
                kind = event.get("type")
                rid = event.get("response_id") or (event.get("response") or {}).get("id")
                if kind in {"response.output_audio.delta", "response.audio.delta"} and rid:
                    raw = base64.b64decode(event.get("delta") or event.get("audio") or "", validate=True)
                    if not raw:
                        continue
                    rate = event.get("sample_rate_hz") or 24000
                    durations[rid] = durations.get(rid, 0.0) + len(raw) * 500 / rate
                    cursor = round(durations[rid])
                    await send("playback.ack", response_id=rid, item_id=event.get("item_id"),
                               played_ms=cursor, committed_ms=cursor)
                elif kind == "response.done" and rid and durations.get(rid, 0) > 0:
                    status = (event.get("response") or {}).get("status")
                    if status != "completed":
                        raise RuntimeError("Audio response did not complete: " + str(status))
                    await responses.put((rid, round(durations.pop(rid))))

        reader = asyncio.create_task(read_events())
        samples = 0
        async def append(pcm):
            nonlocal samples
            if reader.done():
                reader.result()
            samples += len(pcm) // 2
            await send("input_audio_buffer.append",
                       audio=base64.b64encode(pcm).decode("ascii"),
                       format="pcm16", sample_rate_hz=RATE,
                       duration_ms=len(pcm) / 32, audio_end_ms=samples / 16)
            await asyncio.sleep(len(pcm) / (RATE * 2))

        try:
            for index, path in enumerate(args.wav, 1):
                pcm = load(path)
                # A different prompt in each WAV is recommended. Keep the same session.
                while not responses.empty():
                    responses.get_nowait()
                started = time.monotonic()
                for offset in range(0, len(pcm), CHUNK):
                    await append(pcm[offset:offset + CHUNK].ljust(CHUNK, b"\0"))
                deadline = time.monotonic() + args.timeout
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Round {index}: no completed audio response")
                    if not responses.empty():
                        rid, duration = responses.get_nowait()
                        if rid not in seen:
                            seen.add(rid)
                            print(f"Round {index}: {rid}, audio={duration}ms, elapsed={time.monotonic()-started:.2f}s", flush=True)
                            break
                    await append(SILENCE)
            print("PASS: two native audio responses in one session (synthetic playback ACK).")
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:8090/v1/realtime")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("wav", nargs=2, metavar="WAV")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
