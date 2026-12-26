"""Install a guarded hook at the pinned native session submission boundary."""
import importlib.util
from pathlib import Path

EDITS = [
    (
        "            payload, remaining_input = self._ctx.plugin.split_transcription_input(payload)\n",
        """            # Only the server-owned buffer can supply an ASR result.
            if isinstance(payload, dict):
                payload = dict(payload)
                payload.pop("_streaming_asr_text", None)
                payload.pop("_api_asr_timing", None)
            streaming_text = None
            from omniduplex_native.streaming_asr import StreamingCommitBuffer
            buffer = self._ctx.model_state.audio_buffer
            if final and isinstance(buffer, StreamingCommitBuffer):
                streaming_text = await buffer.resolve(payload)
                if streaming_text:
                    payload["_streaming_asr_text"] = streaming_text
            if expected_epoch is not None and session.epoch != expected_epoch:
                return True, False
            payload, remaining_input = self._ctx.plugin.split_transcription_input(payload)
            # Resolve only the actual committed unit after native splitting.
            # ASR routing comes from the verified session, never input payload.
            from omniduplex_native.api_asr_routes import ASR_INFO
            asr_route = session.runtime_config.get(ASR_INFO)
            if final and asr_route and isinstance(payload, dict) and payload.get("audio"):
                if self._ctx.run.closing:
                    return True, False
                from omniduplex_native.asr_stream_binding import committed_recognition, forget_item
                from omniduplex_native.api_asr_observation import EMPTY_ASR_TURN, recognize_current_turn
                from omniduplex_native.provider_turn_failure import TurnFailure
                from time import perf_counter
                epoch = session.epoch
                generation = getattr(buffer, "managed_generation", None)
                def asr_is_current():
                    return (not self._ctx.run.closing and session.epoch == epoch
                            and session.runtime_config.get(ASR_INFO) == asr_route
                            and getattr(buffer, "managed_generation", None) == generation)
                asr_started = perf_counter()
                async def recognize_owned(route, audio):
                    return await committed_recognition(buffer, route, audio)
                try:
                    streaming_text = await recognize_current_turn(
                        recognize_owned, asr_route, payload, self._out.emit,
                        epoch=epoch, is_current=asr_is_current)
                except BaseException:
                    forget_item(buffer, payload.get("realtime_item_id"), discarded=True)
                    raise
                asr_finished = perf_counter()
                if streaming_text is None or not asr_is_current():
                    forget_item(buffer, payload.get("realtime_item_id"), discarded=True)
                    return True, False
                if streaming_text is EMPTY_ASR_TURN or isinstance(streaming_text, TurnFailure):
                    forget_item(buffer, payload.get("realtime_item_id"), discarded=True)
                    return True, streaming_text
                payload["_streaming_asr_text"] = streaming_text
                payload["_api_asr_timing"] = (asr_started, asr_finished)
"""
    ),
    (
        "        self._mark_accepted_append_request_start(payload)\n",
        """        if streaming_text and isinstance(payload, dict):
            from omniduplex_native.asr_stream_binding import forget_item
            item_id = payload.get("realtime_item_id")
            if isinstance(item_id, str) and session.update_input_transcript(
                item_id, streaming_text, audio_part=input_audio_part
            ):
                forget_item(buffer, item_id)
                self._out.emit({"type": "input.transcribed", "transcript": streaming_text,
                                "epoch": session.epoch, "realtime_item_id": item_id})
            else:
                forget_item(buffer, item_id, discarded=True)
        self._mark_accepted_append_request_start(payload)
"""
    ),
]

