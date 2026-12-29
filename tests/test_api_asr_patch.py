"""Regression for the actual public session/ASR session patch contracts and build order."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from omniduplex_native import patch_public_session as parity
from omniduplex_native import patch_streaming_asr as asr
from omniduplex_native.api_asr_routes import ASR_ACK_FIELD, ASR_INFO


class SessionPatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / asr.SESSION_FILE
        self.path.parent.mkdir(parents=True)
        self.original, self.with_tts = parity.EDITS[asr.SESSION_FILE][0]
        self.source = ("class Session:\n    def snapshot(self):\n"
                       "        payload = {}\n" + self.original +
                       "\n        return payload\n")
        self.path.write_text(self.source)

    def apply_public(self):
        # Run the production patch on this exact shared session file.
        with patch.dict(parity.EDITS, {asr.SESSION_FILE: [(self.original, self.with_tts)]},
                        clear=True):
            parity.apply(self.root)

    def apply_asr(self):
        # Use the same production session transformation as patch().
        source = asr.session_ack_source(self.path.read_text())
        compile(source, str(self.path), "exec")
        self.path.write_text(source)

    def assert_combined(self):
        source = self.path.read_text()
        self.assertEqual(source.count(asr.SESSION_ACK), 1)
        self.assertEqual(source.count(self.with_tts), 1)
        namespace = {"_copy_list": lambda value: list(value or ())}
        exec(compile(source, str(self.path), "exec"), namespace)
        session = namespace["Session"]()
        session.config = SimpleNamespace(extra_body={"realtime_tools": []})
        session.runtime_config = {}
        self.assertEqual(session.snapshot(), {})
        with patch.dict("os.environ", {"OMNIDUPLEX_SHARED_LLM": "1"}):
            field = "omniduplex_llm_bound_route"
            self.assertEqual(session.snapshot(), {field: "local"})
            session.runtime_config["omniduplex_api_route"] = json.dumps({"route": "managed"})
            self.assertEqual(session.snapshot(), {field: "managed"})
        route = {"route": "oda_" + "a" * 60, "connection_ref": "asr:pm_one", "model_id": "asr"}
        session.runtime_config = {ASR_INFO: json.dumps(route), "tts_speaker": "demo",
                                  "private": "must not be copied"}
        self.assertEqual(session.snapshot(), {
            ASR_ACK_FIELD: route["route"], "tts_parameters": {"tts_speaker": "demo"}})
        with patch.dict("os.environ", {"OMNIDUPLEX_SHARED_LLM": "1"}):
            for backend in ("local", "managed"):
                if backend == "managed":
                    session.runtime_config["omniduplex_api_route"] = json.dumps({"route": backend})
                self.assertEqual(session.snapshot()[field], backend)
                self.assertEqual(session.snapshot()[ASR_ACK_FIELD], route["route"])
        return source

    def test_dockerfile_order_and_idempotency(self):
        self.apply_public()
        self.apply_asr()
        combined = self.assert_combined()
        self.apply_public()
        self.apply_asr()
        self.assertEqual(self.path.read_text(), combined)

    def test_reverse_order_is_compatible(self):
        self.apply_asr()
        self.apply_public()
        combined = self.assert_combined()
        self.apply_asr()
        self.assertEqual(self.path.read_text(), combined)

    def test_upgrade_removes_legacy_deployment_catalog(self):
        self.apply_public()
        self.apply_asr()
        combined = self.assert_combined()
        legacy = combined.replace(asr.SESSION_ACK, asr.LEGACY_SESSION_ACK)
        self.assertEqual(asr.session_ack_source(legacy), combined)

    def test_unknown_or_ambiguous_source_fails_closed(self):
        for source in ("def unknown(): pass\n",
                       self.source + self.source,
                       self.source.replace(self.original, self.with_tts) + self.source,
                       self.source + "# payload[ASR_ACK_FIELD]\n"):
            with self.subTest(source=source), self.assertRaises(RuntimeError):
                asr.session_ack_source(source)
