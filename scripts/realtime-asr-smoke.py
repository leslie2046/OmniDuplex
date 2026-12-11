"""Validate upstream Realtime ASR with paced PCM16 and a strict pre-final delta check."""
import argparse
import asyncio
import base64
import json
import time
import wave

async def run(args):
    import websockets
    with wave.open(args.wav, "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected mono PCM16 16 kHz WAV")
        data = wav.readframes(wav.getnframes())
    if not data:
        raise ValueError("Empty WAV")
    async with websockets.connect(args.url) as ws:
        async def send(**event):
            await ws.send(json.dumps(event))
        hello = json.loads(await asyncio.wait_for(ws.recv(), 15))
        if hello.get("type") != "session.created":
            raise RuntimeError(hello)
        await send(type="session.update", model=args.model)
        await send(type="input_audio_buffer.commit", final=False)
        started = time.monotonic()
        final_sent = False
        partial_before_final = False
        async def feed():
            nonlocal final_sent
            for offset in range(0, len(data), 3200):
                chunk = data[offset:offset+3200]
                await send(type="input_audio_buffer.append", audio=base64.b64encode(chunk).decode("ascii"))
                await asyncio.sleep(len(chunk)/32000)
            final_sent = True
            await send(type="input_audio_buffer.commit", final=True)
        async def receive():
            nonlocal partial_before_final
            while True:
                event = json.loads(await ws.recv())
                kind = event.get("type")
                if kind == "error":
                    raise RuntimeError(event)
                if kind == "transcription.delta" and event.get("delta", "").strip():
                    partial_before_final |= not final_sent
                    print(json.dumps({"elapsed_ms":round((time.monotonic()-started)*1000),
                                      "before_final":not final_sent, **event}, ensure_ascii=False), flush=True)
                if kind == "transcription.done":
                    if not final_sent:
                        raise RuntimeError("Unexpected transcription.done before final input")
                    print(json.dumps(event, ensure_ascii=False), flush=True)
                    if not event.get("text", "").strip():
                        raise RuntimeError("Empty final transcript")
                    if not partial_before_final:
                        raise RuntimeError("No nonempty transcription.delta before final commit; use a long speech sample")
                    return
        tasks = [asyncio.create_task(feed()), asyncio.create_task(receive())]
        try:
            await asyncio.wait_for(asyncio.gather(*tasks), len(data)/32000+args.timeout)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("wav")
    p.add_argument("--url", default="ws://127.0.0.1:8093/v1/realtime")
    p.add_argument("--model", default="Qwen/Qwen3-ASR-0.6B")
    p.add_argument("--timeout", type=float, default=60)
    asyncio.run(run(p.parse_args()))
