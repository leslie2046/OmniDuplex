"""Add explicit request-scoped metrics to the existing native metadata.

Keep the upstream response aggregate untouched for older WebUI clients.
"""
import ast
from importlib.util import find_spec
from pathlib import Path

RELATIVE = "engine/duplex/session/model_channel.py"
OLD = '        if response_request_metrics:\n            metadata["response_request_metrics"] = dict(response_request_metrics)'
PREVIOUS = '''        from omniduplex_native.request_trace import request_trace_snapshot
        request_trace = request_trace_snapshot(model_result)
        if request_trace is not None:
            metadata["omniduplex_request_trace"] = request_trace
''' + OLD
LAST = PREVIOUS.replace(OLD, '''        input_item_id = model_result.get("omniduplex_input_item_id")
        if isinstance(input_item_id, str) and 1 <= len(input_item_id) <= 256:
            metadata["omniduplex_input_item_id"] = input_item_id
''' + OLD)
NEW = LAST.replace(OLD, '''        private_stage_io = model_result.get("omniduplex_stage_io")
        if isinstance(private_stage_io, list) and private_stage_io:
            metadata["omniduplex_stage_io"] = private_stage_io[:5]
''' + OLD)


TOOL_EDITS = {
    "engine/duplex/session/model_channel.py": [
        ('''        await self._expose_function_call(
            function_call, response_id=response_id, model_turn_id=model_turn_id, request_id=data_plane_request_id
        )''',
         '''        from omniduplex_native.request_trace import tool_metadata
        await self._expose_function_call(
            function_call, response_id=response_id, model_turn_id=model_turn_id,
            request_id=data_plane_request_id, request_metadata=tool_metadata(model_result),
        )'''),
        ('''    async def _expose_function_call(
        self,
        function_call: Mapping[str, object],
        *,
        response_id: str | None = None,
        model_turn_id: int | None = None,
        request_id: str | None = None,
    ) -> None:''',
         '''    async def _expose_function_call(
        self,
        function_call: Mapping[str, object],
        *,
        response_id: str | None = None,
        model_turn_id: int | None = None,
        request_id: str | None = None,
        request_metadata: Mapping[str, object] | None = None,
    ) -> None:'''),
        ('''        if session.capabilities.supports_input_processing_ack and model_turn_id is not None:
            event["model_turn_id"] = model_turn_id
        self._out.emit(event)''',
         '''        if session.capabilities.supports_input_processing_ack and model_turn_id is not None:
            event["model_turn_id"] = model_turn_id
        if request_metadata:
            event["vllm_omni"] = dict(request_metadata)
        self._out.emit(event)'''),
        ('''                await self._expose_function_call(
                    function_call,
                    request_id=request_id,
                    response_id=speech_response_id if isinstance(speech_response_id, str) else None,
                    model_turn_id=coerce_int(model_result.get("model_turn_id")),
                )''',
         '''                from omniduplex_native.request_trace import tool_metadata
                await self._expose_function_call(
                    function_call,
                    request_id=request_id,
                    response_id=speech_response_id if isinstance(speech_response_id, str) else None,
                    model_turn_id=coerce_int(model_result.get("model_turn_id")),
                    request_metadata=tool_metadata(model_result),
                )'''),
    ],
    "engine/duplex/realtime_events.py": [
        ('''def _function_call_done_events(state: RealtimeProjectionState, event: dict[str, object]) -> list[DuplexEvent]:''',
         '''@dataclass(frozen=True, slots=True, kw_only=True)
class _RequestTracedFunctionCallDone(FunctionCallArgumentsDone):
    """Optional OmniDuplex request metadata; preserve the GA wire event type."""

    optional_wire_fields = frozenset({"metadata"})
    metadata: Mapping[str, object] | None = None


def _function_call_done_events(state: RealtimeProjectionState, event: dict[str, object]) -> list[DuplexEvent]:'''),
        ('''        FunctionCallArgumentsDone(
            response_id=response_id, item_id=item_id, output_index=output_index, call_id=call_id, arguments=arguments
        ),''',
         '''        (_RequestTracedFunctionCallDone(
            response_id=response_id, item_id=item_id, output_index=output_index, call_id=call_id, arguments=arguments,
            metadata={"vllm_omni": event["vllm_omni"]},
        ) if isinstance(event.get("vllm_omni"), Mapping) else
            FunctionCallArgumentsDone(response_id=response_id, item_id=item_id, output_index=output_index, call_id=call_id, arguments=arguments)),'''),
    ],
}

def apply_tool_trace(root):
    """Attach the originating model result's snapshot to the tool event itself.

    This covers a standalone tool response and calls inside a spoken response.
    No response-wide or last-request inference is used.
    """
    updated = {}
    for relative, pairs in TOOL_EDITS.items():
        path = root / relative
        source = path.read_text()
        for old, new in pairs:
            if source.count(new) == 1:
                continue
            if source.count(old) != 1:
                raise RuntimeError(f"Unexpected native tool trace source: {relative}: {old[:80]}")
            source = source.replace(old, new, 1)
        ast.parse(source, filename=str(path))
        updated[path] = source
    for path, source in updated.items():
        path.write_text(source)


def apply(root):
    path = root / RELATIVE
    source = path.read_text()
    if source.count(NEW) == 1:
        return
    original = LAST if source.count(LAST) == 1 else PREVIOUS if source.count(PREVIOUS) == 1 else OLD
    if source.count(original) != 1:
        raise RuntimeError("Unexpected native runtime metadata source for request trace correlation")
    source = source.replace(original, NEW, 1)
    ast.parse(source, filename=str(path))
    path.write_text(source)


if __name__ == "__main__":
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise SystemExit("vllm_omni not installed")
    root = Path(spec.origin).parent
    apply(root)
    apply_tool_trace(root)
    print("Native database trace metadata patch applied")
