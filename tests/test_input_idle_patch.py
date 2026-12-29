"""Verify the pinned serving hook and upgrade an already patched base."""
import os
from pathlib import Path
import unittest

from omniduplex_native.patch_input_idle import (
    EDITS, LEGACY_PUMP, PUMP, PUMP_START, PUMP_START_PATCHED, patch_source,
)


class InputIdlePatchTest(unittest.TestCase):
    def test_pinned_source_and_previous_base_upgrade(self):
        root = os.environ.get("OMNI_IDLE_PINNED_SOURCE")
        if not root:
            self.skipTest("exact Native serving source unavailable")
        source = (Path(root) / "entrypoints/duplex/serving.py").read_text()
        patched = patch_source(source)
        compile(patched, "serving.py", "exec")
        self.assertEqual(patch_source(patched), patched)
        previous = patched.replace(PUMP, LEGACY_PUMP, 1).replace(PUMP_START_PATCHED, PUMP_START, 1)
        self.assertEqual(patch_source(previous), patched)
        # Reconstruct original serving hook for idempotence of both installation paths.
        original = patched
        for before, after in reversed(EDITS):
            self.assertEqual(original.count(after), 1)
            original = original.replace(after, before, 1)
        self.assertEqual(patch_source(original), patched)
        with self.assertRaises(RuntimeError):
            patch_source(patched.replace(PUMP, "                # incomplete hook\n", 1))
