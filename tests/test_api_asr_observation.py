import asyncio
import unittest
from unittest.mock import AsyncMock

from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_asr_worker import EmptyASRTranscript
from omniduplex_native.api_asr_observation import EVENT, observe_committed, recognize_current_turn


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_status_and_no_content(self):
        for result, status in (("private transcript", "succeeded"),
                (EmptyASRTranscript("private"), "empty"),
                (ApiASRError("private provider response"), "failed"),
                (asyncio.CancelledError(), "cancelled")):
            events = []
            stamps = iter((10.0, 10.125))
            recognize = AsyncMock(side_effect=result) if isinstance(result, BaseException) else AsyncMock(return_value=result)
            args = (recognize, "private route", {"audio":"private audio", "realtime_item_id":"item-1"}, events.append)
            if isinstance(result, BaseException):
                with self.assertRaises(type(result)):
                    await observe_committed(*args, epoch=1, clock=lambda:next(stamps))
            else:
                self.assertEqual(await observe_committed(*args, epoch=1, clock=lambda:next(stamps)),result)
            self.assertEqual([x["status"] for x in events],["unknown",status])
            self.assertEqual(events[0]["attempt_id"],events[1]["attempt_id"])
            self.assertEqual(events[0]["type"],EVENT)
            self.assertIsNone(events[0]["total_ms"])
            self.assertEqual(events[1]["total_ms"],125)
            self.assertNotIn("private",repr(events))

    async def test_telemetry_failure_does_not_break_recognition(self):
        def fail(event):
            raise RuntimeError("unavailable")
        self.assertEqual(await observe_committed(AsyncMock(return_value="ok"),"route",{},fail,epoch=1),"ok")


    async def test_obsolete_turn_cancels_inflight_recognition(self):
        events = []
        started, released = asyncio.Event(), asyncio.Event()
        current = True

        async def recognize(route, payload):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        task = asyncio.create_task(recognize_current_turn(
            recognize, "route", {}, events.append, epoch=1,
            is_current=lambda: current, check_interval=0.001))
        await asyncio.wait_for(started.wait(), 1)
        current = False
        self.assertIsNone(await asyncio.wait_for(task, 1))
        self.assertTrue(released.is_set())
        self.assertEqual([e["status"] for e in events], ["unknown", "cancelled"])

    async def test_current_turn_preserves_success_failure_and_external_cancel(self):
        events = []
        async def call(recognize):
            return await recognize_current_turn(recognize, "route", {},
                events.append, epoch=1, is_current=lambda: True)
        self.assertEqual(await call(AsyncMock(return_value="ok")), "ok")
        with self.assertRaises(ApiASRError):
            await call(AsyncMock(side_effect=ApiASRError("failed")))
        started, released = asyncio.Event(), asyncio.Event()

        async def recognize(route, payload):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        task = asyncio.create_task(call(recognize))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(released.is_set())
        self.assertEqual([e["status"] for e in events],
            ["unknown", "succeeded", "unknown", "failed", "unknown", "cancelled"])

    async def test_stale_before_dispatch_or_after_completion(self):
        recognize = AsyncMock(return_value="must not submit")
        events = []
        result = await recognize_current_turn(recognize, "route", {}, events.append,
            epoch=1, is_current=lambda: False)
        self.assertIsNone(result)
        recognize.assert_not_awaited()
        self.assertEqual(events, [])
        current = True

        async def finishes_after_epoch_change(route, payload):
            nonlocal current
            current = False
            return "stale"

        result = await recognize_current_turn(finishes_after_epoch_change, "route", {},
            events.append, epoch=1, is_current=lambda: current)
        self.assertIsNone(result)
        self.assertEqual([e["status"] for e in events], ["unknown", "succeeded"])
