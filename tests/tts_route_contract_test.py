"""GPU-free Console protocol and Native proof/config contract coverage."""
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import time
import unittest
from types import SimpleNamespace

from app.api_route_proof import TTS_ACK_FIELD, TTS_ROUTE_FIELD, attach_tts, proof
from app.protocol import to_native, to_public
from omniduplex_native.api_routes import verify
from omniduplex_native.api_tts import ADAPTERS
from omniduplex_native.api_tts_profile import parameter_rules, provider_catalog, resolve_parameters
from omniduplex_native.api_tts_routes import TTS_INFO, TTS_PARAMETERS, tts_route_for_update
from omniduplex_native.tts_route_parameters import TTS_WIRE_PARAMETERS


KEY = "fixture-TTS-route-signing-key-for-boundary-tests"
CASES = {
    "vllm": ("websocket", "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"),
    "qwen_realtime": ("websocket", "qwen3-tts-flash-realtime"),
    "qwen_audio": ("websocket", "qwen-audio-3.1-tts-flash"),
    "cosyvoice": ("websocket", "cosyvoice-v3.5-flash"),
    "minimax": ("websocket", "speech-2.8-turbo"),
    "volcengine": ("websocket_binary", "seed-icl-2.0"),
    "volcengine_seed3": ("websocket", "doubao-seed-tts-3.0"),
    "xfyun_clone": ("websocket", "x5_clone", "x6_clone"),
}


def binding(model="x5_clone", suffix="a"):
    return SimpleNamespace(worker_route="odt_" + suffix * 60, connection_ref="tts:fixture", model_id=model)


def outbound(selected, parameters):
    return json.loads(to_native(
        '{"type":"session.update","session":{}}',
        internal_route=lambda event: attach_tts(event, selected, KEY, parameters),
    ))["session"]["extra_body"]


