"""Exercise the sidecar patch against the scheduler shipped in the Native image."""
import ast
import importlib.util
from pathlib import Path
import runpy
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock


@unittest.skipUnless(importlib.util.find_spec("vllm"), "requires the Native runtime")
class StreamingUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from vllm.v1.token_buffer import TokenBuffer, extend_from_slice

        patch = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/realtime-asr-scheduler.py"))
        package = Path(importlib.util.find_spec("vllm").origin).parent
        source = (package / "v1/core/sched/scheduler.py").read_text()
        tree = ast.parse(patch["patch_scheduler_source"](source))
        method, = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                   and n.name == "_update_request_as_session"]
        scope = dict(TokenBuffer=TokenBuffer, extend_from_slice=extend_from_slice,
                     Request=object, StreamingUpdate=object, logger=Mock(),
                     RequestStatus=NS(WAITING_FOR_STREAMING_REQ="paused", WAITING="waiting"))
        exec(compile(ast.Module(body=[method], type_ignores=[]), "scheduler.py", "exec"), scope)
        cls.update = staticmethod(scope[method.name])
        cls.buffer = TokenBuffer

    def setUp(self):
        self.scheduler = Mock(max_model_len=5, num_sampled_tokens_per_step=1,
                              dropped_streaming_updates=[], collect_stats=False,
                              num_waiting_for_streaming_input=1, hash_block_size=4)
        self.scheduler.vllm_config.model_config.architectures = ["Qwen3ASRRealtimeGeneration"]
        self.session = Mock(request_id="r", num_tokens=4, num_prompt_tokens=2,
                            num_computed_tokens=3, status="paused", block_hashes=[1],
                            prompt_token_ids=self.buffer([1, 2]), _all_token_ids=self.buffer([1, 2, 3, 4]),
                            _output_token_ids=[3, 4], mm_features=["old"])
        self.chunk = NS(prompt_token_ids=[5, 6], mm_features=["new"], arrival_time=1,
                        sampling_params=None, max_tokens=10)

    def test_only_new_segment_counts_and_native_queue_is_refreshed(self):
        self.assertTrue(self.update(self.scheduler, self.session, self.chunk))
        self.assertEqual(list(self.session._all_token_ids), [5, 6])
        self.assertEqual(self.session._output_token_ids, [])
        self.assertEqual(self.session.mm_features, ["new"])
        self.assertEqual(self.session.block_hashes, [])
        self.scheduler._free_request_blocks.assert_called_once_with(self.session)
        self.scheduler._refresh_queued_workload.assert_called_once_with(self.session)
        self.assertEqual(self.scheduler.num_waiting_for_streaming_input, 0)

    def test_oversized_new_segment_is_dropped_without_reset(self):
        self.chunk.prompt_token_ids = list(range(5))
        self.assertFalse(self.update(self.scheduler, self.session, self.chunk))
        self.assertEqual(self.scheduler.dropped_streaming_updates, [self.session])
        self.scheduler._free_request_blocks.assert_not_called()

    def test_other_architectures_keep_history(self):
        self.scheduler.vllm_config.model_config.architectures = ["Other"]
        self.scheduler.max_model_len = 6
        self.chunk.mm_features = []
        self.assertTrue(self.update(self.scheduler, self.session, self.chunk))
        self.assertEqual(list(self.session._all_token_ids), [1, 2, 3, 5, 6])
        self.scheduler._free_request_blocks.assert_not_called()
