"""Pinned upstream hooks: report post-construction scheduler/admission values."""
import importlib.util
from pathlib import Path

HOOKS = {
 'vllm_omni.engine.stage_engine_core_proc': (
    '        _bind_first_audio_sink(self.model_executor, self.output_queue, self.scheduler)\n',
    '        from omniduplex_native.inference_capacity import report_loaded\n'
    '        report_loaded(getattr(self.scheduler, "max_num_running_reqs", None), "stage")\n'),
 'vllm_omni.engine.duplex_orchestrator': (
    '    def duplex_stage_names(self) -> list[str]:\n',
    '        from omniduplex_native.inference_capacity import report_loaded\n'
    '        report_loaded(min(admission_limit, duplex_session_config.max_sessions) if admission_limit is not None else duplex_session_config.max_sessions, "head")\n'
    '        from omniduplex_native.stage_capacity_contract import initialize_head_contract\n'
    '        initialize_head_contract(self.session_manager, self.stage_pools, frontend_count)\n\n'),
}


REPLACEMENTS = {
 'vllm_omni.engine.stage_engine_startup': (
    '            payload: dict[str, Any] = {\n                "stage_id": omni_stage_id,\n                "replica_id": wire_replica_id,\n                "stage_config": _serialize_stage_config(omni_stage_config),\n',
    '            from omniduplex_native.inference_capacity import add_registration_capacity\n'
    '            payload: dict[str, Any] = {\n                "stage_id": omni_stage_id,\n                "replica_id": wire_replica_id,\n                "stage_config": add_registration_capacity(_serialize_stage_config(omni_stage_config)),\n'),

 'vllm_omni.engine.stage_runtime': (
    '        return self._create_remote_replica_client(ctx, replica_id)\n\n    def _create_remote_replica_client(',
    '        from omniduplex_native.stage_capacity_contract import prepare_remote_capacity\n'
    '        from vllm_omni.engine.stage_engine_startup import _serialize_stage_config\n'
    '        registered = self._omni_master_server.get_stage_config(stage_id, replica_id=replica_id)\n'
    '        client_ctx, capacity_contract = prepare_remote_capacity(ctx, registered, replica_id, _serialize_stage_config)\n'
    '        client = self._create_remote_replica_client(client_ctx, replica_id)\n'
    '        if capacity_contract is not None:\n'
    '            client._od_capacity_contract = capacity_contract\n'
    '        return client\n\n    def _create_remote_replica_client('),
 'vllm_omni.engine.membership_controller': (
    '            pool.add_client(input_addr, client, replica_id=replica_id)\n',
    '            from omniduplex_native.stage_capacity_contract import commit_remote_capacity, report_remote_capacity_attached, rollback_remote_capacity\n'
    '            previous = commit_remote_capacity(pool, client)\n'
    '            try:\n'
    '                pool.add_client(input_addr, client, replica_id=replica_id)\n'
    '            except Exception:\n'
    '                rollback_remote_capacity(client, previous)\n'
    '                raise\n'
    '            report_remote_capacity_attached(client)\n'),
}


BUDGET_REPLACEMENTS = (
 ('vllm_omni.engine.stage_runtime',
    '        self._omni_master_server.start()\n',
    '        from omniduplex_native.stage_capacity_contract import install_head_worker_budget\n'
    '        install_head_worker_budget(self._omni_master_server, stage_plans)\n'
    '        self._omni_master_server.start()\n'),
 ('vllm_omni.engine.stage_engine_startup',
    '            reg_socket.send_multipart([identity, msgspec.msgpack.encode({"deployment_id": self.deployment_id})])\n',
    '            from omniduplex_native.stage_capacity_contract import deployment_query_response\n'
    '            reg_socket.send_multipart([identity, msgspec.msgpack.encode(deployment_query_response(self))])\n'),
 ('vllm_omni.engine.stage_engine_startup',
    '            return deployment_id\n',
    '            from omniduplex_native.stage_capacity_contract import remember_head_worker_budget\n'
    '            remember_head_worker_budget(response)\n'
    '            return deployment_id\n'),
 ('vllm_omni.entrypoints.cli.serve',
    '    omni_transfer_config = load_omni_transfer_config_for_model(\n        model,\n        config_path,\n        deployment_scope=expected_deployment_id,\n    )\n',
    '    from omniduplex_native.stage_capacity_contract import apply_head_worker_budget\n'
    '    apply_head_worker_budget(stage_cfg, expected_deployment_id)\n'
    '    omni_transfer_config = load_omni_transfer_config_for_model(\n        model,\n        config_path,\n        deployment_scope=expected_deployment_id,\n    )\n'),
)


