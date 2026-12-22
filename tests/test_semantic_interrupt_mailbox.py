import asyncio
import unittest
from unittest.mock import AsyncMock

from omniduplex_native.semantic_interrupt import Effect, Owner
from omniduplex_native.semantic_interrupt_mailbox import SemanticInterruptMailbox


class RecordingMailbox:
    def __init__(self):
        self.turn_owner = Owner(4, 2)
        self.playing = "assistant-A"
        self.waiting_input = "user-B"
        self.inbox = asyncio.Queue()
        self.events = []
        self.cancel_ok = True

    def owner(self):
        return self.turn_owner

    def response_id(self):
        return self.playing

    def has_input(self, probe):
        return probe.input_id == self.waiting_input

    def post(self, event):
        self.inbox.put_nowait(event)

    async def cancel_owned(self, probe):
        if not self.cancel_ok or probe.old_response_id != self.playing:
            return False
        self.events.append(("cancel", probe.old_response_id))
        self.playing = None
        self.turn_owner = Owner(5, 2)
        return True

    async def next_reply(self, probe):
        assert self.has_input(probe)
        self.events.append(("reply", probe.input_id))
        self.waiting_input = None

    def discard(self, probe):
        assert self.has_input(probe)
        self.events.append(("discard", probe.input_id))
        self.waiting_input = None

    def restore(self, probe):
        self.events.append(("restore", probe.old_response_id))


class SemanticInterruptVerticalMockTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mailbox = RecordingMailbox()
        self.controller = SemanticInterruptMailbox(self.mailbox)
        self.stages = type("IsolatedStages", (), {})()
        self.stages.transcribe_only = AsyncMock(return_value="请继续解释")
        self.stages.judge_only = AsyncMock(return_value="YES")

    def start(self):
        probe = self.controller.start(
            request_id="private-B", input_id="user-B", old_response_id="assistant-A",
            timeout_s=2, stages=self.stages,
        )
        self.assertIsNotNone(probe)
        return probe

    async def verdict_event(self):
        return await asyncio.wait_for(self.mailbox.inbox.get(), timeout=1)

    async def test_yes_cannot_stop_until_mailbox_and_only_replies_once(self):
        self.start()
        message = await self.verdict_event()
        self.assertEqual(self.mailbox.events, [])
        self.assertIs(await self.controller.result(message), Effect.REPLACE)
        self.assertIs(await self.controller.result(message), Effect.IGNORE)
        self.assertEqual(self.mailbox.events, [("cancel", "assistant-A"), ("reply", "user-B")])

    async def test_no_keeps_same_playback_and_does_not_start_llm(self):
        self.stages.judge_only.return_value = "NO"
        self.start()
        self.assertIs(await self.controller.result(await self.verdict_event()), Effect.RESTORE)
        self.assertEqual(self.mailbox.events, [("discard", "user-B"), ("restore", "assistant-A")])
        self.assertEqual(self.mailbox.playing, "assistant-A")

    async def test_new_playback_is_not_touched(self):
        self.start()
        event = await self.verdict_event()
        self.mailbox.playing = "assistant-other"
        self.assertIs(await self.controller.result(event), Effect.DISCARD)
        self.assertEqual(self.mailbox.events, [("discard", "user-B")])
        self.assertEqual(self.mailbox.playing, "assistant-other")

    async def test_already_played_back_does_not_send_cancel(self):
        self.start()
        event = await self.verdict_event()
        self.mailbox.playing = None
        self.assertIs(await self.controller.result(event), Effect.NEW_REPLY)
        self.assertEqual(self.mailbox.events, [("reply", "user-B")])

    async def test_cancel_failure_does_not_allow_new_response(self):
        self.mailbox.cancel_ok = False
        self.start()
        self.assertIs(await self.controller.result(await self.verdict_event()), Effect.DISCARD)
        self.assertEqual(self.mailbox.events, [("discard", "user-B"), ("restore", "assistant-A")])

    async def test_closed_mailbox_ignores_late_completion(self):
        self.start()
        event = await self.verdict_event()
        task = self.controller.cancel_pending()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        self.assertIs(await self.controller.result(event), Effect.IGNORE)
        self.assertEqual(self.mailbox.events, [("discard", "user-B")])


if __name__ == "__main__":
    unittest.main()
