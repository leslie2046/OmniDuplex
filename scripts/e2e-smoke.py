#!/usr/bin/env python3
"""Two-turn MiniCPM-o native audio smoke test. Requires websockets.

Continuous PCM16 input, model-native auto response, no cascade-only commands.
Playback ACKs simulate consumption by a test sink, not real speaker playback.
"""
import argparse
import asyncio
import base64
import json
import os
import re
import math
from fractions import Fraction
import time
import uuid
import wave
from urllib.parse import urlencode, urlsplit, urlunsplit

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from realtime_test_config import ROOT, read_literal_file, E2E_KEY, TestConfigError

MODEL = "openbmb/MiniCPM-o-4_5"
RATE = 16000
CHUNK = 3200  # 100 ms of mono PCM16
SILENCE = bytes(CHUNK)


def load(path):
    with wave.open(path, "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
            raise ValueError("Use mono PCM16 WAV at 16 kHz: " + path)
        if not 0 < wav.getnframes() <= RATE*60:
            raise ValueError("WAV must contain up to 60 seconds")
        pcm = wav.readframes(wav.getnframes())
    if not pcm:
        raise ValueError("Empty WAV: " + path)
    return pcm


class FixedTarget(connect):
    def process_redirect(self, exc):
        return exc


def gateway_target(args, environ=None, *, model="minicpm-o"):
    source = os.environ if environ is None else environ
    file_values = read_literal_file(ROOT / ".env.test")
    values = {**file_values, **source}
    url = args.url or values.get("OD_TEST_ENDPOINT","")
    # Explicit runtime consent for every authenticated smoke; do not inherit
    # old confirmation if a process points a stored Key at a different target.
    if source.get("OD_TEST_RUN") != "1" or source.get("OD_TEST_CONFIRM_TARGET") != "1":
        raise ValueError("Set OD_TEST_RUN=1 and OD_TEST_CONFIRM_TARGET=1")
    p = urlsplit(url)
    if (not p.hostname or p.username is not None or p.password is not None or p.fragment
            or p.query or p.path != "/v1/realtime" or p.port == 0
            or p.scheme not in ("ws","wss") or p.scheme=="ws" and p.hostname not in ("127.0.0.1","::1")
            or any(c.isspace() or ord(c)<32 for c in url)):
        raise ValueError("Invalid or insecure Gateway endpoint")
    field = {"minicpm-o": E2E_KEY, "cascade": "OD_PERF_LOCAL_KEY"}[model]
    key = values.get(field, "")
    if not re.fullmatch(r"od_sk_[A-Za-z0-9_-]{4,512}",key):
        raise ValueError("Missing dedicated App API Key")
    return urlunsplit((p.scheme,p.netloc,p.path,urlencode({"model":model,"protocol":"od-v2"}),"")), {"Authorization":"Bearer "+key}


async def run(args, *, probe=None):
    if args.gateway:
        url, headers = gateway_target(args)
        if probe:
            headers["X-OmniDuplex-Probe"] = probe
        model = "minicpm-o"
    else:
        url = (args.url or "ws://127.0.0.1:8090/v1/realtime") + "?" + urlencode({"duplex":1,"autostart":0,"model":MODEL})
        headers, model = {}, MODEL
    async with FixedTarget(url, max_size=2**22, proxy=None, additional_headers=headers,
                           open_timeout=args.timeout, close_timeout=2) as ws:
        async def send(kind, **fields):
            await ws.send(json.dumps({"type": kind, "event_id": uuid.uuid4().hex, **fields}))

        await send("session.update", session={
            "model": model, "modalities": ["audio", "text"],
            "input_audio_format": "pcm16", "output_audio_format": "pcm16",
            "turn_detection": None, "overlap_policy": "listen_only",
            "playback_commit_policy": "ack_only",
            "extra_body": {"auto_response": True, "force_listen_count": 0},
        })
        async def receive():
            event = json.loads(await ws.recv())
            if event.get("type") == "error":
                raise RuntimeError("Native or Gateway rejected the session/response")
            return event

        async def handshake():
            while True:
                event = await receive()
                if event.get("type") == "session.updated":
                    if event.get("session",{}).get("model") != model:
                        raise RuntimeError("Model route not confirmed")
                    return event

        session = await asyncio.wait_for(handshake(), args.timeout)
        caps = session.get("session", {}).get("capabilities", {})
        print("Session updated; model route confirmed.", flush=True)
        if caps.get("requires_video_input") is True:
            raise RuntimeError("This runtime requires video; audio-only smoke cannot proceed")

        seen = set()
        responses = asyncio.Queue(maxsize=32)
        closed = asyncio.Event()
        async def read_events():
            durations = {}
            audible = set()
            while True:
                event = await receive()
                kind = event.get("type")
                if kind == "session.closed":
                    closed.set()
                    return
                rid = event.get("response_id") or (event.get("response") or {}).get("id")
                if kind in {"response.output_audio.delta"} and rid:
                    raw = base64.b64decode(event["delta"], validate=True)
                    if not raw:
                        continue
                    rate = event.get("sample_rate_hz")
                    if type(rate) is not int or rate<=0 or len(raw)%2:
                        raise RuntimeError("Invalid PCM delta")
                    if rid not in durations and len(durations)>=32:
                        raise RuntimeError("Too many active responses")
                    if probe and any(raw):
                        audible.add(rid)
                    durations[rid] = durations.get(rid, Fraction(0)) + Fraction(len(raw)*500,rate)
                    cursor = int(durations[rid])
                    await send("playback.ack", response_id=rid, item_id=event.get("item_id"),
                               played_ms=cursor, committed_ms=cursor)
                elif kind == "response.done" and rid and durations.get(rid, 0) > 0:
                    if probe and rid not in audible:
                        raise RuntimeError("Silent generation probe")
                    audible.discard(rid)
                    status = (event.get("response") or {}).get("status")
                    if status != "completed":
                        raise RuntimeError("Audio response did not complete: " + str(status))
                    await responses.put((rid, int(durations.pop(rid))))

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
                            print(f"Round {index} audio={duration}ms elapsed={time.monotonic()-started:.2f}s", flush=True)
                            break
                    await append(SILENCE)
            await send("session.close")
            await asyncio.wait_for(closed.wait(), min(args.timeout,10))
            print("PASS: two native audio responses in one session (synthetic playback ACK).")
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url")
    parser.add_argument("--gateway", action="store_true", help="Use authorized public OD-v2 Gateway and dedicated .env.test App key")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("wav", nargs=2, metavar="WAV")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or not 0<args.timeout<=120:
        parser.error("--timeout must be in (0,120] seconds")
    try:
        asyncio.run(run(args))
    except (TestConfigError, ValueError, RuntimeError, TimeoutError, OSError, WebSocketException) as exc:
        parser.exit(1, "E2E smoke failed: " + type(exc).__name__ + "\n")


if __name__ == "__main__":
    main()
