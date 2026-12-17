"""Adapt the native StagePool contract to a server-owned HTTP text stage."""
import asyncio
import hashlib
import json
import os
from types import SimpleNamespace
from vllm.outputs import CompletionOutput, RequestOutput
from vllm.v1.engine import FinishReason
from vllm.v1.engine.output_processor import OutputProcessorOutput
from vllm_omni.engine import OmniEngineCoreOutput, OmniEngineCoreOutputs
from omniduplex_native.api_profile import REQUEST_KEY, TIMEOUT_ENV
from omniduplex_native.api_stage_client import ApiStageClient
from omniduplex_native.api_worker import SOCKET_PATH, WorkerEndpoint, stream_worker


class ApiRawOutput(OmniEngineCoreOutput):
    # In-process only: never sent through EngineCore ZMQ or tokenizer.
    api_event: object = None


def native_output(rid, event, *, aborted=False):
    data = event.output
    final = aborted or data.finish_reason is not None
    reason = "abort" if aborted else data.finish_reason
    completion = CompletionOutput(index=0, text=data.text, token_ids=[],
                                  cumulative_logprob=None, logprobs=None,
                                  finish_reason=reason, stop_reason=None)
    completion.cumulative_text = data.text
    completion.api_usage = (data.prompt_tokens, data.completion_tokens)
    completion.api_reasoning_observed = data.reasoning_observed if final and not aborted else None
    completion.api_request_completed = not aborted and data.finish_reason in ("stop", "length", "tool_calls")
    assistant = {"content": data.text}
    if data.reasoning_content is not None:
        assistant["reasoning_content"] = data.reasoning_content
    if data.provider_blocks is not None:
        assistant["provider_blocks"] = data.provider_blocks
    completion.api_tool_calls = [] if aborted else [
        {"call_id": "call_" + hashlib.sha256(f"{rid}:{i}".encode()).hexdigest()[:24],
         "name": call["name"], "arguments": call["arguments"],
         "api_context": json.dumps({"id": call["id"], "assistant": assistant,
                                    **({"extra_content": call["extra_content"]} if "extra_content" in call else {})},
                                   ensure_ascii=False)}
        for i, call in enumerate(data.tool_calls)]
    return RequestOutput(request_id=rid, prompt=None, prompt_token_ids=None,
                         prompt_logprobs=None, outputs=[completion], finished=final)


class _StageMetadata:
    def __init__(self, plan):
        metadata = plan.metadata
        for name in ("stage_id", "replica_id", "stage_type", "model_stage",
                     "final_output", "final_output_type", "default_sampling_params",
                     "prompt_transform_func", "prompt_expand_func", "requires_multimodal_data",
                     "custom_process_input_func", "engine_input_source", "is_comprehension",
                     "mrv2_unsupported_sampling_params", "async_chunk_prewarm_payload_func"):
            setattr(self, name, getattr(metadata, name, None))
        self.replica_id = plan.replica_id
        self.vllm_config = plan.stage_vllm_config
        self.client_addresses = {}

    def set_engine_outputs(self, engine_outputs):
        pass

    def get_payload_sender_info(self):
        return None

    def get_kv_sender_info(self, **kwargs):
        return None

    async def collective_rpc_async(self, method, timeout=None, args=(), kwargs=None):
        return {"supported": False, "error": "API stage does not own a local engine"}


class CommittedASRStage(_StageMetadata):
    """Stage 0 is consumed at session commit, before native request scheduling.

    Keep the pool index and metadata for the Judge. No local EngineCore or
    generated tokens. Cancellation belongs to recognize_current_turn.
    """
    def __init__(self, plan):
        super().__init__(plan)
        self.outputs_queue = asyncio.Queue()
        self._closed = False

    async def add_request_async(self, request):
        raise ValueError("API ASR must be resolved before native dispatch")

    async def append_text_async(self, update):
        raise ValueError("API ASR only accepts committed audio")

    async def get_output_async(self):
        # The pool's output pump is cancelled by the orchestrator on shutdown.
        return await self.outputs_queue.get()

    async def abort_requests_async(self, request_ids):
        return None

    def check_health(self):
        if self._closed:
            raise RuntimeError("ASR stage closed")
        from omniduplex_native.api_asr_worker import check_worker
        check_worker()

    def shutdown(self):
        self._closed = True


