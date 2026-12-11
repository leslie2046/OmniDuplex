"""Configure the upstream Qwen3-ASR realtime chunk duration before starting vLLM."""
import importlib.util
import os
from pathlib import Path
import sys

ms = int(os.environ.get("OMNI_STREAMING_ASR_SEGMENT_MS", "1000"))
if not 100 <= ms <= 5000:
    raise SystemExit("OMNI_STREAMING_ASR_SEGMENT_MS must be between 100 and 5000")
spec = importlib.util.find_spec("vllm.model_executor.models.qwen3_asr_realtime")
if spec is None or not spec.origin:
    raise SystemExit("Cannot find upstream Qwen3-ASR realtime model")
path = Path(spec.origin)
source = path.read_text()
old = "        segment_duration_s = 5.0\n"
new = "        segment_duration_s = " + repr(ms / 1000.0) + "\n"
if source.count(old) != 1:
    raise SystemExit("Unexpected upstream Qwen3-ASR segment code; refusing to start")
source = source.replace(old, new, 1)
# Distinct audio identity for every streaming segment, including equal lengths.
anchor = "            return cls.get_generation_prompt(\n"
if source.count(anchor) != 1:
    raise SystemExit("Unexpected upstream realtime prompt builder")
source = source.replace(anchor, "            prompt = cls.get_generation_prompt(\n", 1)
anchor = "        async for audio_chunk in audio_stream:\n"
if source.count(anchor) != 1:
    raise SystemExit("Unexpected upstream realtime audio loop")
source = source.replace(anchor,
    '            import uuid\n'
    '            prompt["multi_modal_uuids"] = {"audio": [uuid.uuid4().hex]}\n'
    '            return prompt\n\n' + anchor, 1)
compile(source, str(path), "exec")
path.write_text(source)
print(f"Qwen3-ASR realtime segment: {ms} ms", flush=True)
os.execvp("vllm", ["vllm", *sys.argv[1:]])
