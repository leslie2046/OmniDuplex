"""CPU-only regression using the production patches and in-memory Native ports."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Box
import unittest
from unittest.mock import patch

from omniduplex_native import patch_empty_asr_turn as empty_patch
from omniduplex_native import patch_streaming_asr as asr_patch
from omniduplex_native import patch_provider_turn_failure as turn_patch
from omniduplex_native.provider_turn_failure import TurnFailure
from omniduplex_native.api_asr import ApiASRError, ApiASRTimeout
from omniduplex_native.api_asr_routes import ASR_INFO
from omniduplex_native.api_asr_worker import EmptyASRTranscript, ManagedASRRequestFailure


MODEL_FIXTURE = """
class Model:
    async def append_runtime_input(self, payload, *, final, expected_epoch, input_audio_part=None, **kw):
        session = self._ctx.session
        try:
            payload, remaining_input = self._ctx.plugin.split_transcription_input(payload)
            if self.fail_budget:
                raise TurnFailure("request_context_budget_exceeded")
            self.submissions.append(payload["_streaming_asr_text"])
        except Exception as exc:
            logger.exception("Failed to append duplex runtime input: %s", exc)
            self.send_runtime_error("runtime_append_failed", exc)
            return False, False
        self._mark_accepted_append_request_start(payload)
        return True, True
"""

ATTEMPT_FIXTURE = """
class Attempt:
    unanswered_source_ids: tuple[int, ...] = ()
    async def run(self):
        session, model_state = self.ctx.session, self.ctx.model_state
        try:
            append_ok, emitted_response = await self.model.append_runtime_input(
                self.payload, final=True, expected_epoch=self.epoch)
            if append_ok:
                model_state.context_locked = True
            return append_ok
        except RuntimeError:
            raise
