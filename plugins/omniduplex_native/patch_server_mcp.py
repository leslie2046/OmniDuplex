"""Guarded native Realtime serving hook; no custom GPU scheduling."""
import importlib.util
from pathlib import Path

EDITS = [
("from vllm_omni.entrypoints.duplex_omni import DuplexOmni, DuplexSessionHandle\n",
 "from vllm_omni.entrypoints.duplex_omni import DuplexOmni, DuplexSessionHandle\nfrom omniduplex_native.server_mcp import register as register_server_mcp\n"),
("        self._pumps: dict[str, asyncio.Task[None]] = {}\n",
 "        self._pumps: dict[str, asyncio.Task[None]] = {}\n        self._server_mcp = {}\n"),
("            handle = await self._omni.open_session(session_payload)\n",
 "            session_payload, mcp = await register_server_mcp(session_payload)\n            handle = await self._omni.open_session(session_payload)\n"),
("        self._start_pump(handle, credentials)\n",
 "        if mcp is not None:\n            self._server_mcp[handle.session_id] = mcp\n        self._start_pump(handle, credentials)\n"),
("                await self._send_event(session_id, event, handle=handle)\n",
 "                await self._send_event(session_id, event, handle=handle)\n                mcp = self._server_mcp.get(session_id)\n                if mcp is not None:\n                    mcp.observe(event.to_realtime(), handle, self._live_envelopes[session_id])\n"),
("            self._pumps.pop(session_id, None)\n",
 "            mcp = self._server_mcp.pop(session_id, None)\n            if mcp is not None:\n                await mcp.close()\n            self._pumps.pop(session_id, None)\n"),
("        await self._submit_command(attachment, envelope, command, send_json)\n",
 "        mcp = self._server_mcp.get(attachment.handle.session_id)\n        if mcp is not None:\n            try:\n                mcp.input(payload, attachment.handle, envelope)\n            except ValueError as exc:\n                await send_json(envelope.error_payload('server_mcp', str(exc), event_id=payload.get('event_id')))\n                return\n        await self._submit_command(attachment, envelope, command, send_json)\n        if mcp is not None:\n            mcp.maybe_follow(attachment.handle, envelope)\n"),
]

def patch():
    path = Path(importlib.util.find_spec("vllm_omni.entrypoints.duplex.serving").origin)
    source = path.read_text()
    for before, after in EDITS:
        if after in source:
            continue
        if source.count(before) != 1:
            raise RuntimeError("Unsupported native MCP hook: " + before[:80])
        source = source.replace(before, after)
    compile(source, str(path), "exec")
    path.write_text(source)

if __name__ == "__main__":
    patch()
