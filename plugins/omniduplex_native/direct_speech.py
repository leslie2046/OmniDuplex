"""Direct Cascade speech on the session runner's serialized command path."""
import asyncio
import re

from omniduplex_native.api_tts_profile import SpeechUpdate
from omniduplex_native.api_tts_routes import TTS_INFO

SIGNAL = "omniduplex.speech"


async def handle(runner, command):
    from vllm_omni.engine.duplex.session.helpers import response_in_progress

    session, plugin = runner.session, runner.plugin
    data = command.signal_payload
    key, text, final = (data.get(k) for k in ("request_id", "text", "final"))

    def reject(code):
        runner._emit_error(code, "Direct speech unavailable", event_id=command.event_id)

    if (plugin.plugin_id != "omniduplex_cascade" or runner.run.closing
            or not session.runtime_config.get("_speech_enabled")
            or "audio" not in session.config.resolved_modalities
            or session.config.playback_commit_policy != "ack_only"
            or not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key)
            or not isinstance(text, str) or len(text) > 2048 or type(final) is not bool):
        return reject("speech_unavailable")
    api = TTS_INFO in session.runtime_config
    if data.get("start") is True:
        if not text.strip() or not api and not final:
            return reject("speech_invalid")
        if (response_in_progress(session, runner.tasks) or runner.model_state.speech_since_commit
                or runner.model_state.committed_audio_payload is not None or session.unanswered_user_items()
                or plugin.has_pending_tool_followup(session.runtime_config)
                or session.runtime_config.get("cascade_batch")):
            return reject("speech_busy")
        stage = plugin.api_tts_stage if api else plugin.llm + 1
        if not api:
            # Normal LLM→Talker forwarding already uses this actual runtime
            # ModelConfig, not the deployment's OmniStageModelConfig. Reuse
            # the same Head StagePool object; do not load another tokenizer
            # config or put a model config (possibly with credentials) in
            # payloads. The pool's model config is fixed for this Head.
            try:
                pool = runner.stage_port.stage_pools[stage]
                config = pool.stage_vllm_config.model_config
            except (AttributeError, KeyError, IndexError):
                return reject("speech_unavailable")
            if (getattr(config, "skip_tokenizer_init", None) is not False
                    or getattr(getattr(config, "hf_config", None), "talker_config", None) is None):
                return reject("speech_unavailable")
            bound = plugin.talker_runtime_config
            if bound is not None and bound is not config:
                # Unexpected pool replacement must not let a pending request
                # render a prompt against a different model configuration.
                return reject("speech_unavailable")
            plugin.talker_runtime_config = config
        # Let the normal response scope own interruption and ACKs, without
        # reserving a conversation slot or consuming a pending user turn.
        if runner._apply_response_create_options({
            "conversation": "none", "metadata": {"source": "speech", "request_id": key},
        }):
            return reject("speech_busy")
        task = await runner._start_append({
            "type": SIGNAL, "speech_stage": stage, "text": text, "final": final,
        }, final=True, precreate_response=True)
        runner._direct_speech = (key, session.active_response_id, task, len(text), final)
        return

    active = getattr(runner, "_direct_speech", None)
    if (not api or not active or active[0] != key or active[4] or not active[1]
            or active[1] != session.active_response_id or active[3] + len(text) > 2048):
        return reject("speech_conflict")
    # The first send may still be registering the stage. Chain only updates
    # for this response. Never stall VAD or cancellation behind an upstream.
    async def forward():
        try:
            if not await asyncio.shield(active[2]):
                return False
            if runner.run.closing or session.active_response_id != active[1]:
                return False
            rid = session.active_request_id
            state = plugin.data_plane.requests.get(rid)
            if state is None or state.speech is None:
                reject("speech_update_failed")
                return False
            state.speech += text
            pool = runner.stage_port.stage_pools[plugin.api_tts_stage]
            await pool.append_text(SpeechUpdate(rid, text, final))
            if text and session.active_response_id == active[1]:
                plugin.observe_stage_append(rid, plugin.api_tts_stage, text)
            return True
        except Exception:
            if session.active_response_id == active[1] and not runner.run.closing:
                reject("speech_update_failed")
            return False

    task = asyncio.create_task(forward(), name="duplex-speech-append")
    runner._background_tasks.add(task)
    task.add_done_callback(runner._background_tasks.discard)
    runner._direct_speech = (key, active[1], task, active[3] + len(text), final)
