#!/usr/bin/env python3
"""Wire standard Realtime session generation parameters to AURA v2, pinned ec4b3cb."""
import importlib.util
from pathlib import Path
root = Path(importlib.util.find_spec("vllm_omni").origin).parent
changes = {
    "model_executor/models/aura_omni/duplex/plugin.py": [
        [
            "        del runtime_config\n        configured = list(defaults)",
            "        # OMNIDUPLEX_GENERATION_V1\n        configured = list(defaults)"
        ],
        [
            "                stage1.extra_args = extra\n            configured[aura] = stage1",
            "                stage1.extra_args = extra\n                limit = runtime_config.get(\"omniduplex_max_tokens\")\n                temp = runtime_config.get(\"omniduplex_temperature\")\n                if limit is not None:\n                    if type(limit) is not int or not 2 <= limit <= 4097:\n                        raise ValueError(\"AURA max_response_output_tokens must be an integer in [2, 4097]\")\n                    stage1.max_tokens = limit\n                if temp is not None:\n                    if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not 0 <= temp <= 1:\n                        raise ValueError(\"AURA temperature must be in [0, 1]\")\n                    stage1.temperature = float(temp)\n                    # SamplingParams caches sampling_type; clone may carry the old value.\n                    getattr(stage1, \"__dict__\", {}).pop(\"sampling_type\", None)\n            configured[aura] = stage1"
        ],
        [
            "        runtime: dict[str, object] = {\n            \"aura_system_prompt\": str(system_prompt),",
            "        runtime: dict[str, object] = {\n            \"omniduplex_max_tokens\": config.max_tokens,\n            \"omniduplex_temperature\": config.temperature,\n            \"aura_system_prompt\": str(system_prompt),"
        ],
        [
            "        updated[\"aura_two_token\"] = self._profile is AURA_V2",
            "        updated[\"aura_two_token\"] = self._profile is AURA_V2\n        updated[\"omniduplex_max_tokens\"] = config.max_tokens\n        updated[\"omniduplex_temperature\"] = config.temperature"
        ]
    ],
    "model_executor/stage_input_processors/aura_omni.py": [
        [
            "\"max_new_tokens\": [1 if close_only else int(_first_value(additional_info.get(\"tts_max_new_tokens\"), 2048))],",
            "\"max_new_tokens\": [1 if close_only else int(_first_value(additional_info.get(\"tts_max_new_tokens\"), 4096))],  # OMNIDUPLEX_GENERATION_V1"
        ]
    ]
}
pending = []
for relative, edits in changes.items():
    path = root / relative
    old = path.read_text()
    if "OMNIDUPLEX_GENERATION_V1" in old:
        print("Already patched:", relative)
        continue
    updated = old
    for before, after in edits:
        if updated.count(before) != 1:
            raise SystemExit("Unexpected installed source: " + relative + " / " + before[:80])
        updated = updated.replace(before, after, 1)
    compile(updated, str(path), "exec")
    pending.append((path, old, updated))
for path, old, updated in pending:
    backup = path.with_name(path.name + ".omniduplex-generation.bak")
    if not backup.exists():
        backup.write_text(old)
    path.write_text(updated)
    print("Patched:", path)
# Actual class-level sampling verification against the installed package.
from vllm.sampling_params import SamplingParams
from vllm_omni.model_executor.models.aura_omni.duplex.plugin import AuraDuplexPlugin
p = AuraDuplexPlugin(lambda *args, **kwargs: b"")
defaults = (SamplingParams(max_tokens=256), SamplingParams(max_tokens=2049, temperature=0.3, stop_token_ids=[248070, 248046]), SamplingParams(max_tokens=4096), SamplingParams(max_tokens=16384))
for limit, temp in [(257, 0.0), (2049, 0.3), (4097, 0.7)]:
    effective = p.configure_sampling_params(runtime_config={"omniduplex_max_tokens": limit, "omniduplex_temperature": temp}, defaults=defaults)
    assert effective[1].max_tokens == limit and effective[1].temperature == temp
    assert effective[1].min_tokens == 0 and effective[1].extra_args["aura_mode"] == "streaming"
    assert effective[0].max_tokens == 256 and effective[2].max_tokens == 4096
    print("AURA_GENERATION verified thinker max_tokens=%d temperature=%.2f talker max_tokens=%d" % (limit, temp, effective[2].max_tokens))
print("Generation patch installed; restart AURA")
