"""Scoped Qwen3-ASR single-turn scheduler reset for vLLM 0.34.0.

Adapted from https://github.com/vllm-project/vllm/pull/56218.
Keep the native Realtime WebSocket and resumable request identity, but discard
previous segment model context. Other model architectures are unaffected.
"""
import importlib.util
from pathlib import Path


def patch_scheduler_source(source):
    anchor = "        # Keep all output tokens but the final sampled one.\n        keep_end = session.num_tokens - 1\n"
    import_anchor = "from vllm.v1.token_buffer import extend_from_slice"
    reset = "        # Qwen3-ASR generates a complete single-turn prompt per audio chunk.\n        # Backport the correctness-first reset from vLLM PR #56218.\n        if \"Qwen3ASRRealtimeGeneration\" in self.vllm_config.model_config.architectures:\n            self._free_request_blocks(session)\n            self.encoder_cache_manager.free(session)\n            self._pending_encoder_input_ids.pop(session.request_id, None)\n            self._inflight_prefills.discard(session)\n            self.reset_preempted_req_ids.add(session.request_id)\n\n            prompt_token_ids = TokenBuffer(update.prompt_token_ids or ())\n            session.prompt_token_ids = prompt_token_ids\n            session._all_token_ids[:] = prompt_token_ids\n            session._output_token_ids.clear()\n            session.num_prompt_tokens = len(prompt_token_ids)\n            session.num_computed_tokens = 0\n            session.num_output_placeholders = 0\n            session.spec_token_ids = []\n            session.mm_features = list(update.mm_features or ())\n            session.block_hashes.clear()\n            session.update_block_hashes()\n\n            session.arrival_time = update.arrival_time\n            session.sampling_params = update.sampling_params\n            session.prefix_cache_hit_limit = session.get_prefix_cache_hit_limit()\n            session.max_tokens = update.max_tokens\n            if session.status == RequestStatus.WAITING_FOR_STREAMING_REQ:\n                self.num_waiting_for_streaming_input -= 1\n            session.status = RequestStatus.WAITING\n            if self.log_stats:\n                session.record_event(EngineCoreEventType.QUEUED)\n            logger.debug(\"Qwen3-ASR: reset streaming context for %s\", session.request_id)\n            return\n\n"
    if source.count(anchor) != 1 or source.count(import_anchor) != 1:
        raise RuntimeError("Unsupported vLLM scheduler layout for Qwen3-ASR reset")
    required = ("def _free_request_blocks(", "self._pending_encoder_input_ids",
                "self._inflight_prefills", "self.reset_preempted_req_ids",
                "self.encoder_cache_manager.free(")
    if any(item not in source for item in required):
        raise RuntimeError("Missing vLLM scheduler reset prerequisites")
    source = source.replace(import_anchor,
                            "from vllm.v1.token_buffer import TokenBuffer, extend_from_slice", 1)
    source = source.replace(anchor, reset + anchor, 1)
    compile(source, "scheduler.py", "exec")
    return source


def install():
    spec = importlib.util.find_spec("vllm.v1.core.sched.scheduler")
    if spec is None or not spec.origin:
        raise RuntimeError("Cannot find vLLM scheduler")
    path = Path(spec.origin)
    source = path.read_text()
    path.write_text(patch_scheduler_source(source))
    print("Realtime ASR: Qwen3-ASR single-turn scheduler reset enabled (PR #56218 backport)", flush=True)
