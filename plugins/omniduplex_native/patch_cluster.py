"""Pinned extension points for registered replica identities and session routing."""
from omniduplex_native.patch_api_stage import edit


def patch():
    edit("vllm_omni.distributed.omni_connectors.connectors.shm_connector", [
        # v0.36 atomic chunks already live under the connector's scoped
        # directory. Only the POSIX shared-memory fallback needs a scoped key.
        ('''        return key

    def _shm_exists(self, key: str) -> bool:
''', '''        from omniduplex_native.cluster_config import segment_name
        return segment_name(self.config.get("wakeup_scope"), key)

    def _shm_exists(self, key: str) -> bool:
'''),
        ('''                shm_handle = metadata["shm"]
                lock_file = self._lock_file(shm_handle["name"])
''', '''                shm_handle = metadata["shm"]
                from omniduplex_native.cluster_config import enabled as cluster_enabled
                if cluster_enabled() and shm_handle.get("name") != self._shm_name(get_key):
                    return None
                lock_file = self._lock_file(shm_handle["name"])
'''),
    ])
    edit("vllm_omni.entrypoints.cli.serve", [
        ('''    omni_transfer_config = load_omni_transfer_config_for_model(
        model,
        config_path,
        deployment_scope=expected_deployment_id,
''', '''    from omniduplex_native.cluster_config import connector_scope
    omni_transfer_config = load_omni_transfer_config_for_model(
        model,
        config_path,
        deployment_scope=connector_scope(expected_deployment_id),
'''),
    ])
    edit("vllm_omni.engine.stage_engine_startup", [
        ('''                    route = self._handle_registration(reg_socket)
''', '''                    from omniduplex_native.cluster_registry import registration_guard
                    with registration_guard():
                        route = self._handle_registration(reg_socket)
'''),
        ('''            deployment_id: str = str(response_msg.get("deployment_id") or "")
''', '''            deployment_id: str = str(response_msg.get("deployment_id") or "")
            from omniduplex_native.cluster_registry import worker_identity
            worker_identity(omni_stage_id, assigned_replica_id, deployment_id)
'''),
        ('''        if msg.get("query") == "deployment_id":
''', '''        if not isinstance(msg, dict):
            return None
        if msg.get("query") == "deployment_id":
'''),
        ('''        # Fire on_register only for genuinely new (auto-assigned or newly
''', '''        from omniduplex_native.cluster_registry import register
        register(msg, replica_id)

        # Fire on_register only for genuinely new (auto-assigned or newly
'''),
        ('''        used = {rid for (sid, rid) in self._stage_routes if sid == stage_id}
''', '''        used = {rid for (sid, rid) in self._stage_routes if sid == stage_id}
        from omniduplex_native.cluster_config import enabled as cluster_enabled
        from omniduplex_native.api_profile import shared
        if cluster_enabled() and shared(stage_id):
            used.add(1)  # The independent in-process API LLM client.
'''),
    ])
    edit("vllm_omni.engine.membership_controller", [
        ('''            input_addr = await self._do_register(stage_id, replica_id)
''', '''            try:
                input_addr = await self._do_register(stage_id, replica_id)
            except BaseException:
                from omniduplex_native.cluster_registry import attach_failed
                attach_failed(stage_id, replica_id)
                raise
'''),
    ])
    edit("vllm_omni.engine.duplex_orchestrator", [
        ('''        initialize_head_contract(self.session_manager, self.stage_pools, frontend_count)
''', '''        initialize_head_contract(self.session_manager, self.stage_pools, frontend_count)
        from omniduplex_native.cluster_admission import install_placement
        install_placement(self, frontend_count)
'''),
        ('''        del replica_id, submit_ts
        if not isinstance(req_state, DuplexOrchestratorRequestState) or req_state.fence is None:
            return False
''', '''        del submit_ts
        if not isinstance(req_state, DuplexOrchestratorRequestState) or req_state.fence is None:
            return False
        from omniduplex_native.cluster_admission import Admissions
        if isinstance(self.replica_placement, Admissions) and not self.replica_placement.observe(
                req_state.session_id, stage_id, replica_id, output.request_id):
            return True
'''),
        ('''    def sampling_defaults(self) -> tuple[object, ...]:
        defaults = []
''', '''    def sampling_defaults(self) -> tuple[object, ...]:
        from omniduplex_native.cluster_admission import Admissions
        if isinstance(self.replica_placement, Admissions):
            return self.replica_placement.membership.defaults
        defaults = []
'''),
    ])
    edit("vllm_omni.engine.stage_pool", [
        ('''        replica_id = self._addr_to_replica_id.get(input_addr)
        if replica_id is None or self.clients[replica_id] is None:
            return None
        snap = self._hub.get_replicas_for_stage(self.stage_id)
''', '''        replica_id = self._addr_to_replica_id.get(input_addr)
        if replica_id is None or self.clients[replica_id] is None:
            return None
        if replica_id == 1 and input_addr == getattr(self, "_od_api_address", None):
            return replica_id
        snap = self._hub.get_replicas_for_stage(self.stage_id)
'''),
    ])
    edit("vllm_omni.engine.stage_engine_core_proc", [
        ('''        super().add_request(request, request_wave)
''', '''        super().add_request(request, request_wave)
        from omniduplex_native.cluster_admission import worker_request
        worker_request(request)
'''),
    ])
    edit("vllm_omni.entrypoints.duplex_omni", [
        ('''        session_id = f"duplex-{uuid4().hex}"
''', '''        session_id = f"duplex-{uuid4().hex}"
        from omniduplex_native.cluster_admission import bind_session
        bind_session(session_id)
'''),
    ])
    edit("vllm_omni.entrypoints.duplex.serving", [
        ('''    async def handle_realtime_session(self, websocket: WebSocket) -> None:
        await websocket.accept()
''', '''    async def handle_realtime_session(self, websocket: WebSocket) -> None:
        from omniduplex_native.cluster_admission import serve
        await serve(self, websocket, self._od_serve_realtime)

    async def _od_serve_realtime(self, websocket: WebSocket) -> None:
        from omniduplex_native.cluster_config import enabled as cluster_enabled
        await websocket.accept()
'''),
        ('''                if handshake.kind == "resume":
''', '''                if handshake.kind == "resume":
                    if cluster_enabled():
                        await websocket.close(code=1008)
                        return
'''),
        ('''        resume_supported = bool(handle.capabilities.supports_session_resume)
''', '''        from omniduplex_native.cluster_config import enabled as cluster_enabled
        resume_supported = bool(handle.capabilities.supports_session_resume) and not cluster_enabled()
'''),
    ])
    edit("vllm_omni.entrypoints.duplex.session_attachment", [
        ('''                await attachment.send(wire_payload)
''', '''                await attachment.send(wire_payload)
                from omniduplex_native.cluster_config import enabled as cluster_enabled
                if cluster_enabled():
                    from omniduplex_native.cluster_registry import registry
                    registry().admissions.observe_delivery(session_id, wire_payload)
'''),
    ])
    edit("vllm_omni.entrypoints.duplex.warmup", [
        ('''        count = int(getattr(app.state, "api_server_count", None) or getattr(args, "api_server_count", 1) or 1)
''', '''        from omniduplex_native.cluster_config import enabled as cluster_enabled
        if cluster_enabled():
            # Operator probes run through authenticated Gateway sessions before
            # promotion, including every worker added after startup.
            return
        count = int(getattr(app.state, "api_server_count", None) or getattr(args, "api_server_count", 1) or 1)
'''),
    ])
    edit("vllm_omni.engine.orchestrator", [
        ('''        await self._route_upstream_first_audio(stage_id, replica_id, raw_outputs)
''', '''        from omniduplex_native.cluster_admission import filter_frames
        filter_frames(self, stage_id, replica_id, raw_outputs)
        await self._route_upstream_first_audio(stage_id, replica_id, raw_outputs)
'''),
    ])


if __name__ == "__main__":
    patch()
