"""Install bounded extension seams into the pinned vLLM-Omni runtime.

Only the configured API stage uses these hooks; other profiles are unchanged.
"""
from pathlib import Path
import importlib.util


def edit(module, edits):
    package, *relative = module.split(".")
    spec = importlib.util.find_spec(package)
    if spec is None or spec.origin is None:
        raise RuntimeError("Cannot locate " + module)
    path = Path(spec.origin).parent.joinpath(*relative).with_suffix(".py")
    source = path.read_text()
    for anchor, replacement in edits:
        if replacement in source:
            continue
        if source.count(anchor) != 1:
            raise RuntimeError("Unsupported API stage patch anchor in " + module + ": " + anchor[:80])
        source = source.replace(anchor, replacement)
    compile(source, str(path), "exec")
    path.write_text(source)


def patch():
    edit("vllm_omni.engine.duplex.session.model_channel", [
        ("""    call = _coerce_function_call(parsed)
    return call if call is not None else _INVALID_FUNCTION_CALL
""", """    call = _coerce_function_call(parsed)
    if call is not None and isinstance(parsed.get("api_context"), str):
        call["api_context"] = parsed["api_context"]
    return call if call is not None else _INVALID_FUNCTION_CALL
"""),
        ("""                history_len=len(session.history),
            )
        except Exception:
            # The call is already in the ledger""", """                history_len=len(session.history),
                **({"api_context": function_call["api_context"]} if "api_context" in function_call else {}),
            )
        except Exception:
            # The call is already in the ledger"""),
    ])
    edit("vllm_omni.engine.stage_runtime", [
        ("""            logger.info("[DistStageRuntime] Remote LLM replica attached stage=%d replica=%d", stage_id, replica_id)
            return client
""", """            from omniduplex_native.api_profile import shared
            if shared(stage_id):
                from omniduplex_native.shared_llm import wrap_client
                client = wrap_client(client, metadata, vllm_config, replica_id)
            logger.info("[DistStageRuntime] Remote LLM replica attached stage=%d replica=%d", stage_id, replica_id)
            return client
"""),
        ("""        if plan.launch_mode == "remote":
            return self._initialize_remote_replica(plan, stage_init_timeout)
""", """        from omniduplex_native.api_profile import enabled as api_stage_enabled
        from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
        if tts_stage_enabled(plan.metadata.stage_id):
            from omniduplex_native.api_tts_stage import NativeTTSStageClient
            return NativeTTSStageClient(plan)
        if api_stage_enabled(plan.metadata.stage_id):
            from omniduplex_native.api_native_stage import NativeApiStageClient
            return NativeApiStageClient(plan)
        if plan.launch_mode == "remote":
            return self._initialize_remote_replica(plan, stage_init_timeout)
"""),
        ("""                output_processor = build_llm_stage_output_processor(
                    plan,
                    stage_vllm_config,
                    log_stats=self._log_stats,
                )
""", """                from omniduplex_native.api_profile import enabled as api_stage_enabled
                from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
                if tts_stage_enabled(plan.stage_id):
                    from omniduplex_native.api_tts_stage import TTSOutputProcessor
                    output_processor = TTSOutputProcessor()
                elif api_stage_enabled(plan.stage_id):
                    from omniduplex_native.api_native_stage import ApiOutputProcessor
                    output_processor = ApiOutputProcessor()
                else:
                    output_processor = build_llm_stage_output_processor(
                        plan,
                        stage_vllm_config,
                        log_stats=self._log_stats,
                    )
                    from omniduplex_native.api_profile import shared
                    if shared(plan.stage_id):
                        from omniduplex_native.api_native_stage import ApiOutputProcessor
                        from omniduplex_native.shared_llm import SharedProcessor
                        output_processor = SharedProcessor(output_processor, ApiOutputProcessor())
"""),
        ("""            all_stage_ids.append(stage_id)
            stage_replica_counts[stage_id] = len(plan.replicas)
""", """            from omniduplex_native.api_profile import enabled as api_stage_enabled
            from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
            if api_stage_enabled(stage_id) or tts_stage_enabled(stage_id):
                continue
            all_stage_ids.append(stage_id)
            stage_replica_counts[stage_id] = len(plan.replicas)
"""),
        ("""        ctx = self._stage_remote_factory_contexts.get(stage_id)
""", """        from omniduplex_native.api_profile import enabled as api_stage_enabled
        from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
        if api_stage_enabled(stage_id) or tts_stage_enabled(stage_id):
            raise ValueError("API stage cannot attach a headless worker")
        ctx = self._stage_remote_factory_contexts.get(stage_id)
"""),
    ])
    edit("vllm_omni.engine.stage_pool", [
        ("""        self._hub = hub

    def attach_load_balancer""", """        # The in-process API replica has no Coordinator/ZMQ heartbeat.
        from omniduplex_native.api_profile import enabled as api_stage_enabled
        from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
        self._hub = None if api_stage_enabled(self.stage_id) or tts_stage_enabled(self.stage_id) else hub

    def attach_load_balancer"""),
    ])
    patch_tts_routing()


