import asyncio
import importlib.util
import sys
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[1] / "backend" / "thinker.py"
spec = importlib.util.spec_from_file_location("thinker", path)
thinker = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = thinker
spec.loader.exec_module(thinker)


class ThinkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream(self):
        async def lines():
            for line in [
                'data: {"choices":[{"delta":{"content":"hello"}}]}', '',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"time","arguments":"{"}}]}}]}', '',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"}"}}]}}]}', '',
                'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}', '',
                'data: [DONE]', '',
            ]:
                yield line
        events = [event async for event in thinker.sse_events(lines())]
        self.assertEqual([e.kind for e in events], ["text", "tool_delta", "tool_delta", "finish"])
        self.assertEqual(events[1].arguments + events[2].arguments, "{}")

    async def test_truncated(self):
        async def lines():
            yield 'data: {"choices":[{"delta":{"content":"hello"}}]}'
            yield ''
        with self.assertRaises(RuntimeError):
            async for _ in thinker.sse_events(lines()):
                pass

    def test_config(self):
        self.assertEqual(thinker.ThinkerConfig().backend, "external")
        self.assertNotIn("secret", repr(thinker.ThinkerConfig(api_key="secret")))
        with self.assertRaises(ValueError):
            thinker.ThinkerConfig(base_url="file:///tmp/key")


if __name__ == "__main__":
    unittest.main()
