#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
docker compose --env-file .env.pipeline -p omniduplex-pipecat -f docker-compose.pipecat.yml exec -T gateway python - <<'PY'
import asyncio
import json
import os
from websockets.asyncio.client import connect

async def main():
    url = os.getenv("PIPECAT_TTS_URL", "http://tts:8096/v1").rstrip("/")
    url = url.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/audio/speech/stream"
    async with connect(url, open_timeout=10, close_timeout=3, max_size=8*1024*1024) as ws:
        await ws.send(json.dumps({
            "type":"session.config", "model":"Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
            "voice":"vivian", "language":"Chinese", "task_type":"CustomVoice",
            "model_input_mode":"incremental", "text_input_mode":"commitment",
            "split_granularity":"none", "response_format":"pcm", "stream_audio":True,
        }))
        starts = 0
        total = 0
        done = False
        async def read():
            nonlocal starts, total, done
            message = await ws.recv()
            if isinstance(message, bytes):
                assert starts == 1, "PCM before audio.start or multiple model requests"
                total += len(message)
                return bool(message)
            event = json.loads(message)
            kind = event.get("type")
            if kind == "error" or (kind == "audio.done" and event.get("error")):
                raise RuntimeError(str(event))
            if kind == "audio.start":
                starts += 1
                assert starts == 1, "Independent sentence requests detected"
                assert event.get("format") == "pcm"
                assert event.get("sample_rate",24000) == 24000
                assert event.get("channels",1) == 1
            if kind == "session.done":
                assert event.get("total_sentences") == 1, event
                done = True
            return False
        await ws.send(json.dumps({"type":"input.text","text":"你好，今天很高兴认识你。我们可以一起聊聊有趣的事情。接下来"},ensure_ascii=False))
        async with asyncio.timeout(8):
            while not await read():
                assert not done, "Session ended before input.done"
        print("Received first PCM before input.done")
        await ws.send(json.dumps({"type":"input.text","text":"我想给你介绍一个有趣的故事。"},ensure_ascii=False))
        await ws.send(json.dumps({"type":"input.done"}))
        async with asyncio.timeout(120):
            while not done:
                await read()
        assert starts == 1 and total > 0 and total % 2 == 0
        print(f"PASS: one model request, {total} PCM bytes, {(total/48000):.2f}s")

asyncio.run(main())
PY