def patch_tts_routing():
    edit("vllm_omni.engine.duplex.session.manager", [
        ("""        context = DuplexStageRequestContext(
            request_id=request_id,
            session_id=session.session_id,
            fence=effective_fence,
            stage_id=stage_id,
            final_stage_id=self.stage_port.stage_count - 1 if final_stage_id is None else final_stage_id,
""", """        if final_stage_id is None:
            from omniduplex_native.api_tts_profile import final_stage
            final_stage_id = final_stage(session.runtime_config, self.stage_port.stage_count)
        context = DuplexStageRequestContext(
            request_id=request_id,
            session_id=session.session_id,
            fence=effective_fence,
            stage_id=stage_id,
            final_stage_id=final_stage_id,
"""),
    ])
    edit("vllm_omni.engine.orchestrator", [
        ("""            and (not self.async_chunk or not self._stage_receives_async_chunks(stage_id + 1))
""", """            and (not self.async_chunk or not self._stage_receives_async_chunks(self._next_stage_id(stage_id, req_state)))
"""),
        ("""    def _next_stage_already_submitted(self, stage_id: int, req_state: OrchestratorRequestState) -> bool:
        return (stage_id + 1) in req_state.stage_submit_ts
""", """    def _next_stage_id(self, stage_id: int, req_state: OrchestratorRequestState) -> int:
        from omniduplex_native.api_tts_profile import next_stage
        return next_stage(stage_id, req_state)

    def _next_stage_already_submitted(self, stage_id: int, req_state: OrchestratorRequestState) -> bool:
        return self._next_stage_id(stage_id, req_state) in req_state.stage_submit_ts
"""),
        ("""                stage_id=src_stage_id + 1,
                operation="inter-stage forward",
""", """                stage_id=self._next_stage_id(src_stage_id, req_state),
                operation="inter-stage forward",
"""),
        ("""        next_logical = src_stage_id + 1
        next_pool = self.stage_pools[next_logical]
""", """        next_logical = self._next_stage_id(src_stage_id, req_state)
        next_pool = self.stage_pools[next_logical]
"""),
    ])
    edit("vllm_omni.entrypoints.omni_base", [
        ("""        return get_final_stage_id_for_e2e(
            output_modalities,
            self.output_modalities,
            self._stage_meta_list,
        )
""", """        from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
        stages = self._stage_meta_list
        if tts_stage_enabled(len(stages) - 1):
            stages = stages[:-1]
        return get_final_stage_id_for_e2e(output_modalities, self.output_modalities, stages)
"""),
        ("""        requested_modalities = output_modalities or self.output_modalities
""", """        from omniduplex_native.api_tts_profile import enabled as tts_stage_enabled
        requested_modalities = output_modalities or self.output_modalities
"""),
        ("""            if getattr(stage, "final_output", False) and stage.final_output_type in requested_modalities
""", """            if (getattr(stage, "final_output", False) and stage.final_output_type in requested_modalities
                and not tts_stage_enabled(sid))
"""),
    ])


if __name__ == "__main__":
    patch()
