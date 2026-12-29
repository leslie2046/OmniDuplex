"""Verify the pinned serving hook and upgrade an already patched base."""
import ast
import json
import logging
import os
from pathlib import Path
import unittest
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock

from omniduplex_native.input_idle import InputIdle

from omniduplex_native.patch_input_idle import (
    EDITS, LEGACY_PUMP, PREVIOUS_PUMP, PUMP, PUMP_START, PUMP_START_PATCHED, patch_source,
)


class InputIdlePatchTest(unittest.IsolatedAsyncioTestCase):
    def test_pinned_source_and_previous_base_upgrade(self):
        root = os.environ.get("OMNI_IDLE_PINNED_SOURCE")
        if not root:
            self.skipTest("exact Native serving source unavailable")
        source = (Path(root) / "entrypoints/duplex/serving.py").read_text()
        patched = patch_source(source)
        compile(patched, "serving.py", "exec")
        self.assertEqual(patch_source(patched), patched)
        self.assertEqual(patch_source(patched.replace(PUMP, PREVIOUS_PUMP, 1)), patched)
        previous = patched.replace(PUMP, LEGACY_PUMP, 1).replace(PUMP_START_PATCHED, PUMP_START, 1)
        self.assertEqual(patch_source(previous), patched)
        self.assertIn("idle.observe(event, asyncio.get_running_loop().time())", patched)
        # Reconstruct original serving hook for idempotence of both installation paths.
        original = patched
        for before, after in reversed(EDITS):
            self.assertEqual(original.count(after), 1)
            original = original.replace(after, before, 1)
        self.assertEqual(patch_source(original), patched)
        with self.assertRaises(RuntimeError):
            patch_source(patched.replace(PUMP, "                # incomplete hook\n", 1))

    async def test_pinned_read_loop_protects_progress_then_closes_on_final_or_stall(self):
        root = os.environ.get("OMNI_IDLE_PINNED_SOURCE")
        if not root:
            self.skipTest("exact Native serving source unavailable")
        source = patch_source((Path(root) / "entrypoints/duplex/serving.py").read_text())
        reader = next(node for node in ast.walk(ast.parse(source))
                      if isinstance(node, ast.AsyncFunctionDef) and node.name == "_read_loop")
        module = ast.Module(body=[ast.parse("from __future__ import annotations").body[0], reader],
                            type_ignores=[])
        # Execute the real patched reader against a virtual transport/clock,
        # not a duplicate implementation of the deadline or close loop.
        for complete in (True, False):
            with self.subTest(complete=complete):
                clock = Box(now=20.0)
                idle = InputIdle(60, 0)
                total = 216604
                def observe(kind, **fields):
                    idle.observe(Box(type=kind, **fields), clock.now)
                def cursor(played):
                    return {"sent_ms": total, "played_ms": played, "committed_ms": played}
                def ack(played):
                    observe("playback.acknowledged", details={"item_id": "item_r", "epoch": 0,
                        "played_ms": played, "committed_ms": played, "playback": cursor(played)})
                observe("session.created", session={"playback_commit_policy": "ack_only"})
                observe("response.created", response={"id": "r", "metadata": {"duplex_event": {"epoch": 0}}})
                observe("response.output_audio.delta", response_id="r", metadata={"epoch": 0, "playback": cursor(0)})
                ack(16000)
                observe("response.done", response={"id": "r", "status": "completed",
                        "metadata": {"epoch": 0, "playback": cursor(16000)}})

                stop = total if complete else 176182
                events = [(4 + played / 1000, played) for played in range(16400, stop, 400)]
                events.append((4 + stop / 1000, stop))
                expected_close = events[-1][0]
                if complete:
                    expected_close += 60
                else:
                    # Heartbeat traffic and same-cursor ACKs arrive, but do
                    # not renew the protection after the last actual progress.
                    events += [(expected_close + dt, stop) for dt in (30, 60, 90, 119)]
                    expected_close += 120

                async def receive(_websocket, wait):
                    if events and events[0][0] <= clock.now + wait:
                        clock.now, played = events.pop(0)
                        return json.dumps({"type": "playback.ack", "played_ms": played})
                    clock.now += wait
                    return None

                async def submit(_attachment, _envelope, payload, _send):
                    ack(payload["played_ms"])  # Native-confirmed fixture event.

                closed = []
                async def close(*, reason):
                    closed.append((clock.now, reason))
                    handle.closed = True
                handle = Box(session_id="s", closed=False, public_session={}, close=close)
                attachment = Box(handle=handle, generation=1)
                envelope = Box(is_envelope_event=lambda _: False)
                serving = Box(_idle_timeout_s=300, _audio_idle_states={"s": idle},
                              _attachment_registry=Box(is_current_attachment=AsyncMock(return_value=True)),
                              _on_disconnect=AsyncMock(), _submit_wire_event=submit)
                scope = {"asyncio": Box(get_running_loop=lambda: Box(time=lambda: clock.now)),
                         "receive_text_with_timeout": receive, "json_loads": json.loads,
                         "MAX_EVENT_BYTES": 10000, "logger": logging.getLogger(__name__)}
                exec(compile(module, "serving_read_loop.py", "exec"), scope)
                await scope["_read_loop"](serving, None, envelope, attachment, AsyncMock())
                self.assertEqual(len(closed), 1)
                self.assertEqual(closed[0][1], "audio_idle_timeout")
                self.assertAlmostEqual(closed[0][0], expected_close, places=6)
                self.assertGreater(closed[0][0], 180)
                serving._on_disconnect.assert_not_awaited()
                self.assertEqual(idle.last_input, 0)
