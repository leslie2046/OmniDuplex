import asyncio
import unittest

from omniduplex_native.early_interruption import EarlyInterruptionGate, EarlyVerdict


class EarlyInterruptionGateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.decisions = []
        self.verdict = EarlyVerdict.INTERRUPT
        self.gate = EarlyInterruptionGate(
            self.probe, self.decisions.append,
            stable_s=.015, min_interval_s=.025, timeout_s=.04,
        )

    async def asyncTearDown(self):
        self.gate.reset()
        await asyncio.sleep(.01)

    async def probe(self, evidence):
        self.calls.append(evidence)
        return self.verdict

    async def pause(self):
        await asyncio.sleep(.06)

    def observe(self, revision, text, owner="old-response/input-a"):
        self.gate.observe(owner, revision, text)

    async def test_all_languages_one_model_verdict_no_wordlist(self):
        for i, text in enumerate(("我其实想换个话题", "Je voudrais interrompre", "ちょっと違います")):
            self.gate.reset()
            self.calls.clear()
            self.decisions.clear()
            self.observe(1, text, owner=f"input-{i}")
            self.assertFalse(self.calls)
            await self.pause()
            self.assertEqual([c.text for c in self.calls], [text])
            self.assertEqual(len(self.decisions), 1)
            self.assertTrue(self.gate.is_current(self.decisions[0]))

    async def test_debounce_exact_duplicate_and_model_authority(self):
        self.verdict = EarlyVerdict.KEEP
        self.observe(1, "等")
        self.observe(2, "等一下")
        self.assertEqual(self.calls, [])
        await self.pause()
        self.assertEqual([c.text for c in self.calls], ["等一下"])
        self.assertFalse(self.decisions)  # even an explicit stop phrase obeys the model
        self.observe(3, "等一下")
        self.observe(4, " 等一下 ")
        await self.pause()
        self.assertEqual(len(self.calls), 1)
        self.verdict = EarlyVerdict.INTERRUPT
        self.observe(5, "请让我先问一个问题")
        await self.pause()
        self.assertEqual(len(self.decisions), 1)
        decision = self.decisions[0]
        self.observe(6, decision.text)
        self.assertTrue(self.gate.is_current(decision))
        self.observe(7, "我并不是要问问题")
        self.assertFalse(self.gate.is_current(decision))

    async def test_punctuation_revision_reprobes_after_wait(self):
        self.verdict = EarlyVerdict.WAIT
        self.observe(1, "为什么")
        await self.pause()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.decisions)
        self.verdict = EarlyVerdict.INTERRUPT
        self.observe(2, "为什么？")
        await self.pause()
        self.assertEqual([call.text for call in self.calls], ["为什么", "为什么？"])
        self.assertEqual(len(self.decisions), 1)
        self.assertTrue(self.gate.is_current(self.decisions[0]))

    async def test_punctuation_revision_invalidates_pending_interrupt(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def probe(evidence):
            self.calls.append(evidence)
            if evidence.revision == 1:
                started.set()
                await release.wait()
                return EarlyVerdict.INTERRUPT
            return EarlyVerdict.KEEP

        self.gate._probe = probe
        self.observe(1, "停一下")
        await asyncio.wait_for(started.wait(), .5)
        self.observe(2, "“停一下”")
        release.set()
        await self.pause()
        self.assertEqual([call.text for call in self.calls], ["停一下", "“停一下”"])
        self.assertFalse(self.decisions)

    async def test_keep_wait_and_rewrite(self):
        self.verdict = EarlyVerdict.KEEP
        self.observe(1, "嗯")
        await self.pause()
        self.verdict = EarlyVerdict.WAIT
        self.observe(2, "嗯但是")
        await self.pause()
        self.verdict = EarlyVerdict.WAIT
        self.observe(3, "嗯但是你说错了")
        await self.pause()
        self.verdict = EarlyVerdict.KEEP
        self.observe(4, "他说等一下")
        await self.pause()
        self.assertFalse(self.decisions)
        self.assertEqual(len(self.calls), 4)
        self.verdict = EarlyVerdict.INTERRUPT
        self.observe(5, "请停一下")
        await self.pause()
        self.assertEqual(len(self.calls), 4)  # bounded per input, final stays independent

    async def test_owner_change_invalidates_and_serializes_probe(self):
        started, release = asyncio.Event(), asyncio.Event()
        active = 0
        max_active = 0

        async def slow(evidence):
            nonlocal active, max_active
            self.calls.append(evidence)
            active += 1
            max_active = max(active, max_active)
            try:
                if evidence.owner == "a":
                    started.set()
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        await asyncio.sleep(.01)
                return EarlyVerdict.INTERRUPT
            finally:
                active -= 1

        self.gate._probe = slow
        self.observe(1, "停一下", "a")
        await asyncio.wait_for(started.wait(), .5)
        self.observe(1, "等一下", "b")
        await self.pause()
        self.assertEqual(max_active, 1)
        self.assertEqual([c.owner for c in self.decisions], ["b"])

    async def test_overwritten_partial_and_timeout(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(evidence):
            self.calls.append(evidence)
            started.set()
            await release.wait()
            return EarlyVerdict.INTERRUPT if evidence.revision == 1 else EarlyVerdict.WAIT

        self.gate._probe = slow
        self.observe(1, "停一下")
        await asyncio.wait_for(started.wait(), .5)
        self.observe(2, "不用停一下")
        release.set()
        await self.pause()
        self.assertEqual(self.decisions, [])
        release.clear()
        self.observe(3, "嗯但是")
        await self.pause()
        self.assertEqual(self.decisions, [])
        self.gate.reset()
        release.set()
        await self.pause()
        self.assertEqual(self.decisions, [])

    async def test_bad_result_or_empty_never_commits(self):
        self.observe(1, "")
        self.observe(2, "...")
        await self.pause()
        self.assertFalse(self.calls)
        self.verdict = "INTERRUPT"  # unparsed output is not an enum
        self.observe(3, "停一下")
        await self.pause()
        self.assertFalse(self.decisions)