# AURA parity runs before this hook in Dockerfile.unified and inserts TTS
# fields between the original two statements. Keep both exact source shapes
# and insert before the whole block, so neither patch invalidates the other.
SESSION_FILE = "engine/duplex/session/engine_session.py"
SESSION_MODULE = "vllm_omni.engine.duplex.session.engine_session"
SESSION_ACK = """        # Ack the actual verified runtime route, never the client config.
        from omniduplex_native.local_asr_parameters import ACK as LOCAL_ASR_ACK, PARAMETERS as LOCAL_ASR_PARAMETERS
        if LOCAL_ASR_PARAMETERS in self.runtime_config:
            payload[LOCAL_ASR_ACK] = dict(self.runtime_config[LOCAL_ASR_PARAMETERS])
        from omniduplex_native.api_asr_routes import ASR_ACK_FIELD, bound_route
        asr_bound_route = bound_route(self.runtime_config)
        if asr_bound_route is not None:
            payload[ASR_ACK_FIELD] = asr_bound_route
        from omniduplex_native.api_tts_routes import TTS_ACK, bound_route as tts_route
        tts_bound_route = tts_route(self.runtime_config)
        if tts_bound_route is not None:
            payload[TTS_ACK] = tts_bound_route
        from omniduplex_native.api_profile import shared
        if shared():
            from omniduplex_native.api_routes import ROUTE_INFO
            import json as route_json
            route_value = self.runtime_config.get(ROUTE_INFO)
            payload["omniduplex_llm_bound_route"] = (
                route_json.loads(route_value)["route"] if route_value else "local"
            )
"""
LEGACY_SESSION_ACK = SESSION_ACK.replace(
    "import TTS_ACK, bound_route as tts_route", "import TTS_ACK, TTS_CATALOG, TTS_PARAMETERS, bound_route as tts_route",
).replace("        from omniduplex_native.api_profile import shared\n", """        tts_catalog = self.runtime_config.get(TTS_CATALOG)
        if tts_catalog is not None:
            payload["tts_config"] = {**tts_catalog, "values": self.runtime_config.get(TTS_PARAMETERS, {})}
        from omniduplex_native.api_profile import shared
""")


def session_ack_source(source):
    from omniduplex_native.patch_aura_parity import EDITS as parity_edits

    # Use the actual AURA patch contract, not a duplicated approximation.
    original, with_tts = parity_edits[SESSION_FILE][0]
    anchors = (original + "\n", with_tts + "\n")
    matches = [anchor for anchor in anchors if source.count(anchor) == 1]
    if len(matches) != 1 or sum(source.count(anchor) for anchor in anchors) != 1:
        raise RuntimeError("Unsupported native streaming ASR session ACK hook: " + SESSION_MODULE)
    anchor = matches[0]
    if source.count(LEGACY_SESSION_ACK) == 1 and source.count(LEGACY_SESSION_ACK + anchor) == 1:
        return source.replace(LEGACY_SESSION_ACK, SESSION_ACK, 1)
    if source.count(SESSION_ACK) == 1 and source.count(SESSION_ACK + anchor) == 1:
        return source
    if SESSION_ACK in source or "payload[ASR_ACK_FIELD]" in source:
        raise RuntimeError("Unexpected existing native ASR session ACK hook: " + SESSION_MODULE)
    return source.replace(anchor, SESSION_ACK + anchor, 1)


def module_path(module):
    # Locate the package without importing its GPU-heavy nested modules.
    package, *relative = module.split(".")
    spec = importlib.util.find_spec(package)
    if spec is None or not spec.origin:
        raise RuntimeError("Cannot locate native module: " + module)
    return Path(spec.origin).parent.joinpath(*relative).with_suffix(".py")


def edit(module, edits):
    path = module_path(module)
    source = path.read_text()
    for before, after in edits:
        if after in source:
            continue
        if source.count(before) != 1:
            raise RuntimeError("Unsupported native streaming ASR hook: " + module + ": " + before.strip()[:100])
        source = source.replace(before, after, 1)
    compile(source, str(path), "exec")
    path.write_text(source)


def patch():
    edit("vllm_omni.engine.duplex.session.model_channel", EDITS)
    from omniduplex_native.patch_empty_asr_turn import patch as patch_empty_asr_turn

    from omniduplex_native.patch_provider_turn_failure import patch as patch_provider_turn_failure

    patch_empty_asr_turn()
    patch_provider_turn_failure()
    path = module_path(SESSION_MODULE)
    source = session_ack_source(path.read_text())
    compile(source, str(path), "exec")
    path.write_text(source)


if __name__ == "__main__":
    patch()
