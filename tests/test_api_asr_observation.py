import asyncio
import unittest
from unittest.mock import AsyncMock

from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_asr_worker import EmptyASRTranscript
from omniduplex_native.api_asr_observation import EVENT, observe_committed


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
