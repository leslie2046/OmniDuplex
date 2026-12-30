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


    def test_effective_local_temperature_capture_and_readback(self):
        import ast
        from omniduplex_native import patch_public_session
        # Resolve the installed plugin, not the test checkout: Docker builds
        # bind-mount tests into a separate directory.
        path = Path(patch_public_session.__file__).with_name("cascade.py")
        tree = ast.parse(path.read_text())
        plugin = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CascadeDuplexPlugin")
        method = next(n for n in plugin.body if isinstance(n, ast.FunctionDef) and n.name == "capture_session_sampling")
        field = "_omniduplex_local_temperature_readback"
        class Sampling:
            def __init__(self, temperature):
                self.temperature = temperature
        namespace = {"LOCAL_TEMPERATURE_READBACK":field, "SamplingParams":Sampling,
                     "use_api":lambda runtime: runtime.get("managed", False)}
        exec(compile(ast.Module(body=[method], type_ignores=[]), "<capture>", "exec"), namespace)
        capture = namespace["capture_session_sampling"]
        cfg = {"temperature":None}
        # Stage pointers and validated runtime sampling are the actual source.
        capture(SimpleNamespace(llm=2), cfg, (Sampling(.1), Sampling(.2), Sampling(.37)))
        self.assertEqual(cfg, {"temperature":None, field:.37})
        original, replacement = patch_public_session.EDITS[asr.SESSION_FILE][-1]
        source = "def readback(self):\n        payload = {}\n" + replacement
        exec(compile(source, "<readback>", "exec"), namespace)
        self.assertEqual(namespace["readback"](SimpleNamespace(runtime_config=cfg)), {"temperature":.37})
        # API route cannot inherit local sampling; malformed values are omitted.
        for runtime, value in (({"managed":True, field:.37}, .5), ({field:.37}, float("nan")),
                               ({field:.37}, True), ({field:.37}, -1)):
            capture(SimpleNamespace(llm=2), runtime, (Sampling(.1), Sampling(.2), Sampling(value)))
            self.assertNotIn(field, runtime)
            self.assertEqual(namespace["readback"](SimpleNamespace(runtime_config=runtime)), {})
        control = patch_public_session.EDITS["engine/duplex/session/control.py"][0]
        self.assertIn("capture_sampling(candidate_runtime_config, configured_sampling)", control[1])

        runner_edits = patch_public_session.EDITS["engine/duplex/session/runner.py"]
        startup = next(new for old,new in runner_edits if 'session.created' in old)
        class Session:
            runtime_config = {"temperature":None}
            def replace_runtime_config(self, value):
                self.runtime_config = value
            def as_public_dict(self):
                return namespace["readback"](self)
        session = Session()
        events = []
        runtime = SimpleNamespace(llm=2)
        runtime.configure_sampling_params = lambda **kwargs: kwargs["defaults"]
        runtime.capture_session_sampling = lambda config, params: capture(runtime, config, params)
        runner = SimpleNamespace(plugin=runtime, emit=events.append,
                                 stage_port=SimpleNamespace(sampling_defaults=lambda: (Sampling(.1), Sampling(.2), Sampling(.63))))
        body = "def start(self, session):\n" + startup + "\n"
        exec(compile(body, "<startup>", "exec"), namespace)
        namespace["start"](runner, session)
        self.assertEqual(events, [{"type":"session.created", "session":{"temperature":.63}}])
        self.assertIsNone(session.runtime_config["temperature"])
