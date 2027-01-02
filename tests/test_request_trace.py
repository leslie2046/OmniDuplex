"""Native trace metadata works without any OTEL SDK or GPU dependency."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omniduplex_native.request_trace import request_trace_snapshot, request_input_item_id
from omniduplex_native.patch_request_trace import apply, apply_tool_trace, RELATIVE, OLD, PREVIOUS


class RequestTraceTests(TestCase):
    def test_private_snapshot_without_otel(self):
        result = {"data_plane_request_id":"private-request", "stage_metrics":{
            "1":{"omni_observed_submit_ms":2, "omni_observed_first_ms":12,
                 "private":"secret", "omni_llm_output_tokens":True},
            "2":{"omni_observed_finish_ms":float("nan")},
            "unknown":{"omni_observed_submit_ms":0}}}
        for logs_enabled in ("0", "1"):
            with self.subTest(logs_enabled=logs_enabled), patch.dict("os.environ", {"OMNI_OTEL_ENABLED":logs_enabled}):
                trace = request_trace_snapshot(result)
                self.assertEqual(trace["stages"], {"1":{"omni_observed_submit_ms":2,
                                                        "omni_observed_first_ms":12}})
                self.assertEqual(len(trace["request_ref"]),64)
                self.assertEqual(trace,request_trace_snapshot(result))
                self.assertNotEqual(trace["request_ref"],request_trace_snapshot({
                    **result,"data_plane_request_id":"different"})["request_ref"])
                self.assertNotIn("private-request",repr(trace))
                self.assertNotIn("secret",repr(trace))
                for bad in ({}, {"data_plane_request_id":"x","stage_metrics":{}},
                            {**result,"data_plane_request_id":"x"*257}):
                    self.assertIsNone(request_trace_snapshot(bad))

    def test_remote_asr_timing_only_valid_stage_zero(self):
        result = {"data_plane_request_id":"req","stage_metrics":{
            "0":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":123.5,
                 "audio":"private","transcript":"private"},
            "1":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":100}}}
        self.assertEqual(request_trace_snapshot(result)["stages"],
                         {"0":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":123.5}})
        for invalid in (True, -1, 60001, float("nan")):
            result["stage_metrics"]["0"]["omni_api_asr_total_ms"] = invalid
            self.assertIsNone(request_trace_snapshot(result))

    def test_remote_usage_does_not_reuse_native_token_estimates(self):
        result = {"data_plane_request_id": "req", "stage_metrics": {
            "2": {"omni_api_request_completed": True, "omni_api_input_tokens": 100,
                  "omni_api_output_tokens": 5, "private": "secret"},
            "3": {"omni_api_request_completed": True, "omni_api_input_tokens": 9,
                  "omni_api_output_tokens": True},
            "4": {"omni_api_input_tokens": 30, "omni_api_output_tokens": 10}}}
        rows = request_trace_snapshot(result)["stages"]
        self.assertEqual(rows, {
            "2": {"omni_api_request_completed": True, "omni_api_input_tokens": 100,
                  "omni_api_output_tokens": 5},
            "3": {"omni_api_request_completed": True}})
        self.assertNotIn("secret", repr(rows))

    def test_only_typed_reasoning_evidence_is_copied(self):
        for observed in (True, False):
            result = {"data_plane_request_id": "req", "stage_metrics": {
                "2": {"omni_api_reasoning_observed": observed, "reasoning_content": "private"},
                "3": {"omni_api_reasoning_observed": 1}}}
            trace = request_trace_snapshot(result)
            self.assertEqual(trace["stages"], {"2": {"omni_api_reasoning_observed": observed}})
            self.assertNotIn("private", repr(trace))

    def test_owned_input_is_single_explicit_item_only(self):
        one = {"realtime_item_id":"voice-a","committed_audio_segments":[{"item_id":"voice-a"}]}
        self.assertEqual(request_input_item_id(one), "voice-a")
        self.assertEqual(request_input_item_id({"committed_audio_segments":[{"item_id":"voice-a"}]}), "voice-a")
        self.assertIsNone(request_input_item_id({"history":[{"id":"two"}]}))
        self.assertIsNone(request_input_item_id({**one,"committed_audio_segments":[{"item_id":"voice-b"}]}))
        self.assertIsNone(request_input_item_id({**one,"committed_audio_segments":[{}]}))
        self.assertIsNone(request_input_item_id({"realtime_item_id":"x"*257}))

    def test_patch_upgrades_previous_request_patch_without_duplicate_metadata(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/RELATIVE
            path.parent.mkdir(parents=True)
            path.write_text("class Channel:\n    def metadata(self, model_result, response_request_metrics=None):\n"
                            "        metadata = {}\n" + PREVIOUS + "\n        return metadata\n")
            apply(root)
            once=path.read_text()
            apply(root)
            self.assertEqual(once,path.read_text())
            self.assertEqual(once.count('metadata["omniduplex_request_trace"] = request_trace'),1)
            ns={}
            exec(compile(once,str(path),"exec"),ns)
            fn=ns["Channel"]().metadata
            self.assertEqual(fn({"omniduplex_input_item_id":"voice-a"}),{"omniduplex_input_item_id":"voice-a"})
            self.assertEqual(fn({"omniduplex_input_item_id":"x"*257}),{})

    def test_patch_preserves_aggregate_and_adds_request_snapshot(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/RELATIVE
            path.parent.mkdir(parents=True)
            path.write_text("class Channel:\n    def metadata(self, model_result, stage_metrics, response_request_metrics):\n"
                            "        metadata = {'stage_metrics': stage_metrics}\n" + OLD +
                            "\n        return metadata\n")
            apply(root)
            once=path.read_text()
            apply(root)
            self.assertEqual(once,path.read_text())
            ns={}
            exec(compile(once,str(path),"exec"),ns)
            own={"0":{"omni_observed_submit_ms":1}}
            aggregate={"0":{"omni_observed_submit_ms":999}}
            data=ns["Channel"]().metadata({"data_plane_request_id":"native","stage_metrics":own},
                                            aggregate,{"other":1})
            self.assertEqual(data["stage_metrics"],aggregate)
            self.assertEqual(data["omniduplex_request_trace"]["stages"],own)
            self.assertEqual(data["response_request_metrics"],{"other":1})
            path.write_text("unrecognized upstream source")
            with self.assertRaisesRegex(RuntimeError,"Unexpected native runtime"):
                apply(root)


    def test_tool_trace_patch_links_exact_model_result_and_keeps_wire_type(self):
        import asyncio
        from types import SimpleNamespace

        # Small CPU-only seams matching the guarded upstream call sites.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            channel = root / RELATIVE
            channel.parent.mkdir(parents=True)
            channel.write_text("""from collections.abc import Mapping
