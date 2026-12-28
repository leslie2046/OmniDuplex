"""Head diagnostics at exact Native hook and cancellation boundaries."""
import asyncio
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omniduplex_native.api_llm import ApiLLMOutput
from omniduplex_native.api_llm_timing import Timing
from omniduplex_native.api_stage_client import ApiStageClient


class PinnedHook(unittest.TestCase):
    def test_actual_pinned_shared_llm_hook(self):
        source=os.environ.get("OMNI_LLM_PINNED_SOURCE")
        if not source:self.skipTest("exact unpatched upstream source not available")
        from omniduplex_native import patch_api_stage
        with tempfile.TemporaryDirectory() as tmp:
            dest=Path(tmp)/"vllm_omni"
            for path in ("engine/stage_runtime.py","engine/stage_pool.py","engine/duplex/session/model_channel.py"):
                target=dest/path
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy(Path(source)/path,target)
            with patch.object(patch_api_stage.importlib.util,"find_spec",
                              return_value=SimpleNamespace(origin=str(dest/"__init__.py"))), \
                 patch.object(patch_api_stage,"patch_tts_routing"):
                # Exercise the actual LLM hooks only; unrelated TTS routing is
                # covered independently and needs additional upstream files.
                patch_api_stage.patch()
                patch_api_stage.patch()  # idempotent patch applied to the exact pin
            patched=(dest/"engine/stage_runtime.py").read_text()
            self.assertIn("client = wrap_client(client, metadata, vllm_config, replica_id)",patched)
            self.assertIn("return NativeApiStageClient(plan)",patched)


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_after_stream_starts_and_queue_cleanup(self):
        ready=asyncio.Event()
        closed=asyncio.Event()
        async def stream(config,msg,*,timing,**kw):
            try:
                timing.mark("head_rpc_start_ms")
                timing.mark("head_first_text_ms")
                yield ApiLLMOutput("synthetic")
                ready.set()
                await asyncio.Future()
            finally:
                timing.rpc_finished("cancelled")
                closed.set()
        stage=ApiStageClient(None,stream=stream)
        t=Timing("head")
        buf=io.StringIO()
        with redirect_stdout(buf):
            await stage.add_request_async("private",[],timing=t)
            await asyncio.wait_for(ready.wait(),1)
            # Consume a genuine visible first result, then cancel.
            self.assertEqual((await stage.get_output_async()).output.text,"synthetic")
            await stage.abort_requests_async(["private"])
            await stage.aclose()
        self.assertTrue(closed.is_set())
        rows=[json.loads(l.split("API LLM timing ",1)[1]) for l in buf.getvalue().splitlines()]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["outcome"],"cancelled")
        self.assertIsNotNone(rows[0]["head_first_output_dequeued_ms"])
        self.assertIsNone(rows[0]["head_terminal_dequeued_ms"])
        self.assertFalse(stage._timings or stage._tasks or stage._active)
        self.assertNotIn("synthetic",buf.getvalue())
        self.assertNotIn("private",buf.getvalue())
