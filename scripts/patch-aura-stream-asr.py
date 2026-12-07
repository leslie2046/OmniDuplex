#!/usr/bin/env python3
"""Install optional server-side realtime ASR bridge, pinned AURA v2."""
import importlib.util
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

root = Path(importlib.util.find_spec("vllm_omni").origin).parent
helper = root / "model_executor/models/aura_omni/duplex/omniduplex_stream_asr.py"
config = helper.with_name(".omniduplex-stream-asr.json")
if len(sys.argv) == 2 and sys.argv[1] == "disable":
    config.unlink(missing_ok=True)
    print("Streaming ASR disabled; original ASR restored")
    raise SystemExit(0)
if len(sys.argv) not in (4, 5) or sys.argv[1] != "enable":
    raise SystemExit("Usage: enable ws://host:port/v1/realtime model [timeout_ms] | disable")
url, model = sys.argv[2:4]
parsed = urlsplit(url)
if parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment or parsed.query:
    raise SystemExit("Use a private ws:// or wss:// endpoint without credentials, query or fragment")
if not model.strip():
    raise SystemExit("ASR model name is required")
timeout = int(sys.argv[4]) if len(sys.argv) == 5 else 500
if not 100 <= timeout <= 5000:
    raise SystemExit("Finalize timeout must be 100..5000 ms")
