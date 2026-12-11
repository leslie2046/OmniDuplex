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
# vLLM 0.34.0 yields TokensPrompt directly; newer versions use get_prompt.
# Assign distinct encoder identities and copy the shared token list.
import re
pattern = r'(?m)^([ \t]*)multi_modal_data=\{"audio": (segment|remaining)\},[ \t]*$'
def unique_tokens(match):
    indent, audio = match.groups()
    return (match.group(0) + "\n" + indent
            + 'multi_modal_uuids={"audio": [__import__("uuid").uuid4().hex]},')
source, count = re.subn(pattern, unique_tokens, source)
if count == 2:
    source = source.replace("prompt_token_ids=prompt_token_ids,",
                            "prompt_token_ids=list(prompt_token_ids),")
else:
    source = path.read_text().replace(old, new, 1)
    pattern = r"(?m)^([ \t]*)yield (get_prompt\((?:segment|remaining)\))[ \t]*$"
    def unique_audio(match):
        indent, expression = match.groups()
        return (indent + "prompt = " + expression + "\n"
                + indent + 'prompt = {**prompt, "multi_modal_uuids": {"audio": [__import__("uuid").uuid4().hex]}}\n'
                + indent + "yield prompt")
    source, count = re.subn(pattern, unique_audio, source)
if count != 2:
    raise SystemExit("Unsupported realtime audio yield layout; UUID hook not installed")
print("Realtime ASR: unique audio UUID hook enabled (2 yield sites)", flush=True)
compile(source, str(path), "exec")
path.write_text(source)
print(f"Qwen3-ASR realtime segment: {ms} ms", flush=True)
# Load the sibling mounted helper without importing the scheduler itself.
import runpy
runpy.run_path("/tmp/realtime-asr-scheduler.py")["install"]()
os.execvp("vllm", ["vllm", *sys.argv[1:]])
