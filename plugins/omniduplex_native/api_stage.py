"""Native StagePool client for a head-owned, CPU-only API LLM stage."""
import asyncio
from collections import OrderedDict
import logging
import time
from types import SimpleNamespace

from vllm.outputs import CompletionOutput, RequestOutput
from vllm.v1.engine import FinishReason
from vllm_omni.engine import OmniEngineCoreOutput, OmniEngineCoreOutputs
from vllm_omni.engine.stage_client import StageClientBase

from omniduplex_native.remote_llm import ApiConfig, RemoteLLMError, enabled, request_payload, stream_chat

logger = logging.getLogger(__name__)


def is_api_stage(stage_id):
    return enabled() and stage_id == 2


class ApiEngineOutput(OmniEngineCoreOutput):
    api_text: str = ""
    api_calls: list | None = None
    api_usage: dict | None = None
    api_generation: int = 0


class ApiStageClient(StageClientBase):
    is_remote_api = True

    def __init__(self, plan, config=None):
        if plan.replica_id != 0 or plan.num_replicas != 1 or plan.metadata.model_stage != "llm":
            raise ValueError("Remote API mode requires exactly one LLM replica")
        metadata = plan.metadata
        for key in ("stage_id", "stage_type", "model_stage", "is_comprehension",
                    "requires_multimodal_data", "engine_input_source", "final_output",
                    "final_output_type", "default_sampling_params", "prompt_transform_func",
                    "prompt_expand_func", "custom_process_input_func"):
            setattr(self, key, getattr(metadata, key))
        self.replica_id = 0
        self.mrv2_unsupported_sampling_params = tuple(getattr(metadata, "mrv2_unsupported_sampling_params", ()))
        self.async_chunk_prewarm_payload_func = None
        self.vllm_config = plan.stage_vllm_config
        self.config = config or ApiConfig.from_env()
        self.client_addresses = {}
        self.engine_outputs = None
        self.closed = False
        self.loop = None
        self.outputs = asyncio.Queue(maxsize=64)
        self.tasks = {}
        self.generations = {}
        self.counter = 0
        logger.info("Remote API LLM stage attached stage=%s replica=0", self.stage_id)

    def check_health(self):
        if self.closed:
            raise RuntimeError("Remote API LLM stage is closed")
        # Local liveness only, not an upstream-provider probe.

    def shutdown(self, timeout=None):
        self.closed = True
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._cancel_all)

    def _cancel_all(self):
        self.generations.clear()
        for task in tuple(self.tasks.values()):
            task.cancel()

    async def add_request_async(self, request):
        self.check_health()
        rid = request.request_id
        if rid in self.generations:
            raise RemoteLLMError("Duplicate active API stage request")
        self.loop = asyncio.get_running_loop()
        self.counter += 1
        generation = self.counter
        self.generations[rid] = generation
        task = asyncio.create_task(self._run(request, generation), name="remote-llm")
        self.tasks[rid] = task
        task.add_done_callback(lambda finished: self._forget_task(rid, finished))

    def _forget_task(self, rid, task):
        if self.tasks.get(rid) is task:
            self.tasks.pop(rid, None)

    async def _run(self, request, generation):
        rid = request.request_id
        try:
            payload = request_payload(request)
            async for event in stream_chat(self.config, payload, request.sampling_params, rid):
                if self.generations.get(rid) != generation:
                    return
                reason = (None if event.finish is None else
                          FinishReason.LENGTH if event.finish == "length" else FinishReason.STOP)
                await self.outputs.put(ApiEngineOutput(
                    request_id=rid, new_token_ids=[], finish_reason=reason,
                    api_text=event.text, api_calls=event.calls if reason is not None else None,
                    api_usage=event.usage, api_generation=generation, is_segment_finished=False))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            safe = str(exc) if isinstance(exc, RemoteLLMError) else "Remote LLM stage request failed"
            logger.warning("Remote LLM stage failed: %s", type(exc).__name__)
            if self.generations.get(rid) == generation:
                await self.outputs.put(ApiEngineOutput(request_id=rid, new_token_ids=[],
                    finish_reason=FinishReason.ERROR, stop_reason=safe, api_generation=generation,
                    is_segment_finished=False))

    def is_current(self, output):
        return self.generations.get(output.request_id) == output.api_generation

    def retire(self, output):
        if self.is_current(output):
            self.generations.pop(output.request_id, None)

    async def get_output_async(self):
        while True:
            self.check_health()
            output = await self.outputs.get()
            if self.is_current(output):
                return OmniEngineCoreOutputs(outputs=[output], timestamp=time.monotonic(),
                    finished_requests={output.request_id} if output.finish_reason is not None else None)

    async def abort_requests_async(self, request_ids):
        cancelled = []
        for rid in request_ids:
            self.generations.pop(rid, None)
            task = self.tasks.pop(rid, None)
            if task is not None:
                task.cancel()
                cancelled.append(task)
        if cancelled:
            await asyncio.gather(*cancelled, return_exceptions=True)

    async def append_text_async(self, update):
        raise RemoteLLMError("API LLM only supports committed turns")

    async def collective_rpc_async(self, method, timeout=None, args=(), kwargs=None):
        if method in {"omni_release_request_resources", "omni_release_session_window"}:
            return None
        return {"supported": False, "error": "Control RPC is not supported by API LLM"}

    def set_engine_outputs(self, engine_outputs):
        self.engine_outputs = engine_outputs

    def get_payload_sender_info(self):
        return None

    def get_kv_sender_info(self, **kwargs):
        return None


