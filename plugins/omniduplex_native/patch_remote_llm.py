"""Guarded native runtime hooks for the opt-in API LLM profile."""
import importlib.util
from pathlib import Path

EDITS = {
    "vllm_omni.engine.stage_runtime": [
        (
            '        if plan.launch_mode == "remote":\n            return self._initialize_remote_replica(plan, stage_init_timeout)',
            '        from omniduplex_native.remote_llm import enabled as api_llm_enabled\n'
            '        if api_llm_enabled() and plan.metadata.stage_id == 2:\n'
            '            from omniduplex_native.api_stage import ApiStageClient\n'
            '            if plan.launch_mode != "remote":\n'
            '                raise RuntimeError("API LLM requires the frontend-only stages profile")\n'
            '            return ApiStageClient(plan)\n'
            '        if plan.launch_mode == "remote":\n'
            '            return self._initialize_remote_replica(plan, stage_init_timeout)'
        ),
        (
            '                output_processor = build_llm_stage_output_processor(\n                    plan,\n                    stage_vllm_config,\n                    log_stats=self._log_stats,\n                )',
            '                from omniduplex_native.remote_llm import enabled as api_llm_enabled\n'
            '                if api_llm_enabled() and plan.stage_id == 2:\n'
            '                    from omniduplex_native.api_stage import ApiOutputProcessor\n'
            '                    output_processor = ApiOutputProcessor(replica_clients[0])\n'
            '                else:\n'
            '                    output_processor = build_llm_stage_output_processor(\n'
            '                        plan, stage_vllm_config, log_stats=self._log_stats,\n'
            '                    )'
        ),
        (
            '            all_stage_ids.append(stage_id)\n            stage_replica_counts[stage_id] = len(plan.replicas)',
            '            from omniduplex_native.remote_llm import enabled as api_llm_enabled\n'
            '            if api_llm_enabled() and stage_id == 2:\n'
            '                continue\n'
            '            all_stage_ids.append(stage_id)\n'
            '            stage_replica_counts[stage_id] = len(plan.replicas)'
        ),
        (
            '            if not plan.replicas:\n                continue\n            template = plan.replicas[0]\n            stage_id = int(plan.stage_id)',
            '            from omniduplex_native.remote_llm import enabled as api_llm_enabled\n'
            '            if not plan.replicas or (api_llm_enabled() and plan.stage_id == 2):\n'
            '                continue\n'
            '            template = plan.replicas[0]\n'
            '            stage_id = int(plan.stage_id)'
        ),
    ],
    "vllm_omni.engine.stage_pool": [
        (
            '        self._hub = hub\n\n    def attach_load_balancer',
            '        self._hub = None if getattr(self.stage_client, "is_remote_api", False) else hub\n\n'
            '    def attach_load_balancer'
        ),
    ],
    "vllm_omni.engine.stage_engine_startup": [
        (
            '        stage_id: int = stage_id_raw\n\n        incoming_replica_id',
            '        stage_id: int = stage_id_raw\n'
            '        from omniduplex_native.remote_llm import enabled as api_llm_enabled\n'
            '        if api_llm_enabled() and stage_id == 2:\n'
            '            reg_socket.send_multipart([identity, msgspec.msgpack.encode(\n'
            '                {"error": "API LLM stage has no native worker"})])\n'
            '            return None\n\n'
            '        incoming_replica_id'
        ),
    ],
}


def apply_edits(source, edits):
    for old, new in edits:
        if new in source:
            continue
        if source.count(old) != 1:
            raise RuntimeError("Unsupported native API stage hook: " + old[:80])
        source = source.replace(old, new)
    return source


def patch():
    for module, edits in EDITS.items():
        path = Path(importlib.util.find_spec(module).origin)
        source = apply_edits(path.read_text(), edits)
        compile(source, str(path), "exec")
        path.write_text(source)


if __name__ == "__main__":
    patch()
