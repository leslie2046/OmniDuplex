"""Install the private semantic interrupt mailbox binding on the pinned Head."""
from omniduplex_native.patch_streaming_asr import edit

RUNNER = "vllm_omni.engine.duplex.session.runner"
SESSION = "vllm_omni.engine.duplex.session.engine_session"
EDITS = [
    ("                self._maybe_release_listen_only_turn()\n",
     """                self._maybe_release_listen_only_turn()
                if self._semantic_interrupt.text.pending is not None:
                    await self._semantic_interrupt.text.release()
"""),
    ("            previous_user_items = session.unanswered_user_items()\n",
     """            if command.item.get("role") == "user" and (prior := self._semantic_interrupt.response_id()):
                session.reserve_history_item(f"item_{prior}")
            previous_user_items = session.unanswered_user_items()
"""),
    ('            response_payload = event.get("response")\n',
     """            if (self._semantic_interrupt.text.pending is not None or self._semantic_interrupt.response_id()):
                if await self._semantic_interrupt.text.accept(event):
                    return
            response_payload = event.get("response")
"""),
    ("        self.memory = SessionMemoryRuntime(self.ctx, post=self._post_memory_event, wake=self._wake_memory)\n",
     """        self.memory = SessionMemoryRuntime(self.ctx, post=self._post_memory_event, wake=self._wake_memory)
        from omniduplex_native.semantic_interrupt_runner import RunnerSemanticInterrupt
        self._semantic_interrupt = RunnerSemanticInterrupt(self, helpers, self._post_memory_event)
"""),
    ("        if self.memory.on_output(request_id, output, finished=context.segment_finished):\n",
     """        if self._semantic_interrupt.offer_output(
            request_id, stage_id=stage_id, fence=context.identity.fence,
            finished=context.segment_finished, output=output,
        ):
            return True
        if self.memory.on_output(request_id, output, finished=context.segment_finished):
"""),
    ("        if self.memory.on_error(request_id, exc):\n",
     """        if self._semantic_interrupt.offer_error(request_id):
            return
        if self.memory.on_error(request_id, exc):
"""),
    ("    async def _on_internal(self, item: _Internal) -> None:\n",
     """    async def _on_internal(self, item: _Internal) -> None:
        if item.kind == "semantic_text_verdict":
            await self._semantic_interrupt.text.decide(**item.payload)
            return
        if item.kind == "semantic_early_stop_verdict":
            await self._semantic_interrupt.early_stop(item.payload["evidence"])
            return
        if item.kind == "semantic_interrupt_verdict":
            await self._semantic_interrupt.coord.result(item.payload["result"])
            return
"""),
    ("        self.out.emit_events(events)\n",
     """        self._semantic_interrupt.note_events(events)
        self.out.emit_events(events)
"""),
    ("        # Pure silence with nothing buffered: drop and keep listening.\n",
     """        if self._semantic_interrupt.commit(
            event, input_id=realtime_item_id, create_response=should_create_response,
        ):
            return
        # Pure silence with nothing buffered: drop and keep listening.
"""),
    ("        elif isinstance(command, UpdateSession):\n            await self.control.on_session_update(dict(command.patch), realtime_event_id=command.event_id)\n",
     """        elif isinstance(command, UpdateSession):
            from omniduplex_native.patch_console_output_modes import apply_output_only
            payload = dict(command.patch)
            if not apply_output_only(self, payload, event_id=command.event_id):
                self._semantic_interrupt.invalidate()
                await self.control.on_session_update(payload, realtime_event_id=command.event_id)
"""),
    ("    def _on_clear_input(self) -> None:\n",
     """    def _on_clear_input(self) -> None:
        self._semantic_interrupt.invalidate()
"""),
    ("        if new_epoch != old_epoch:\n            self.run.pending_interruptions = 0\n",
     """        if new_epoch != old_epoch:
            self._semantic_interrupt.reset_early()
            self.run.pending_interruptions = 0
"""),
    ("""        model_state.audio_buffer.clear_force_listen()
        session.reset_overlap_speech()
        cancel_reason = str(decision.get("cancel_reason") or "barge_in")
""",
     """        preserve_live_input = decision.get("preserve_live_input") is True
        if not preserve_live_input:
            model_state.audio_buffer.clear_force_listen()
            session.reset_overlap_speech()
        cancel_reason = str(decision.get("cancel_reason") or "barge_in")
"""),
    ("""        model_state.input_since_commit = False
        model_state.speech_since_commit = False
        had_append = await self.tasks.cancel_append_tasks()
""",
     """        if not preserve_live_input:
            model_state.input_since_commit = False
            model_state.speech_since_commit = False
        had_append = await self.tasks.cancel_append_tasks()
"""),
    ("        # A client cancel seals ``truncated_cancel``; other epoch advances interrupt.\n",
     """        self._semantic_interrupt.invalidate()
        # A client cancel seals ``truncated_cancel``; other epoch advances interrupt.
"""),
    ("        first_close = not self.run.closing\n",
     """        first_close = not self.run.closing
        task = self._semantic_interrupt.invalidate(restore=False)
        if task is not None and not task.done():
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
"""),
]
ACK_EDITS = [
    ("        realtime_tools = _copy_list(extra_body.get(\"realtime_tools\"))\n",
     """        from omniduplex_native.semantic_interrupt_runner import FIELD, RUNTIME
        from omniduplex_native.semantic_interrupt_text import TEXT_POLICY
        if TEXT_POLICY in self.runtime_config:
            payload["text_overlap_policy"] = self.runtime_config[TEXT_POLICY]
        if self.runtime_config.get(RUNTIME) is True:
            payload[FIELD] = True
        realtime_tools = _copy_list(extra_body.get("realtime_tools"))
"""),
]


def patch():
    edit(RUNNER, EDITS)
    edit(SESSION, ACK_EDITS)


if __name__ == "__main__":
    patch()