class ApiOutputProcessor:
    """Native processor interface without local detokenization or fabricated IDs."""
    tokenizer = None

    def __init__(self, client):
        self.client = client
        self.request_states = {}
        self.native_usage = OrderedDict()

    def add_request(self, request, prompt, parent_req=None, request_index=0, queue=None):
        if parent_req is not None or queue is not None or request.request_id in self.request_states:
            raise RemoteLLMError("Unsupported API stage request mode")
        self.request_states[request.request_id] = SimpleNamespace(
            external_req_id=getattr(request, "external_req_id", None) or request.request_id,
            text="", parent_req=None)

    def remove_request(self, request_id):
        self.request_states.pop(request_id, None)

    @staticmethod
    def _output(rid, text, finish=None, calls=None, usage=None):
        item = CompletionOutput(index=0, text=text, token_ids=[], cumulative_logprob=None,
                                logprobs=None, finish_reason=finish)
        item.api_tool_calls = calls
        item.api_usage = usage
        item.api_text_output = True
        return RequestOutput(request_id=rid, prompt=None, prompt_token_ids=None,
                             prompt_logprobs=None, outputs=[item], finished=finish is not None)

    def process_outputs(self, engine_core_outputs, engine_core_timestamp=None,
                        iteration_stats=None, weight_version=None):
        processed = []
        for output in engine_core_outputs:
            if not isinstance(output, ApiEngineOutput):
                raise TypeError("Unexpected raw output for API LLM")
            if not self.client.is_current(output):
                continue
            state = self.request_states.get(output.request_id)
            reason = output.finish_reason
            if state is None or reason == FinishReason.ERROR:
                self.remove_request(output.request_id)
                self.client.retire(output)
                continue
            state.text = output.api_text
            finish = None if reason is None else "length" if reason == FinishReason.LENGTH else "stop"
            processed.append(self._output(state.external_req_id, state.text, finish,
                                          output.api_calls, output.api_usage))
            if reason is not None:
                if output.api_usage and "completion_tokens" in output.api_usage:
                    self.native_usage[state.external_req_id] = {
                        "num_generation_tokens": output.api_usage["completion_tokens"]}
                    while len(self.native_usage) > 1024:
                        self.native_usage.popitem(last=False)
                self.remove_request(output.request_id)
                self.client.retire(output)
        return SimpleNamespace(request_outputs=processed, reqs_to_abort=[])

    def pop_native_text_metrics(self, request_id):
        return self.native_usage.pop(request_id, {})

    def _matching(self, ids, internal):
        wanted = set(ids)
        return [(rid, state) for rid, state in self.request_states.items()
                if (rid if internal else state.external_req_id) in wanted]

    def abort_requests_collecting_outputs(self, request_ids, *, internal, commit_state=True):
        matches = self._matching(request_ids, internal)
        outputs = [self._output(state.external_req_id, state.text, "abort") for _, state in matches]
        if commit_state:
            self.commit_aborted_request_state(request_ids, internal=internal)
        return [rid for rid, _ in matches], outputs

    def commit_aborted_request_state(self, request_ids, *, internal):
        for rid, state in self._matching(request_ids, internal):
            self.native_usage.pop(state.external_req_id, None)
            self.remove_request(rid)

    def abort_requests(self, request_ids, *, internal):
        ids, _ = self.abort_requests_collecting_outputs(request_ids, internal=internal)
        return ids

    def update_scheduler_stats(self, scheduler_stats):
        pass