import aiohttp
HELPER = "\"\"\"Server-owned realtime ASR bridge for AURA turn-commit sessions.\"\"\"\nfrom __future__ import annotations\nimport asyncio\nimport base64\nimport json\nimport re\nfrom pathlib import Path\nimport numpy as np\nfrom vllm.logger import init_logger\n\nlogger = init_logger(__name__)\nCONFIG = Path(__file__).with_name(\".omniduplex-stream-asr.json\")\nMAX_BYTES = 60 * 16000 * 2\n\ndef pcm16(payload):\n    if payload.get(\"sample_rate_hz\") != 16000:\n        return None\n    audio = payload.get(\"audio\")\n    if not isinstance(audio, str) or not audio:\n        return None\n    try:\n        raw = base64.b64decode(audio, validate=True)\n        fmt = payload.get(\"format\")\n        if fmt in (\"pcm16\", \"pcm_s16le\", \"s16le\"):\n            return raw if len(raw) % 2 == 0 else None\n        if fmt != \"pcm_f32le\" or len(raw) % 4:\n            return None\n        x = np.frombuffer(raw, dtype=\"<f4\")\n        if not np.isfinite(x).all():\n            return None\n        return np.clip(np.rint(x.astype(np.float64) * 32768), -32768, 32767).astype(\"<i2\").tobytes()\n    except (ValueError, TypeError):\n        return None\n\ndef clean_transcript(text):\n    text = re.sub(r\"(?:language\\s+[\\w -]{1,40})?<asr_text>\", \"\", text, flags=re.I)\n    text = text.replace(\"</asr_text>\", \"\").strip()\n    if not text or \"<|\" in text or len(text) > 8192:\n        return None\n    return text\n\nclass Stream:\n    def __init__(self, config, session_id):\n        self.config = config\n        self.session_id = session_id\n        self.queue = asyncio.Queue()\n        self.audio = bytearray()\n        self.task = None\n        self.invalid = False\n        self.final_sent = False\n        self.partials = 0\n        self.chars = 0\n\n    def feed(self, chunk, speech):\n        if self.invalid:\n            return\n        if not chunk or len(self.audio) + len(chunk) > MAX_BYTES:\n            self.invalid = True\n            self.cancel()\n            return\n        self.audio.extend(chunk)\n        if self.task is None:\n            if not speech:\n                return\n            self.queue.put_nowait(bytes(self.audio))\n            self.task = asyncio.create_task(self.run())\n            self.task.add_done_callback(self.report_failure)\n        elif not self.task.done():\n            self.queue.put_nowait(chunk)\n\n    def report_failure(self, task):\n        if not task.cancelled() and task.exception() is not None:\n            logger.warning(\"AURA_STREAM_ASR backend failure session=%s error_type=%s\",\n                           self.session_id, type(task.exception()).__name__)\n\n    def cancel(self):\n        if self.task is not None and not self.task.done():\n            self.task.cancel()\n\n    async def send(self, ws):\n        while True:\n            chunk = await self.queue.get()\n            if chunk is None:\n                self.final_sent = True\n                await ws.send_json({\"type\": \"input_audio_buffer.commit\", \"final\": True})\n                return\n            for i in range(0, len(chunk), 6400):\n                await ws.send_json({\"type\": \"input_audio_buffer.append\",\n                                    \"audio\": base64.b64encode(chunk[i:i+6400]).decode(\"ascii\")})\n\n    async def receive(self, ws):\n        import aiohttp\n        async for msg in ws:\n            if msg.type != aiohttp.WSMsgType.TEXT:\n                if msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):\n                    break\n                continue\n            event = json.loads(msg.data)\n            kind = event.get(\"type\")\n            if kind == \"error\":\n                raise RuntimeError(\"ASR backend reported error\")\n            if kind == \"transcription.delta\" and isinstance(event.get(\"delta\"), str):\n                self.partials += 1\n                self.chars += len(event[\"delta\"])\n                logger.info(\"AURA_STREAM_ASR partial session=%s chars=%d before_commit=%s\",\n                            self.session_id, self.chars, not self.final_sent)\n            if kind == \"transcription.done\":\n                if not self.final_sent:\n                    raise RuntimeError(\"ASR backend ended before final commit\")\n                text = event.get(\"text\")\n                return clean_transcript(text) if isinstance(text, str) else None\n        raise RuntimeError(\"ASR websocket closed without final transcript\")\n\n    async def run(self):\n        import aiohttp\n        timeout = aiohttp.ClientTimeout(total=None, sock_connect=3)\n        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as http:\n            ws = await asyncio.wait_for(http.ws_connect(self.config[\"url\"], max_msg_size=1024*1024), timeout=4)\n            try:\n                await ws.send_json({\"type\": \"session.update\", \"model\": self.config[\"model\"]})\n                await ws.send_json({\"type\": \"input_audio_buffer.commit\", \"final\": False})\n                logger.info(\"AURA_STREAM_ASR started session=%s\", self.session_id)\n                sender = asyncio.create_task(self.send(ws))\n                receiver = asyncio.create_task(self.receive(ws))\n                try:\n                    _, text = await asyncio.gather(sender, receiver)\n                    return text\n                finally:\n                    for task in (sender, receiver):\n                        if not task.done():\n                            task.cancel()\n                    await asyncio.gather(sender, receiver, return_exceptions=True)\n            finally:\n                await ws.close()\n\n    async def finish(self, final_audio):\n        if self.invalid or self.task is None or not final_audio or len(final_audio) > MAX_BYTES:\n            return None\n        if not final_audio.startswith(self.audio):\n            logger.info(\"AURA_STREAM_ASR fallback session=%s reason=audio_mismatch\", self.session_id)\n            return None\n        suffix = final_audio[len(self.audio):]\n        if suffix:\n            self.feed(suffix, True)\n        self.queue.put_nowait(None)\n        try:\n            text = await asyncio.wait_for(asyncio.shield(self.task), self.config[\"timeout_ms\"] / 1000)\n        except Exception as exc:\n            logger.info(\"AURA_STREAM_ASR fallback session=%s reason=%s\", self.session_id, type(exc).__name__)\n            return None\n        if text:\n            logger.info(\"AURA_STREAM_ASR final session=%s chars=%d partials=%d\",\n                        self.session_id, len(text), self.partials)\n        return text\n\ndef reset(runner):\n    stream = getattr(runner, \"_omniduplex_stream_asr\", None)\n    if stream is not None:\n        runner._omniduplex_stream_asr = None\n        stream.cancel()\n\ndef mirror(runner, payload):\n    if type(runner.plugin).__name__ != \"AuraDuplexPlugin\" or not CONFIG.exists():\n        return\n    if not payload.get(\"audio\"):\n        return\n    stream = getattr(runner, \"_omniduplex_stream_asr\", None)\n    if stream is None:\n        try:\n            stream = Stream(json.loads(CONFIG.read_text()), runner.session.session_id)\n            runner._omniduplex_stream_asr = stream\n        except (OSError, ValueError, KeyError):\n            return\n    chunk = pcm16(payload)\n    if chunk is None:\n        stream.invalid = True\n        stream.cancel()\n        return\n    stream.feed(chunk, bool(payload.get(\"is_speech\")))\n\nasync def finalize(runner, payload):\n    stream = getattr(runner, \"_omniduplex_stream_asr\", None)\n    if stream is None or payload.get(\"type\") != \"audio\":\n        return payload\n    runner._omniduplex_stream_asr = None\n    try:\n        if payload.get(\"is_speech\") is False or not CONFIG.exists():\n            return payload\n        epoch = runner.session.epoch\n        text = await stream.finish(pcm16(payload))\n        if text and runner.session.epoch == epoch and not runner.run.closing:\n            return {**payload, \"_omniduplex_stream_asr_text\": text}\n        return payload\n    except Exception as exc:\n        logger.warning(\"AURA_STREAM_ASR fallback session=%s reason=%s\",\n                       runner.session.session_id, type(exc).__name__)\n        return payload\n    finally:\n        stream.cancel()\n"
edits = {
    "engine/duplex/session/runner.py": [
        [
            "            await self._maybe_commit_vad_turn(vad_result)\n            return\n        if pcm_reservation.byte_count == 0:",
            "            # OMNIDUPLEX_STREAM_ASR_V1\n            from vllm_omni.model_executor.models.aura_omni.duplex.omniduplex_stream_asr import mirror\n            mirror(self, payload)\n            await self._maybe_commit_vad_turn(vad_result)\n            return\n        if pcm_reservation.byte_count == 0:"
        ],
        [
            "        interactive = self.memory.begin_append(payload, silence_continuation=silence_continuation)",
            "        if final and not silence_continuation:\n            from vllm_omni.model_executor.models.aura_omni.duplex.omniduplex_stream_asr import finalize\n            payload = await finalize(self, payload)\n        interactive = self.memory.begin_append(payload, silence_continuation=silence_continuation)"
        ]
    ],
    "model_executor/models/aura_omni/duplex/plugin.py": [
        [
            "        # Vision-follow commits often carry empty or near-silent PCM with",
            "        # OMNIDUPLEX_STREAM_ASR_V1\n        stream_asr_text = payload.get(\"_omniduplex_stream_asr_text\")\n        if is_speech and isinstance(stream_asr_text, str) and stream_asr_text.strip():\n            wav = np.linspace(1e-4, -1e-4, max(1600, int(sample_rate_hz) // 10), dtype=np.float32)\n            has_audio = True\n        else:\n            stream_asr_text = None\n        # Vision-follow commits often carry empty or near-silent PCM with"
        ],
        [
            "        if mm:\n            additional_information[\"deferred_multi_modal_data\"] = mm",
            "        if stream_asr_text:\n            additional_information[\"omniduplex_stream_asr_text\"] = stream_asr_text\n        if mm:\n            additional_information[\"deferred_multi_modal_data\"] = mm"
        ],
        [
            "        text = _normalize_asr_transcript(_extract_text(output))",
            "        stream_text = info.get(\"omniduplex_stream_asr_text\") if isinstance(info, dict) else None\n        text = stream_text if isinstance(stream_text, str) and stream_text else _normalize_asr_transcript(_extract_text(output))"
        ]
    ],
    "model_executor/stage_input_processors/aura_omni.py": [
        [
            "        # Vision-follow: placeholder zeros may ASR into noise; trust client is_speech.",
            "        # OMNIDUPLEX_STREAM_ASR_V1\n        stream_text = additional_info.get(\"omniduplex_stream_asr_text\")\n        if isinstance(stream_text, str) and stream_text:\n            transcript = stream_text\n        # Vision-follow: placeholder zeros may ASR into noise; trust client is_speech."
        ],
        [
            "    return _normalize_asr_transcript(_extract_text(source_output))\n\n\n# Opt-in",
            "    stream_text = additional_info.get(\"omniduplex_stream_asr_text\")\n    if isinstance(stream_text, str) and stream_text:\n        return stream_text\n    return _normalize_asr_transcript(_extract_text(source_output))\n\n\n# Opt-in"
        ]
    ]
}
compile(HELPER, str(helper), "exec")
pending = []
for relative, pairs in edits.items():
    path = root / relative
    old = path.read_text()
    if "OMNIDUPLEX_STREAM_ASR_V1" in old:
        print("Already patched:", relative)
        continue
    updated = old
    for before, after in pairs:
        if updated.count(before) != 1:
            raise SystemExit("Unexpected installed source: " + relative + " / " + before[:100])
        updated = updated.replace(before, after, 1)
    if relative == "engine/duplex/session/runner.py":
        pattern = r"^([ ]+)((?:self\.model_state|model_state)\.audio_buffer\.clear\(\))$"
        updated, count = re.subn(pattern, lambda m: m[1] + "from vllm_omni.model_executor.models.aura_omni.duplex.omniduplex_stream_asr import reset as reset_stream_asr\n" + m[1] + "reset_stream_asr(self)\n" + m[0], updated, flags=re.M)
        if count != 6:
            raise SystemExit("Unexpected number of buffer clear sites: " + str(count))
    compile(updated, str(path), "exec")
    pending.append((path, old, updated))
helper.write_text(HELPER)
for path, old, updated in pending:
    backup = path.with_name(path.name + ".omniduplex-stream-asr.bak")
    if not backup.exists():
        backup.write_text(old)
    path.write_text(updated)
from vllm_omni.model_executor.models.aura_omni.duplex.omniduplex_stream_asr import pcm16, clean_transcript
import base64
import numpy as np
x = np.array([-1, -0.5, 0, 0.5, 32767/32768], dtype="<f4")
expected = np.array([-32768, -16384, 0, 16384, 32767], dtype="<i2").tobytes()
assert pcm16({"sample_rate_hz":16000,"format":"pcm_f32le","audio":base64.b64encode(x.tobytes()).decode()}) == expected
assert clean_transcript("language Chinese<asr_text>你好</asr_text>") == "你好"
assert clean_transcript("<|silent|>") is None
config.write_text(json.dumps({"url":url,"model":model,"timeout_ms":timeout}))
config.chmod(0o600)
print("Streaming ASR bridge enabled; restart AURA. External backend must be reachable.")