"""


class ApiASREmptyTurn(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        directory = Path(folder.name)
        fixtures = {"model_channel": MODEL_FIXTURE, "append_task": ATTEMPT_FIXTURE}

        def load(name, edits):
            path = directory / (name + ".py")
            path.write_text(fixtures[name])
            with patch.object(asr_patch, "module_path", return_value=path):
                asr_patch.edit(name, edits)
                compiled = path.read_text()
                asr_patch.edit(name, edits)
                self.assertEqual(compiled, path.read_text())
            env = {
                "DuplexSessionState": Box(OPEN="open"),
                "logger": Box(exception=lambda *a:None), "TurnFailure":TurnFailure,
                "DuplexTurnEventType": Box(USER_STARTED=Box(value="user_started")),
                "settle_response_runtime": lambda *a, **kw: self.settled.append(kw["response_id"]),
            }
            exec(compile(compiled, str(path), "exec"), env)
            return env

        # Managed API ASR and the experimental sidecar are mutually exclusive.
        # No experimental ASR/NumPy dependency is needed for this fixture.
        self.enterContext(patch.dict(sys.modules, {
            "omniduplex_native.streaming_asr": Box(StreamingCommitBuffer=type("FixtureStreamingBuffer", (), {})),
        }))
        self.model = load("model_channel", asr_patch.EDITS + turn_patch.MODEL_EDITS)["Model"]()
        self.attempt_cls = load("append_task", empty_patch.ATTEMPT_EDITS)["Attempt"]
        self.events, self.settled, self.removed, self.released, self.ended = [], [], [], [], []
        self.items = {}
        self.model.submissions = []
        self.model.fail_budget = False
        self.model.send_runtime_error = lambda code, exc:self.events.append({"type":"error","code":code})
        self.model._mark_accepted_append_request_start = lambda _: None
        self.session = Box(
            epoch=1, state="open", config={}, runtime_config={ASR_INFO:"api-asr"},
            replace_runtime_config=lambda candidate:setattr(self.session,"runtime_config",candidate),
            session_id="fixture", active_request_id=None, active_response_id=None,
            playback=Box(as_dict=lambda:{"sent_ms":0}),
            signal_turn=lambda event:{"type":"turn", "event":event},
            input_audio_part=self.items.get, update_input_transcript=lambda *a, **kw:False,
            clear_request=self._clear_request, delete_history_item=self._delete_history_item,
            release_input_bytes=self.released.append, end_response=self._end_response,
        )
        self.ctx = Box(
            run=Box(closing=False), session=self.session,
            model_state=Box(audio_buffer=None, context_locked=False, explicit_response_create_id=None),
            plugin=Box(split_transcription_input=lambda payload:(payload,None),
                       retire_pending_function_output=lambda _, config:{**config, "cascade_batch":[]}),
        )
        self.model._ctx = self.ctx
        self.model._out = Box(emit=self.events.append, emit_events=self.events.extend,
                              emit_error=lambda code, _:self.events.append({"type":"error","code":code}))

    def _clear_request(self, id_):
        if self.session.active_request_id == id_:
            self.session.active_request_id = None
            return True
        return False

    def _delete_history_item(self, id_):
        self.removed.append(id_)
        del self.items[id_]

    def _end_response(self, **kw):
        self.ended.append((self.session.active_response_id, kw))
        self.session.active_response_id = None

    def attempt(self, index, *, owned=None, active=None):
        a = self.attempt_cls()
        self.session.active_response_id = active
        self.session.active_request_id = a.request_id = f"request-{index}"
        self.ctx.model_state.explicit_response_create_id = active
        item = f"input-{index}"
        a.payload = {"audio":"fixture-only","realtime_item_id":item}
        a.input_audio_part = self.items[item] = {}
        a.ctx, a.model, a.out = self.ctx, self.model, self.model._out
        a.epoch, a.owns_request, a.final = self.session.epoch, True, True
        a.owned_precreated_response_id = owned
        a.discard_retained_audio = lambda: self.released.append(20)
        a.pcm_reservation = Box(active=True, byte_count=10, commit=lambda:None)
        return a

    async def test_empty_consumes_only_this_turn_and_next_turn_on_same_session_runs(self):
        async def transcribe(_, payload):
            if payload["realtime_item_id"] == "input-1":
                raise EmptyASRTranscript("successful but empty")
            return "valid fixture"
        with patch("omniduplex_native.api_asr_worker.committed_transcript", transcribe):
            self.assertTrue(await self.attempt(1, owned="empty", active="empty").run())
            self.assertEqual(self.released, [10,20])
            self.assertIsNone(self.session.active_request_id)
            self.assertIsNone(self.session.active_response_id)
            self.assertIsNone(self.ctx.model_state.explicit_response_create_id)
            self.assertEqual(self.removed, ["input-1"])
            self.assertEqual(self.model.submissions, [])
            self.assertEqual(self.settled, ["empty"])
            self.assertEqual(self.ended, [("empty", {"commit_text":False, "preserve_request":True,
                                                    "seal_status":"cancelled"})])
            self.assertEqual(self.events[-1]["type"], "response.done")
            self.assertEqual(self.events[-1]["status_details"]["reason"], "no_utterance")
            self.assertEqual([event.get("status") for event in self.events], ["unknown","empty","cancelled"])
            self.assertTrue(await self.attempt(2).run())
            self.assertEqual(self.model.submissions, ["valid fixture"])
            self.assertEqual(self.session.state, "open")
            self.assertFalse(any(event["type"] == "error" for event in self.events))

    async def test_empty_does_not_finish_older_response_or_delete_reused_item(self):
        a = self.attempt(1, active="older-playing")
        async def transcribe(_, payload):
            self.items[payload["realtime_item_id"]] = {"transcript":"later"}
            raise EmptyASRTranscript("successful but empty")
        with patch("omniduplex_native.api_asr_worker.committed_transcript", transcribe):
            self.assertTrue(await a.run())
        self.assertEqual(self.session.active_response_id, "older-playing")
        self.assertEqual(self.removed, [])
        self.assertEqual(self.settled, [])
        self.assertEqual(self.ended, [])
        self.assertEqual([event.get("status") for event in self.events], ["unknown","empty"])

    async def test_no_precreated_reply_does_not_emit_a_response(self):
        async def transcribe(*_):
            raise EmptyASRTranscript("successful but empty")
        with patch("omniduplex_native.api_asr_worker.committed_transcript", transcribe):
            self.assertTrue(await self.attempt(1).run())
        self.assertEqual(self.events[-1], {"type":"turn","event":"user_started"})
        self.assertFalse(any(event["type"].startswith("response.") for event in self.events))
        self.assertEqual(self.removed, ["input-1"])

    async def test_admitted_api_failure_and_budget_error_are_single_turn_errors(self):
        for code in ("api_asr_turn_failed", "request_context_budget_exceeded"):
            with self.subTest(code=code):
                async def transcribe(_, payload):
                    if code == "api_asr_turn_failed" and payload["realtime_item_id"] == "input-1":
                        raise ManagedASRRequestFailure("provider failed")
                    return "valid fixture"
                with patch("omniduplex_native.api_asr_worker.committed_transcript", transcribe):
                    self.session.runtime_config["cascade_batch"] = ["previous-tool"]
                    self.model.fail_budget = code == "request_context_budget_exceeded"
                    self.assertTrue(await self.attempt(1, owned="failed", active="failed").run())
                    self.assertEqual(self.events[-2]["code"], code)
                    self.assertEqual(self.events[-1]["status_details"], {"type":"failed","reason":code})
                    self.assertIsNone(self.session.active_request_id)
                    self.assertIsNone(self.session.active_response_id)
                    self.assertEqual(self.session.runtime_config["cascade_batch"],
                                     [] if self.model.fail_budget else ["previous-tool"])
                    self.model.fail_budget = False
                    self.assertTrue(await self.attempt(2).run())
                self.assertEqual(self.model.submissions, ["valid fixture"])
                self.model.submissions.clear()

    async def test_non_empty_recognition_errors_remain_errors(self):
        for failure in (ApiASRError("invalid response"), ApiASRTimeout("timeout")):
            with self.subTest(failure=type(failure).__name__):
                async def transcribe(*_):
                    raise failure
                with patch("omniduplex_native.api_asr_worker.committed_transcript", transcribe):
                    self.assertFalse(await self.attempt(1).run())
                self.assertEqual(self.events[-1], {"type":"error","code":"runtime_append_failed"})
                self.assertEqual(self.events[-2]["status"], "failed")
                self.assertEqual(self.model.submissions, [])