class Channel:
    async def standalone(self, model_result, function_call, response_id, model_turn_id):
        data_plane_request_id = model_result.get("data_plane_request_id")
        await self._expose_function_call(
            function_call, response_id=response_id, model_turn_id=model_turn_id, request_id=data_plane_request_id
        )
    async def _expose_function_call(
        self,
        function_call: Mapping[str, object],
        *,
        response_id: str | None = None,
        model_turn_id: int | None = None,
        request_id: str | None = None,
    ) -> None:
        session = self.session
        event = {"response_id": response_id, "call_id": function_call["call_id"]}
        if session.capabilities.supports_input_processing_ack and model_turn_id is not None:
            event["model_turn_id"] = model_turn_id
        self._out.emit(event)
    async def spoken(self, model_result, function_call, speech_response_id):
        request_id = model_result.get("data_plane_request_id")
        if True:
            if True:
                await self._expose_function_call(
                    function_call,
                    request_id=request_id,
                    response_id=speech_response_id if isinstance(speech_response_id, str) else None,
                    model_turn_id=coerce_int(model_result.get("model_turn_id")),
                )
""")
            projection = root / "engine/duplex/realtime_events.py"
            projection.write_text("""from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass
@dataclass(frozen=True, slots=True, kw_only=True)
class FunctionCallArgumentsDone:
    response_id: str
    item_id: str
    output_index: int
    call_id: str
    arguments: str
    wire_type = "response.function_call_arguments.done"
def _function_call_done_events(state: RealtimeProjectionState, event: dict[str, object]) -> list[DuplexEvent]:
    output_index = 2
    response_id, item_id, call_id, arguments = (event["response_id"], "item", event["call_id"], "{}")
    return [
        FunctionCallArgumentsDone(
            response_id=response_id, item_id=item_id, output_index=output_index, call_id=call_id, arguments=arguments
        ),
    ]
""")
            apply_tool_trace(root)
            first = (channel.read_text(), projection.read_text())
            apply_tool_trace(root)
            self.assertEqual(first, (channel.read_text(), projection.read_text()))
            ns = {"coerce_int": int}
            exec(compile(first[0], str(channel), "exec"), ns)
            pn = {"__name__": __name__}
            exec(compile(first[1], str(projection), "exec"), pn)
            instance = ns["Channel"]()
            emitted = []
            instance.session = SimpleNamespace(capabilities=SimpleNamespace(supports_input_processing_ack=True))
            instance._out = SimpleNamespace(emit=emitted.append)
            a = {"data_plane_request_id": "private-a", "model_turn_id": 1,
                 "stage_metrics": {"1": {"omni_observed_first_ms": 12}}}
            b = {"data_plane_request_id": "private-b", "model_turn_id": 2,
                 "stage_metrics": {"1": {"omni_observed_first_ms": 40}}}
            asyncio.run(instance.standalone(a, {"call_id": "a"}, "response-a", 1))
            asyncio.run(instance.spoken(b, {"call_id": "b"}, "response-b"))
            asyncio.run(instance.standalone({}, {"call_id": "c"}, "response-c", None))
            asyncio.run(instance.standalone({"omniduplex_input_item_id":"voice-2"},
                                            {"call_id":"only"}, "response-only", None))
            only, = pn["_function_call_done_events"](None, emitted[3])
            self.assertEqual(only.metadata, {"vllm_omni":{"omniduplex_input_item_id":"voice-2"}})
            for source, event in zip((a, b), emitted[:2]):
                projected, = pn["_function_call_done_events"](None, event)
                self.assertEqual(projected.output_index, 2)
                self.assertEqual(projected.wire_type, "response.function_call_arguments.done")
                self.assertEqual(projected.metadata, {"vllm_omni": {
                    "omniduplex_request_trace": request_trace_snapshot(source)}})
                self.assertNotIn(source["data_plane_request_id"], repr(projected.metadata))
            self.assertNotEqual(emitted[0]["vllm_omni"], emitted[1]["vllm_omni"])
            self.assertNotIn("vllm_omni", emitted[2])
            legacy, = pn["_function_call_done_events"](None, emitted[2])
            self.assertIs(type(legacy), pn["FunctionCallArgumentsDone"])

            projection.write_text("unexpected upstream")
            with self.assertRaisesRegex(RuntimeError, "Unexpected native tool trace source"):
                apply_tool_trace(root)
            self.assertEqual(channel.read_text(), first[0])
