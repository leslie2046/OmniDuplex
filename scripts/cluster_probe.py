"""Two real local-model turns through the authorized Gateway, including warmup."""
import asyncio
import base64
from fractions import Fraction
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
import time
from uuid import uuid4


async def cascade(ws, samples, timeout):
    async def send(kind, **data):
        await ws.send(json.dumps({"type": kind, "event_id": uuid4().hex, **data}))

    async def receive():
        event = json.loads(await ws.recv())
        if event["type"] in ("error", "response.listen"):
            raise RuntimeError("Gateway or Native rejected the probe")
        return event

    await send("session.update", session={
        "model": "cascade", "type": "realtime", "output_modalities": ["audio"],
        "audio": {"input": {"format": {"type": "audio/pcm", "rate": 16000}},
                  "output": {"format": {"type": "audio/pcm", "rate": 24000}}},
        "turn_detection": None, "extra_body": {"auto_response": False},
    })
    async with asyncio.timeout(timeout):
        while True:
            handshake = await receive()
            if handshake["type"] == "session.updated":
                if handshake["session"].get("model") != "cascade":
                    raise RuntimeError("Unexpected model")
                break
    completed = set()
    for number, pcm in enumerate(samples, 1):
        for offset in range(0, len(pcm), 3200):
            chunk = pcm[offset:offset+3200]
            await send("input_audio_buffer.append", audio=base64.b64encode(chunk).decode("ascii"))
            await asyncio.sleep(len(chunk) / 32000)
        await send("input_audio_buffer.commit")
        start = time.monotonic()
        await send("response.create")
        elapsed, current, audible = Fraction(), None, False
        async with asyncio.timeout(timeout):
            while True:
                message = await receive()
                response = message.get("response") or {}
                rid = message.get("response_id") or response.get("id")
                if message["type"] == "response.output_audio.delta":
                    chunk = base64.b64decode(message["delta"], validate=True)
                    rate = message.get("sample_rate_hz", 24000)
                    if not rid or rid in completed or current not in (None, rid) or not chunk or len(chunk) % 2:
                        raise RuntimeError("Invalid PCM response")
                    if type(rate) is not int or not 8000 <= rate <= 192000:
                        raise RuntimeError("Invalid audio sample rate")
                    if current is None:
                        first = round((time.monotonic() - start) * 1000)
                        current = rid
                    audible = audible or any(chunk)
                    elapsed += Fraction(len(chunk) * 500, rate)
                    await send("playback.ack", response_id=rid, item_id=message["item_id"],
                               played_ms=int(elapsed), committed_ms=int(elapsed))
                elif message["type"] == "response.done":
                    if not audible or rid != current or response.get("status") != "completed":
                        raise RuntimeError("No completed audio response")
                    completed.add(rid)
                    print(f"Round {number} audio={int(elapsed)}ms first_audio={first}ms", flush=True)
                    break
    await send("session.close")


def run(project, slot, files):
    # Reuse endpoint validation, literal protected credential file handling,
    # redirect refusal, PCM constraints and MiniCPM-o continuous voice protocol.
    smoke = runpy.run_path(str(Path(__file__).with_name("e2e-smoke.py")))
    args = SimpleNamespace(wav=files, url=None, gateway=True, timeout=120)
    target, headers = smoke["gateway_target"](args, model=project.mode)
    samples = [smoke["load"](f) for f in files]
    before = project.execute("head", "status", "all")
    token = project.execute("head", "probe", slot)
    proof = token["probe"]

    async def probe():
        if project.mode == "minicpm-o":
            return await smoke["run"](args, probe=proof)
        headers["X-OmniDuplex-Probe"] = proof
        async with smoke["FixedTarget"](target, proxy=None, additional_headers=headers,
                                        max_size=2**22, open_timeout=10, close_timeout=3) as ws:
            await cascade(ws, samples, args.timeout)

    try:
        asyncio.run(probe())
    except Exception as exc:
        raise ValueError("Generation probe failed (" + type(exc).__name__ + ")") from None
    for _ in range(10):
        after = project.execute("head", "status", "all")
        if before["generation"] != after["generation"]:
            raise ValueError("Head generation changed")
        workers = after["workers"]
        if slot == "all":
            ready = {w["unit"] for w in workers.values() if w["state"] == "ready" and w.get("last_probe") == token["ref"]}
            if ready == {w["unit"] for w in workers.values()}:
                break
        elif workers[slot]["state"] == "ready" and workers[slot].get("last_probe") == token["ref"]:
            break
        time.sleep(.5)
    else:
        raise ValueError("Native execution evidence incomplete, inspect status before retrying")
    return {"generation": after["generation"], "pipeline": project.mode,
            "ready": sorted(name for name, w in workers.items() if w["state"] == "ready")}
