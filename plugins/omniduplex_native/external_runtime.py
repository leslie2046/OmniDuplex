"""Experimental independent Realtime frontend over upstream typed duplex IPC.

The runtime owns native stage clients. Only the frontend connection is replaceable.
No pickle, external network listener, or model-weight ownership is introduced.
Pinned to the upstream process_engine.py private transport contract.
"""
import asyncio
import itertools
import os
import socket
import stat
from contextlib import suppress
from pathlib import Path

import msgspec
from vllm_omni.engine.duplex import process_engine as native
from vllm_omni.config.endpoint_policy import EndpointRestriction, OmniServingCapability


class ExternalDuplexEngineClient(native.ProcessDuplexEngineClient):
    """Reuse the upstream session client without spawning or killing a runtime."""

    def __init__(self, model, options, *, factory):
        del factory
        self._pending = {}
        self._ids = itertools.count()
        self._buffers = {}
        self._invalidated = {}
        self._outputs = asyncio.Queue(native._QUEUE_SIZE)
        self._failure = None
        self._channel = None
        self._start_task = None
        self._tasks = []
        self._cleanup_tasks = set()
        self._closed = False
        self._unpacker = native._new_unpacker()
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._socket.settimeout(float(options.get("init_timeout", 600)) + 30)
        try:
            self._socket.connect(os.environ["OMNI_RUNTIME_SOCKET"])
            ok, facts = self._read_startup()
            if not ok:
                raise RuntimeError(f"External duplex runtime rejected frontend: {facts}")
            self.metadata = msgspec.convert(facts, type=native.ProcessDuplexMetadata)
            if self.metadata.model != model:
                raise RuntimeError("Frontend/runtime model mismatch")
            self.config_path = self.metadata.config_path
            self.stage_configs = self.metadata.stage_configs
            self.endpoint_restrictions = tuple(
                EndpointRestriction(OmniServingCapability[name], reason)
                for name, reason in self.metadata.endpoint_restrictions
            )
            self.duplex_session_config = self.metadata.duplex_session_config
            self.duplex_capabilities = self.metadata.duplex_capabilities
            self.num_stages = self.metadata.num_stages
            self.duplex_frontend_group_count = self.metadata.frontend_group_count
            self.duplex_frontend_max_sessions = self.metadata.frontend_max_sessions
            self._socket.setblocking(False)
        except BaseException:
            self._socket.close()
            raise

    def is_alive(self):
        return not self._closed and self._failure is None

    async def aclose(self):
        # DuplexOmni closes its sessions first. Never send worker shutdown.
        self.shutdown()

    def shutdown(self, timeout=None):
        del timeout
        if self._closed:
            return
        self._closed = True
        self._fail("frontend disconnected")
        for task in self._tasks:
            task.cancel()
        if self._start_task is not None:
            self._start_task.cancel()
        for task in self._cleanup_tasks:
            task.cancel()
        self._socket.close()


class AttachedWorker(native._DuplexProcessWorker):
    """Track sessions even when their open control is cancelled by socket loss."""

    def __init__(self, runtime, channel):
        super().__init__(runtime, channel)
        self.owned_sessions = set()

    async def control(self, request_id, operation, args, kwargs):
        if operation == "open_session_async":
            self.owned_sessions.add(args[0])
        await super().control(request_id, operation, args, kwargs)
        # Keep IDs until disconnect: close errors are reported by upstream and
        # a repeated close is safe. Never accept a new frontend before cleanup.

    async def release(self):
        for session_id in self.owned_sessions:
            await asyncio.wait_for(
                self.engine.close_session_async(session_id, reason="frontend_disconnected", timeout=10),
                timeout=15,
            )


async def serve_runtime(model, options, factory, path):
    """Serve one local frontend at a time; preserve runtime on disconnect."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # The Compose volume is private. Refuse to unlink an active or non-socket path.
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"Refusing to replace non-socket: {path}")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise RuntimeError(f"Runtime socket already active: {path}")
    runtime = factory(model, options)
    active = False
    poisoned = False
    tasks = set()

    async def attach(reader, writer):
        nonlocal active, poisoned
        task = asyncio.current_task()
        tasks.add(task)
        try:
            if active or poisoned:
                writer.write(msgspec.msgpack.encode((False, "runtime busy or cleanup failed")))
                await writer.drain()
                return
            active = True
            worker = None
            try:
                writer.write(msgspec.msgpack.encode((True, native.ProcessDuplexMetadata.from_runtime(runtime))))
                await writer.drain()
                worker = AttachedWorker(runtime, native._MessageSocket(reader, writer))
                await worker.run()
            except (ConnectionError, EOFError):
                pass
            finally:
                try:
                    if worker is not None:
                        await worker.release()
                except Exception:
                    # A leaked native session must not be silently reused.
                    poisoned = True
                    native.logger.exception("External frontend session cleanup failed")
                finally:
                    active = False
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            tasks.discard(task)

    server = None
    try:
        server = await asyncio.start_unix_server(attach, path=str(path))
        os.chmod(path, 0o600)
        native.logger.info("External duplex runtime ready: %s", path)
        async with server:
            await server.serve_forever()
    finally:
        if server is not None:
            server.close()
            await server.wait_closed()
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*list(tasks), return_exceptions=True)
        runtime.shutdown()
        if server is not None:
            path.unlink(missing_ok=True)


def install(mode):
    """Select the external transport at the existing upstream CLI boundary."""
    from vllm_omni.entrypoints import duplex_omni
    if mode == "frontend":
        duplex_omni.ProcessDuplexEngineClient = ExternalDuplexEngineClient
        return
    if mode != "runtime":
        raise ValueError(f"Unknown external runtime role: {mode}")
    from vllm_omni.entrypoints.cli import serve

    async def run(args):
        options = args.get_explicit_kwargs_dict()
        model = options.pop("model", None) or args.model
        for key in ("robot_openpi_idle_timeout", "idle_sleep_timeout", "duplex_engine_backend_as_process"):
            options.pop(key, None)
        options["log_stats"] = not args.disable_log_stats
        await serve_runtime(model, options, duplex_omni._ProcessWorkerRuntime, os.environ["OMNI_RUNTIME_SOCKET"])

    serve.omni_run_server = run