PLACEMENT_REPLACEMENTS = (
 ('vllm_omni.engine.stage_engine_startup',
    '        frames = reg_socket.recv_multipart()\n',
    '        from omniduplex_native import remote_stages\n'
    '        frames, peer = remote_stages.receive(reg_socket)\n'),
 ('vllm_omni.engine.stage_engine_startup',
    '        stage_id_raw = msg.get("stage_id")\n',
    '        if not remote_stages.permit(self, msg, peer):\n'
    '            logger.warning("Rejected native registration: unexpected native Stage placement or generation")\n'
    '            reg_socket.send_multipart([identity, msgspec.msgpack.encode({"error": "placement_rejected"})])\n'
    '            return None\n'
    '        stage_id_raw = msg.get("stage_id")\n'),
 ('vllm_omni.engine.stage_engine_startup',
    '            reg_sock.send(msgspec.msgpack.encode(payload))\n',
    '            from omniduplex_native import remote_stages\n'
    '            remote_stages.stamp(payload)\n'
    '            reg_sock.send(msgspec.msgpack.encode(payload))\n'),
 ('vllm_omni.engine.stage_engine_startup',
    '            handshake_address: str = response_msg["handshake_address"]\n',
    '            if response_msg.get("error") == "placement_rejected":\n'
    '                raise RuntimeError("Head rejected native registration: check native Stage placement and generation")\n'
    '            handshake_address: str = response_msg["handshake_address"]\n'),
)


def patch():
    for module, (anchor, hook) in HOOKS.items():
        spec = importlib.util.find_spec(module)
        if spec is None or spec.origin is None:
            raise RuntimeError('Unsupported upstream capacity hook')
        path = Path(spec.origin)
        source = path.read_text()
        if hook in source:
            continue
        # Replace the pre-negotiation head hook on an already patched source.
        if module.endswith('duplex_orchestrator'):
            previous = hook.split('        from omniduplex_native.stage_capacity_contract')[0] + '\n'
            if previous in source:
                source = source.replace(previous, hook, 1)
                compile(source, str(path), 'exec')
                path.write_text(source)
                continue
        if source.count(anchor) != 1:
            raise RuntimeError('Unsupported upstream capacity anchor')
        if module.endswith('stage_engine_core_proc'):
            source = source.replace(anchor, anchor + hook)
        else:
            source = source.replace(anchor, hook + anchor)
        compile(source, str(path), 'exec')
        path.write_text(source)
    for module, anchor, replacement in (*((m, a, r) for m, (a, r) in REPLACEMENTS.items()), *BUDGET_REPLACEMENTS, *PLACEMENT_REPLACEMENTS):
        spec = importlib.util.find_spec(module)
        if spec is None or spec.origin is None:
            raise RuntimeError('Unsupported upstream capacity contract hook')
        path = Path(spec.origin)
        source = path.read_text()
        if replacement in source:
            continue
        if source.count(anchor) != 1:
            raise RuntimeError('Unsupported upstream capacity contract anchor')
        source = source.replace(anchor, replacement)
        compile(source, str(path), 'exec')
        path.write_text(source)


if __name__ == '__main__':
    patch()
