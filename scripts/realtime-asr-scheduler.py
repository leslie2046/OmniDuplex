"""Scoped Qwen3-ASR single-turn scheduler reset for vLLM 0.36.0.

Adapted from https://github.com/vllm-project/vllm/pull/56218.
Keep the native Realtime WebSocket and resumable request identity, but discard
previous segment model context. Other model architectures are unaffected.
"""
import importlib.util
from pathlib import Path
from textwrap import indent


def patch_scheduler_source(source):
    size = "        new_num_tokens = session.num_tokens - 1 + len(update.prompt_token_ids or ())\n"
    start = "        # Keep all output tokens but the final sampled one.\n"
    end = "        session.arrival_time = update.arrival_time\n"
    token_import = "from vllm.v1.token_buffer import extend_from_slice"
    required = ("def _free_request_blocks(", "self._pending_encoder_input_ids",
                "self._inflight_prefills", "self.reset_preempted_req_ids",
                "self.encoder_cache_manager.free(", "self._refresh_queued_workload(session)")
    if any(source.count(item) != 1 for item in (size, start, end, token_import)) or any(
            item not in source for item in required):
        raise RuntimeError("Unsupported vLLM scheduler layout for Qwen3-ASR reset")

    if not source.index(size) < source.index(start) < source.index(end):
        raise RuntimeError("Unexpected vLLM streaming update order")

    # Check the actual segment against the native length limit. Both paths
    # retain vLLM's drop handling, queue accounting, statistics and bool result.
    source = source.replace(token_import, "from vllm.v1.token_buffer import TokenBuffer, extend_from_slice")
    source = source.replace(size, '''        single_turn = "Qwen3ASRRealtimeGeneration" in self.vllm_config.model_config.architectures
        new_num_tokens = (0 if single_turn else session.num_tokens - 1) + len(update.prompt_token_ids or ())
''')
    first, last = source.index(start), source.index(end)
    reset = '''        if single_turn:
            self._free_request_blocks(session)
            self.encoder_cache_manager.free(session)
            self._pending_encoder_input_ids.pop(session.request_id, None)
            self._inflight_prefills.discard(session)
            self.reset_preempted_req_ids.add(session.request_id)
            session.prompt_token_ids = TokenBuffer(update.prompt_token_ids or ())
            session._all_token_ids[:] = session.prompt_token_ids
            session._output_token_ids.clear()
            session.num_prompt_tokens = len(session.prompt_token_ids)
            session.num_computed_tokens = 0
            session.num_output_placeholders = 0
            session.spec_token_ids = []
            session.mm_features = list(update.mm_features or ())
            session.block_hashes.clear()
            session.update_block_hashes()
        else:
'''
    source = source[:first] + reset + indent(source[first:last], "    ") + source[last:]
    compile(source, "scheduler.py", "exec")
    return source


def install():
    spec = importlib.util.find_spec("vllm.v1.core.sched.scheduler")
    if spec is None or not spec.origin:
        raise RuntimeError("Cannot find vLLM scheduler")
    path = Path(spec.origin)
    path.write_text(patch_scheduler_source(path.read_text()))
    print("Realtime ASR: Qwen3-ASR single-turn scheduler reset enabled (PR #56218 backport)", flush=True)