class NativeApiStageClient(_StageMetadata):
    """Connect the native pool to the separately managed API worker."""
    def __init__(self, plan):
        super().__init__(plan)
        endpoint = WorkerEndpoint(SOCKET_PATH, float(os.environ[TIMEOUT_ENV]))
        self._transport = ApiStageClient(endpoint, stream=stream_worker)
        self.outputs_queue = self._transport.outputs_queue

    async def add_request_async(self, request):
        info = getattr(request, "additional_information", None)
        entry = getattr(info, "entries", {}).get(REQUEST_KEY)
        raw = getattr(entry, "scalar_data", None)
        if not isinstance(raw, str):
            raise ValueError("API LLM requires a native committed chat prompt")
        data = json.loads(raw)
        params = request.sampling_params
        if params is None or getattr(params, "n", 1) != 1:
            raise ValueError("API LLM requires single-choice sampling")
        sampling = {k: getattr(params, k, None) for k in (
            "temperature", "top_p", "max_tokens", "presence_penalty", "frequency_penalty")}
        await self._transport.add_request_async(request.request_id, data["messages"],
                                                tools=data["tools"], sampling=sampling, route=data.get("route"))

    async def get_output_async(self):
        event = await self._transport.get_output_async()
        reason = None
        if event.error is not None:
            reason = FinishReason.ERROR
        elif event.output.finish_reason is not None:
            reason = FinishReason.LENGTH if event.output.finish_reason == "length" else FinishReason.STOP
        raw = ApiRawOutput(request_id=event.request_id, new_token_ids=[],
                           finish_reason=reason, stop_reason=event.error, api_event=event)
        return OmniEngineCoreOutputs(outputs=[raw])

    async def abort_requests_async(self, request_ids):
        await self._transport.abort_requests_async(request_ids)

    async def append_text_async(self, update):
        await self._transport.append_text_async(update)

    def check_health(self):
        self._transport.check_health()

    def shutdown(self):
        self._transport.shutdown()


class ApiOutputProcessor:
    """Use actual provider text directly, not synthetic token IDs."""
    tokenizer = None

    def __init__(self):
        self.request_states = {}

    def add_request(self, request, prompt=None, parent_req=None, request_index=0, queue=None):
        if parent_req is not None or request.request_id in self.request_states:
            raise ValueError("API LLM does not support parallel samples or resumable updates")
        self.request_states[request.request_id] = SimpleNamespace(
            external_req_id=request.external_req_id or request.request_id, parent_req=None, last=None)

    def remove_request(self, request_id):
        self.request_states.pop(request_id, None)

    def process_outputs(self, engine_core_outputs, engine_core_timestamp=None, iteration_stats=None, weight_version=None):
        results = []
        for raw in engine_core_outputs:
            state = self.request_states.get(raw.request_id)
            if state is None:
                continue
            event = raw.api_event
            if event.error is not None:
                self.remove_request(raw.request_id)
                continue  # Native raw ERROR path handles the request failure.
            state.last = event
            output = native_output(state.external_req_id, event)
            results.append(output)
            if output.finished:
                self.remove_request(raw.request_id)
        return OutputProcessorOutput(request_outputs=results, reqs_to_abort=[])

    def _ids(self, ids, internal):
        return [rid for rid, state in self.request_states.items()
                if rid in ids or (not internal and state.external_req_id in ids)]

    def abort_requests_collecting_outputs(self, request_ids, *, internal, commit_state=True):
        ids = self._ids(request_ids, internal)
        outputs = [native_output(self.request_states[rid].external_req_id,
                                 self.request_states[rid].last, aborted=True)
                   for rid in ids if self.request_states[rid].last is not None]
        if commit_state:
            for rid in ids:
                self.remove_request(rid)
        return ids, outputs

    def commit_aborted_request_state(self, request_ids, *, internal):
        for rid in self._ids(request_ids, internal):
            self.remove_request(rid)

    def abort_requests(self, request_ids, *, internal):
        ids = self._ids(request_ids, internal)
        self.commit_aborted_request_state(request_ids, internal=internal)
        return ids

    def update_scheduler_stats(self, stats):
        pass
