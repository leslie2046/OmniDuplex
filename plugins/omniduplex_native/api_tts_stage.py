"""Attach API PCM as the final native audio stage."""

import json

import numpy as np
from vllm.v1.engine import FinishReason
from vllm_omni.outputs import OmniRequestOutput

from omniduplex_native.api_native_stage import ApiOutputProcessor, NativeApiStageClient
from omniduplex_native.api_tts_profile import RATE, REQUEST_KEY, SpeechUpdate
from omniduplex_native.api_tts_transport import TTSStageTransport


class NativeTTSStageClient(NativeApiStageClient):
    def __init__(self, plan):
        self._configure_metadata(plan)
        self._set_transport(TTSStageTransport())

    async def add_request_async(self, request):
        info = getattr(request, "additional_information", None)
        entry = getattr(info, "entries", {}).get(REQUEST_KEY)
        raw = getattr(entry, "scalar_data", None)
        if not isinstance(raw, str):
            raise ValueError("API TTS requires a native speech prompt")
        data = json.loads(raw)
        update = SpeechUpdate(request.request_id, data["text"], data["final"], data.get("parameters"), data.get("route"))
        await self._transport.add_request_async(request.request_id, data["session"], update)

    async def get_output_async(self):
        event = await self._transport.get_output_async()
        reason = FinishReason.ERROR if event.error else FinishReason.STOP if event.output.finish_reason else None
        return self._pack(event, reason, provider_stage="tts")

    async def collective_rpc_async(self, method, timeout=None, args=(), kwargs=None):
        return {"supported": False, "error": "API TTS does not own a local engine"}


class TTSOutputProcessor(ApiOutputProcessor):
    @staticmethod
    def materialize(request_id, event):
        data = event.output
        payload = {}
        if data.pcm:
            payload = {"audio": np.frombuffer(data.pcm, dtype="<i2").astype(np.float32) / 32768.0,
                       "sr": RATE}
        if data.finish_reason is not None:
            from omniduplex_native.tts_performance import sanitize
            diagnostic = sanitize(data.timings)
            if diagnostic:
                payload["_omni_api_tts_performance"] = diagnostic
        return OmniRequestOutput(request_id=request_id, finished=data.finish_reason is not None,
                                 final_output_type="audio", _multimodal_output=payload)

    def abort_requests_collecting_outputs(self, request_ids, *, internal, commit_state=True):
        ids = self._ids(request_ids, internal)
        if commit_state:
            for request_id in ids:
                self.remove_request(request_id)
        return ids, []
