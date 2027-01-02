"""One native LLM slot, two request-scoped transports. No extra GPU replica."""
import asyncio
from collections import ChainMap, deque
import json
from types import SimpleNamespace

from omniduplex_native.api_profile import REQUEST_KEY
from omniduplex_native.api_routes import ROUTE_INFO, LLM_THINKING_INFO, LLM_THINKING_CLAIM


def remote(request):
    entries = getattr(getattr(request, "additional_information", None), "entries", {})
    if REQUEST_KEY not in entries and ROUTE_INFO not in entries and LLM_THINKING_INFO not in entries:
        return False
    # Never submit an API placeholder to the GPU or allow an unbound API call.
    if REQUEST_KEY not in entries or ROUTE_INFO not in entries:
        raise ValueError("Incomplete API prompt")
    payload = json.loads(entries[REQUEST_KEY].scalar_data)
    route = json.loads(entries[ROUTE_INFO].scalar_data)
    thinking = json.loads(entries[LLM_THINKING_INFO].scalar_data) if LLM_THINKING_INFO in entries else {}
    if not route or payload.get("route") != route or payload.get(LLM_THINKING_CLAIM, {}) != thinking:
        raise ValueError("Inconsistent API prompt")
    return True


class SharedProcessor:
    """Keep native detokenization separate from provider text and usage."""
    def __init__(self, local, api):
        self.local, self.api = local, api

    def __getattr__(self, name):
        return getattr(self.local, name)

    @property
    def request_states(self):
        return ChainMap(self.api.request_states, self.local.request_states)

    def add_request(self, request, *args, **kwargs):
        target = self.api if remote(request) else self.local
        other = self.local if target is self.api else self.api
        if request.request_id in other.request_states:
            raise ValueError("Conflicting LLM request ID")
        return target.add_request(request, *args, **kwargs)

    def process_outputs(self, engine_core_outputs, *args, **kwargs):
        # Each poll returns a whole batch from just one transport.
        api = engine_core_outputs and hasattr(engine_core_outputs[0], "api_event")
        target = self.api if api else self.local
        return target.process_outputs(engine_core_outputs, *args, **kwargs)

    def remove_request(self, request_id):
        target = self.api if request_id in self.api.request_states else self.local
        return target.remove_request(request_id)

    def abort_requests_collecting_outputs(self, request_ids, *, internal, commit_state=True):
        ids, outputs = [], []
        for target, subset in self._groups(request_ids, internal):
            found, partial = target.abort_requests_collecting_outputs(
                subset, internal=internal, commit_state=commit_state)
            ids.extend(found)
            outputs.extend(partial)
        return ids, outputs

    def _groups(self, request_ids, internal):
        remote_ids = set(self.api.request_states)
        if not internal:
            remote_ids.update(s.external_req_id for s in self.api.request_states.values())
        ids = list(request_ids)
        for target in (self.local, self.api):
            subset = [rid for rid in ids if (rid in remote_ids) == (target is self.api)]
            if subset:
                yield target, subset

    def commit_aborted_request_state(self, request_ids, *, internal):
        for target, subset in self._groups(request_ids, internal):
            target.commit_aborted_request_state(subset, internal=internal)

    def abort_requests(self, request_ids, *, internal):
        return self.abort_requests_collecting_outputs(request_ids, internal=internal)[0]


class SharedClient:
    """Preserve local membership identity and multiplex two bounded reads."""
    def __init__(self, local, api):
        self.local, self.api = local, api
        self._reads = {}
        self._ready = deque()
        self._remote_ids = {}
        self._closed = False

    def __getattr__(self, name):
        return getattr(self.local, name)

    async def add_request_async(self, request):
        if self._closed:
            raise RuntimeError("Closed LLM slot")
        if not remote(request):
            return await self.local.add_request_async(request)
        rid = request.request_id
        if rid in self._remote_ids:
            raise ValueError("Duplicate API request")
        fence = self._remote_ids[rid] = object()
        try:
            await self.api.add_request_async(request)
        except BaseException:
            if self._remote_ids.get(rid) is fence:
                del self._remote_ids[rid]
            raise

    async def _read(self, client):
        batch = await client.get_output_async()
        # A completed read can wait behind a local batch while an ID is reused.
        fence = self._remote_ids.get(batch.outputs[0].request_id) if client is self.api else None
        return batch, fence

    async def get_output_async(self):
        # Keep outstanding reads across legacy poll timeouts. Never cancel the
        # losing reader: it may already have consumed the next audio turn.
        while not self._closed:
            if not self._ready:
                for index, client in enumerate((self.local, self.api)):
                    if index not in self._reads:
                        self._reads[index] = asyncio.create_task(self._read(client))
                await asyncio.wait(self._reads.values(), return_when=asyncio.FIRST_COMPLETED)
                for index, task in list(self._reads.items()):
                    if task.done():
                        del self._reads[index]
                        self._ready.append((index, task))
            index, task = self._ready.popleft()
            batch, fence = task.result()
            if index == 0:
                return batch
            # NativeApiStageClient produces one event per batch.
            item = batch.outputs[0]
            if fence is None or self._remote_ids.get(item.request_id) is not fence:
                continue
            if item.finish_reason is not None:
                del self._remote_ids[item.request_id]
            return batch
        raise asyncio.CancelledError

    async def abort_requests_async(self, request_ids):
        request_ids = list(request_ids)
        api = self._remote_ids.keys() & request_ids
        local = [rid for rid in request_ids if rid not in api]
        for rid in api:
            del self._remote_ids[rid]
        if api and local:
            # Dispatch both before waiting for either transport to drain.
            results = await asyncio.gather(
                self.api.abort_requests_async(list(api)),
                self.local.abort_requests_async(local),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result
        elif api:
            await self.api.abort_requests_async(list(api))
        elif local:
            await self.local.abort_requests_async(local)

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        for task in [*self._reads.values(), *(t for _, t in self._ready)]:
            if not task.done():
                loop = task.get_loop()
                if not loop.is_closed():
                    loop.call_soon_threadsafe(task.cancel)
            elif not task.cancelled():
                task.exception()
        self._remote_ids.clear()
        self.api.shutdown()
        self.local.shutdown()


class ClusterGPUClient:
    """In cluster mode the API client has a separate, pinned pool entry."""
    def __init__(self, local, api):
        self.local = local
        self.cluster_api = api

    def __getattr__(self, name):
        return getattr(self.local, name)

    async def add_request_async(self, request):
        if remote(request):
            raise ValueError("API LLM request cannot run on a GPU worker")
        return await self.local.add_request_async(request)


def wrap_client(client, metadata, config, replica_id):
    from omniduplex_native.api_native_stage import NativeApiStageClient
    plan = SimpleNamespace(metadata=metadata, replica_id=replica_id, stage_vllm_config=config)
    from omniduplex_native.cluster_config import enabled
    if enabled():
        plan.replica_id = 1
        return ClusterGPUClient(client, NativeApiStageClient(plan) if replica_id == 0 else None)
    return SharedClient(client, NativeApiStageClient(plan))
