"""CPU-only check of the actual Cascade response routing methods."""
import ast
from pathlib import Path
from types import SimpleNamespace as Box
import unittest


class CascadeOutputRoute(unittest.TestCase):
    def test_text_request_finishes_at_llm_without_tts_and_prior_audio_request_is_unchanged(self):
        path = (Path(__file__).resolve().parents[1]
                / "plugins/omniduplex_native/cascade.py")
        module = ast.parse(path.read_text())
        cls = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "CascadeDuplexPlugin")
        names = {"plan_partial_stage_output", "decide_output", "prewarms_downstream_stages"}
        nodes = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
        output = "still generating coherent text"
        seen = []
        namespace = {"output_text": lambda value: value.text, "speech_prefix": lambda text: text,
                     "DuplexOutputAction": Box(DIRECT_RESPONSE="direct"),
                     "DuplexOutputDecision": lambda **kwargs: Box(**kwargs),
                     "plan_tts": lambda *args, **kwargs: seen.append("native_tts"),
                     "plan_api_tts": lambda *args, **kwargs: seen.append("api_tts")}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
        for remote in (False, True):
            with self.subTest(tts="api" if remote else "native"):
                old = Box(modalities=("text", "audio"), tools=[], tts_configuration={"route": "fixture"} if remote else {})
                new = Box(modalities=("text",), tools=[], tts_configuration=old.tts_configuration)
                plugin = Box(llm=2, judge=1, api_tts_stage=5 if remote else None,
                             data_plane=Box(requests={"old": old, "new": new}), incremental_tts=True)
                for request_id in ("old", "new"):
                    request_output = Box(request_id=request_id, text=output)
                    decision = namespace["decide_output"](plugin, stage_id=2, final_stage_id=5,
                                                           segment_finished=True, segment_token_ids=(),
                                                           segment_output_metadata={}, output=request_output)
                    namespace["plan_partial_stage_output"](
                        plugin, None, 2, None, request_output, Box(request_id=request_id, final_stage_id=5),
                    )
                    if request_id == "new":
                        self.assertEqual(decision.action, "direct")
                        self.assertFalse(namespace["prewarms_downstream_stages"](plugin, request_id))
                    else:
                        self.assertIsNone(decision)
                self.assertEqual(seen.pop(), "api_tts" if remote else "native_tts")
                self.assertEqual(seen, [])