class TTSRouteContract(unittest.TestCase):
    def test_console_protocol_imports_without_native_or_console_schema_modules(self):
        # Enforce the import boundary even though this suite also runs with both
        # source directories on PYTHONPATH for the interoperability tests.
        backend = Path(__file__).resolve().parents[1] / "console" / "backend"
        scenario = textwrap.dedent("""\
            import sys

            class ProtocolOnly:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".", 1)[0] in {"omniduplex_native", "fastapi", "pydantic", "sqlalchemy", "cryptography", "yaml"}:
                        raise ModuleNotFoundError("Optional modules are deliberately unavailable", name=fullname)

            sys.path.insert(0, sys.argv[1])
            sys.meta_path.insert(0, ProtocolOnly())
            from app import api_route_proof, protocol

            assert protocol.PUBLIC_MODEL == "cascade"
            wire = api_route_proof.TTS_WIRE_PARAMETERS
            raw = '{"type":"session.updated","session":{"extra_body":{"' + wire + '":{}}}}'
            assert wire not in protocol.to_public(raw)
            raw = '{"type":"session.updated","session":{"omniduplex_local_models":{"llm":"Qwen/Demo"}}}'
            assert "omniduplex_local_models" not in protocol.to_public(raw)
            raw = '{"type":"response.done","response":{"metadata":{"vllm_omni":{"omniduplex_stage_io":[{"fields":[{"value":"fixture-private"}]}]}}}}'
            public = protocol.to_public(raw)
            assert "omniduplex_stage_io" not in public
            assert "fixture-private" not in public
            raw = '{"type":"session.updated","session":{"extra_body":{"omniduplex_stage_io_proof":"fixture-proof"}}}'
            assert "fixture-proof" not in protocol.to_public(raw)
            try:
                protocol.native_event({"type":"session.update","session":{"extra_body":{"omniduplex_stage_io_proof":"forged"}}})
            except ValueError:
                pass
            else:
                raise AssertionError("A client-supplied Stage proof was accepted")
        """)
        result = subprocess.run([sys.executable, "-I", "-c", scenario, str(backend)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_all_adapters_preserve_default_and_explicit_application_parameters(self):
        self.assertEqual(set(CASES), set(ADAPTERS))
        catalog = provider_catalog()
        for adapter, (transport, *models) in CASES.items():
            self.assertEqual(catalog[adapter]["transport"], transport)
            for model in models:
                self.assertIn(model, catalog[adapter]["models"])
                rules = parameter_rules(adapter, model)
                # At least one supported parameter, exercising JSON typing and
                # canonical serialization in all the provider contracts.
                key, rule = next(iter(rules.items()))
                explicit = {key: rule["default"] if rule["type"] != "string" else "合成测试"}
                selected = binding(model)
                for parameters in ({}, explicit):
                    with self.subTest(adapter=adapter, transport=transport, model=model, parameters=parameters):
                        extra = outbound(selected, parameters)
                        self.assertNotIn(TTS_PARAMETERS, extra)
                        self.assertEqual(extra[TTS_WIRE_PARAMETERS], parameters)
                        runtime = tts_route_for_update(extra[TTS_ROUTE_FIELD], extra[TTS_WIRE_PARAMETERS], {}, KEY)
                        self.assertEqual(runtime[TTS_INFO], {
                            "route": selected.worker_route, "model_id": model, "connection_ref": selected.connection_ref,
                        })
                        self.assertEqual(runtime[TTS_PARAMETERS], parameters)
                        self.assertEqual(resolve_parameters(adapter, model, None, runtime[TTS_PARAMETERS])[key],
                                         explicit[key] if parameters else rule["default"])
                        public = json.loads(to_public(json.dumps({
                            "type": "session.updated", "session": {"extra_body": extra, TTS_ACK_FIELD: selected.worker_route},
                        })))
                        self.assertEqual(public["session"]["extra_body"], {})
                        self.assertNotIn(TTS_ACK_FIELD, public["session"])

    def test_parameter_proof_is_required_and_cannot_be_reused_for_different_options(self):
        selected = binding()
        parameters = {"language": "zh", "volume": 0}
        extra = outbound(selected, parameters)
        token = extra[TTS_ROUTE_FIELD]
        current = tts_route_for_update(token, parameters, {}, KEY)
        self.assertEqual(tts_route_for_update(token, dict(reversed(list(parameters.items()))), current, KEY), {})
        for state in ({}, current):
            for credential, options in ((None, parameters), (token, None), (token, {"volume": 1}),
                                        (token, {"volume": float("nan")}), (token, {"volume": False})):
                with self.subTest(has_credential=credential is not None, state=bool(state)):
                    with self.assertRaises(ValueError):
                        tts_route_for_update(credential, options, state, KEY)
        fresh = outbound(selected, {"volume": 50})
        self.assertEqual(tts_route_for_update(fresh[TTS_ROUTE_FIELD], fresh[TTS_WIRE_PARAMETERS],
                                              current, KEY)[TTS_PARAMETERS], {"volume": 50})
        other = outbound(binding(suffix="b"), {})
        with self.assertRaisesRegex(ValueError, "route cannot change"):
            tts_route_for_update(other[TTS_ROUTE_FIELD], {}, current, KEY)
        expired = proof(selected, KEY, clock=lambda: time.time() - 120, tts_parameters=parameters)
        with self.assertRaises(ValueError):
            tts_route_for_update(expired, parameters, {}, KEY)

    def test_public_private_and_mixed_versions_fail_closed(self):
        selected = binding()
        new = outbound(selected, {})
        for name in (TTS_ROUTE_FIELD, TTS_WIRE_PARAMETERS):
            with self.subTest(field=name), self.assertRaisesRegex(ValueError, "unsupported_options"):
                to_native(json.dumps({"type": "session.update", "session": {"extra_body": {name: new[name]}}}))
        # Old Console proof lacked the options claim; old Native expected only
        # the standard route claims. Neither mixed API TTS combination works.
        with self.assertRaises(ValueError):
            tts_route_for_update(proof(selected, KEY), {}, {}, KEY)
        with self.assertRaises(ValueError):
            verify(new[TTS_ROUTE_FIELD], KEY)
        # Non-TTS configurations emit neither private field and still use the
        # unchanged LLM/ASR proof contract.
        local = json.loads(to_native('{"type":"session.update","session":{"extra_body":{"tts_speaker":"Vivian"}}}'))
        self.assertEqual(local["session"]["extra_body"], {"tts_speaker": "Vivian"})
        llm = SimpleNamespace(worker_route="local-model", connection_ref="model:fixture", model_id="llm")
        self.assertEqual(verify(proof(llm, KEY), KEY)["route"], "local-model")


if __name__ == "__main__":
    unittest.main()
