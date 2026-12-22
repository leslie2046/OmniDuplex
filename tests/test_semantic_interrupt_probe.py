import asyncio
import unittest
from time import monotonic
from unittest.mock import AsyncMock

from omniduplex_native.semantic_interrupt import Effect, Owner, SemanticInterruptGate, Verdict
from omniduplex_native.semantic_interrupt_probe import run_judge_preflight


class IsolatedHeadProbeTest(unittest.IsolatedAsyncioTestCase):
    def start(self, timeout=1):
        self.gate = SemanticInterruptGate()
        self.owner = Owner(epoch=3, config_revision=1)
        self.probe = self.gate.begin(
            self.owner, request_id="auxiliary-judge-1", input_id="user-2",
            old_response_id="assistant-1", now=monotonic(), timeout_s=timeout,
        )
        self.assertIsNotNone(self.probe)
        self.port = type("StagePort", (), {})()
        self.port.transcribe_only = AsyncMock(return_value="请解释第二点")
        self.port.judge_only = AsyncMock(return_value="YES")

    async def run_probe(self):
        return await run_judge_preflight(self.probe, self.port, yes_label="YES", no_label="NO")

    async def test_yes_is_published_only_after_both_isolated_stages(self):
        self.start()
        stage_ready, finish = asyncio.Event(), asyncio.Event()

        async def judge(probe, utterance):
            self.assertIs(probe, self.probe)
            self.assertEqual(utterance, "请解释第二点")
            stage_ready.set()
            await finish.wait()
            return "YES"

        self.port.judge_only.side_effect = judge
        probe_task = asyncio.create_task(self.run_probe())
        await asyncio.wait_for(stage_ready.wait(), timeout=1)
        self.assertFalse(probe_task.done())
        self.assertIs(self.gate.pending, self.probe)
        finish.set()
        result = await asyncio.wait_for(probe_task, timeout=1)
        self.assertIs(result, Verdict.YES)
        self.port.transcribe_only.assert_awaited_once_with(self.probe)
        self.port.judge_only.assert_awaited_once_with(self.probe, "请解释第二点")
        action = self.gate.complete(
            self.probe, result, owner=self.owner, playing_response_id="assistant-1", now=monotonic(),
        )
        self.assertIs(action.effect, Effect.REPLACE)
        self.assertEqual(action.old_response_id, "assistant-1")

    async def test_no_and_malformed_both_keep_old_playback(self):
        for raw, wanted in (("NO", Verdict.NO), ("uncertain", Verdict.UNKNOWN), (None, Verdict.UNKNOWN)):
            with self.subTest(raw=raw):
                self.start()
                self.port.judge_only.return_value = raw
                result = await self.run_probe()
                self.assertIs(result, wanted)
                self.assertIs(self.gate.complete(
                    self.probe, result, owner=self.owner,
                    playing_response_id="assistant-1", now=monotonic(),
                ).effect, Effect.RESTORE)

    async def test_empty_or_unbounded_asr_does_not_run_judge(self):
        for result in (" ", None, "a" * 8001):
            with self.subTest(result=result):
                self.start()
                self.port.transcribe_only.return_value = result
                self.assertIs(await self.run_probe(), Verdict.UNKNOWN)
                self.port.judge_only.assert_not_awaited()

    async def test_timeout_cancels_probe_but_not_old_output(self):
        self.start(timeout=0.03)
        cancelled = asyncio.Event()

        async def judge(_probe, _utterance):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.port.judge_only.side_effect = judge
        self.assertIs(await asyncio.wait_for(self.run_probe(), timeout=1), Verdict.UNKNOWN)
        self.assertTrue(cancelled.is_set())
        action = self.gate.complete(
            self.probe, Verdict.UNKNOWN, owner=self.owner,
            playing_response_id="assistant-1", now=monotonic(),
        )
        self.assertIs(action.effect, Effect.RESTORE)

    async def test_hangup_preserves_probe_cancellation_for_stage_teardown(self):
        self.start()
        entered, cleaned = asyncio.Event(), asyncio.Event()

        async def asr(_probe):
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cleaned.set()

        self.port.transcribe_only.side_effect = asr
        task = asyncio.create_task(self.run_probe())
        await asyncio.wait_for(entered.wait(), timeout=1)
        self.gate.invalidate()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        self.assertTrue(cleaned.is_set())
        self.port.judge_only.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
