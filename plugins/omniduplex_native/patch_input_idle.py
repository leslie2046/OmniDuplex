"""Install server-side input inactivity guard on the pinned upstream handler."""
from pathlib import Path
import importlib.util

EDITS = [
  [
    "from vllm_omni.engine.duplex.commands import DuplexCommand, DuplexCommandError, UpdateSession\n",
    "from vllm_omni.engine.duplex.commands import DuplexCommand, DuplexCommandError, UpdateSession\nfrom omniduplex_native.input_idle import InputIdle, timeout_from_env, is_input\n"
  ],
  [
    "        self._idle_timeout_s = idle_timeout_s\n",
    "        self._idle_timeout_s = idle_timeout_s\n        self._audio_idle_timeout_s = timeout_from_env()\n        self._audio_idle_states = {}\n"
  ],
  [
    "            if pending_command is not None:\n",
    "            idle = self._audio_idle_states.get(attachment.handle.session_id)\n            if idle is None:\n                self._audio_idle_states[attachment.handle.session_id] = InputIdle(\n                    self._audio_idle_timeout_s, asyncio.get_running_loop().time()\n                )\n            if pending_command is not None:\n"
  ],
  [
    "                await self._send_event(session_id, event, handle=handle)\n",
    "                idle = self._audio_idle_states.get(session_id)\n                if idle is not None and event.type in {\"response.created\", \"response.done\"}:\n                    idle.response(event.type, event.response.get(\"id\"))\n                await self._send_event(session_id, event, handle=handle)\n"
  ],
  [
    "            self._pumps.pop(session_id, None)\n",
    "            self._pumps.pop(session_id, None)\n            self._audio_idle_states.pop(session_id, None)\n"
  ],
  [
    "            raw = await receive_text_with_timeout(websocket, idle_timeout_s)\n",
    "            idle = self._audio_idle_states.get(handle.session_id)\n            remaining = idle.remaining(asyncio.get_running_loop().time()) if idle is not None else None\n            if remaining is not None and remaining <= 0:\n                if await self._attachment_registry.is_current_attachment(handle.session_id, attachment.generation):\n                    logger.info(\"Duplex input idle timeout: %s\", handle.session_id)\n                    await handle.close(reason=\"audio_idle_timeout\")\n                return\n            wait = idle_timeout_s if remaining is None else min(idle_timeout_s, remaining) if idle_timeout_s > 0 else remaining\n            raw = await receive_text_with_timeout(websocket, wait)\n"
  ],
  [
    "            if raw is None:\n                # Nothing from this socket for the idle window",
    "            if raw is None:\n                if remaining is not None and wait == remaining:\n                    # Recheck the absolute input deadline and response state.\n                    continue\n                # Nothing from this socket for the idle window"
  ],
  [
    "        if after_seq is not None:\n            self._pending_session_updates[attachment.handle.session_id]",
    "        idle = self._audio_idle_states.get(attachment.handle.session_id)\n        if idle is not None and is_input(command):\n            idle.touch(asyncio.get_running_loop().time())\n        if after_seq is not None:\n            self._pending_session_updates[attachment.handle.session_id]"
  ]
]
# Keep the old patch recognizable for a base image with the previous hook.
LEGACY_PUMP = EDITS[3][1]
PREVIOUS_PUMP = (
    "                idle = self._audio_idle_states.get(session_id)\n"
    "                if idle is not None:\n"
    "                    idle.observe(event)\n"
    "                await self._send_event(session_id, event, handle=handle)\n"
)
PUMP = PREVIOUS_PUMP.replace("idle.observe(event)", "idle.observe(event, asyncio.get_running_loop().time())")
PUMP_START = (
    "        close_reason = \"session_closed\"\n"
    "        try:\n"
    "            async for event in handle.events():\n"
)
PUMP_START_PATCHED = (
    "        close_reason = \"session_closed\"\n"
    "        self._audio_idle_states.setdefault(session_id, InputIdle(\n"
    "            self._audio_idle_timeout_s, asyncio.get_running_loop().time()))\n"
    "        try:\n"
    "            async for event in handle.events():\n"
)
EDITS[3][1] = PUMP
EDITS.append([PUMP_START, PUMP_START_PATCHED])


def patch_source(source):
    if EDITS[0][1] in source:
        if all(after in source for _, after in EDITS):
            return source
        # Upgrade exactly either recognized shipped predecessor, never a partial patch.
        if (PREVIOUS_PUMP in source
                and all(after in source for i, (_, after) in enumerate(EDITS) if i != 3)):
            return source.replace(PREVIOUS_PUMP, PUMP, 1)
        if (LEGACY_PUMP in source and PUMP_START in source
                and all(after in source for i, (_, after) in enumerate(EDITS) if i not in (3, len(EDITS)-1))):
            return source.replace(LEGACY_PUMP, PUMP, 1).replace(PUMP_START, PUMP_START_PATCHED, 1)
        raise RuntimeError("Incomplete existing input idle patch")
    for before, after in EDITS:
        if source.count(before) != 1:
            raise RuntimeError("Unsupported upstream input idle hook: " + before[:100])
        source = source.replace(before, after)
    return source


def patch():
    spec = importlib.util.find_spec("vllm_omni.entrypoints.duplex.serving")
    if spec is None or not spec.origin:
        raise RuntimeError("Cannot locate duplex serving module")
    path = Path(spec.origin)
    source = path.read_text()
    updated = patch_source(source)
    compile(updated, str(path), "exec")
    if updated != source:
        path.write_text(updated)


if __name__ == "__main__":
    patch()
