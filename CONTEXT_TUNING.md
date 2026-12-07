# AURA v2 context tuning (L20, experimental)

Default Stage1 max_model_len 16384, max_num_batched_tokens 8192, max_tokens 1025. Other stages and GPU budgets unchanged. TTS codec limit remains 1024; very long replies may be truncated in audio. This is a deployment experiment, not a model intelligence upgrade.

Apply to existing container:
```sh
git pull --ff-only
sh scripts/aura-v2.sh tune-context
sh scripts/aura-v2.sh logs
```
The helper applies only the context patch, then restarts the existing container. The text patch is not overwritten. Reapply both patches as needed after recreation. If the mounted YAML was replaced by git and the container still sees old content, inspect /config/aura.yaml and recreate only after accounting for both patches.

History patch: 8 video clips, strip oldest 4 on overflow, 30 conversation rounds, conservative 6000-character retained text budget (drop complete oldest user groups, retaining at least the latest group). Not a tokenizer-aware hard cap; current input, tool definitions, tool outputs and vision tokens may still exceed context. Logs AURA_CONTEXT report actual history message count, rendered history character count and retained clips, not token usage. UI displays repository configuration, not live GPU measurements. Existing saved Vision Tick preference is preserved; fresh default 2 seconds.

If startup fails because KV cache capacity is insufficient, restore Stage1 max_model_len 8192 and max_tokens 513 in deploy/aura_omni_v2.yaml and restart. No change to GPU memory fractions. Do not increase GPU allocation blindly. To revert history patch without removing text patch, restore history.py and stage_input_processors/aura_omni.py from .omniduplex-context.bak only if no subsequent modifications were made; otherwise recreate pinned container and reapply text patch.
