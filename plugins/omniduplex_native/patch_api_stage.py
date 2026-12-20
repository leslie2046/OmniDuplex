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


if __name__ == "__main__":
    patch()
