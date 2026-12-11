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
# Wrap the actual yielded prompts, not the version-specific prompt builder.
# A fresh multimodal identity prevents equal-length chunks sharing a cache key.
import re
pattern = r"(?m)^([ \t]*)yield (get_prompt\((?:segment|remaining)\))[ \t]*$"
def unique_audio(match):
    indent, expression = match.groups()
    return (indent + "prompt = " + expression + "\n"
            + indent + "if isinstance(prompt, dict):\n"
            + indent + '    prompt = {**prompt, "multi_modal_uuids": {"audio": [__import__("uuid").uuid4().hex]}}\n'
            + indent + "yield prompt")
source, count = re.subn(pattern, unique_audio, source)
if count != 2:
    # Cache flags remain disabled by the launch script. Do not prevent startup
    # on a different upstream prompt implementation; report the skipped hook.
    print("Realtime ASR: UUID hook skipped (unsupported yield layout); cache flags remain disabled", flush=True)
    source = path.read_text().replace(old, new, 1)
else:
    print("Realtime ASR: unique audio UUID hook enabled", flush=True)
compile(source, str(path), "exec")
path.write_text(source)
print(f"Qwen3-ASR realtime segment: {ms} ms", flush=True)
os.execvp("vllm", ["vllm", *sys.argv[1:]])
