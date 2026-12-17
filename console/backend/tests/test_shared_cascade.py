"""Gateway must confirm the selected backend before forwarding input."""
import asyncio
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.config import Settings
from app.protocol import LLM_ACK_FIELD, ROUTE_FIELD


def settings(**overrides):
    url = "ws://internal:8090/v1/realtime"
    values = dict(database_url="postgresql+psycopg://db", origin="https://example.org",
                  oidc_issuer="https://issuer.example.org", oidc_client_id="client",
                  oidc_client_secret="secret", shared_cascade=True, cascade_upstream=url,
                  cascade_api_dynamic_upstream=url, cascade_api_route_secret="x"*32,
                  api_llm_resolve_token="y"*32, mcp_executor_enabled=False)
    return Settings(_env_file=None, **{**values, **overrides})


class SharedGatewayTests(unittest.TestCase):
    def test_opt_in(self):
        self.assertTrue(settings().shared_cascade)
        for override in (dict(shared_cascade=False), dict(cascade_upstream=None),
                         dict(api_asr_enabled=True, api_asr_resolve_token="z"*32),
                         dict(cascade_api_dynamic_upstream="ws://other:8090/v1/realtime")):
            with self.assertRaises(ValueError):
                settings(**override)

    def test_relay(self):
        for api, ack in ((False, "local"), (True, "managed"), (False, "managed"), (True, "local"), (True, None)):
            with self.subTest(api=api, ack=ack):
                asyncio.run(asyncio.wait_for(self.exercise(api, ack), 2))

    async def exercise(self, api, ack):
        from app import gateway
        binding = NS(worker_route="managed", connection_ref="model:one", model_id="one") if api else None
        grant = NS(model="cascade-api" if api else "cascade-local", id="s", key_id="k",
                   defaults={}, binding=binding, asr_binding=None)
        sent = []
        first, second = asyncio.Event(), asyncio.Event()

        class Upstream:
            async def send(self, payload):
                sent.append(json.loads(payload))
                (first if len(sent) == 1 else second).set()

            async def __aiter__(self):
                await first.wait()
                await asyncio.sleep(0)
                session = {LLM_ACK_FIELD: ack} if ack else {}
                yield json.dumps({"type": "session.updated", "session": session})
                await second.wait()

        frames = iter([{"type": "session.update", "session": {}}, {"type": "response.create"}])

        async def receive():
            frame = next(frames, None)
            if frame is None:
                await asyncio.Event().wait()
            return {"type": "websocket.receive", "text": json.dumps(frame)}

        socket = NS(receive=receive, send_text=AsyncMock())
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]))
        with patch.object(gateway, "TraceWriter", return_value=trace), patch.object(gateway, "SessionPolicy"):
            reason, _ = await gateway.relay(socket, Upstream(), None, settings(), grant)
        self.assertEqual(ROUTE_FIELD in sent[0]["session"].get("extra_body", {}), api)
        if ack == ("managed" if api else "local"):
            self.assertEqual(reason, "upstream_closed")
            self.assertEqual(len(sent), 2)
            self.assertNotIn(LLM_ACK_FIELD, socket.send_text.call_args.args[0])
        else:
            self.assertEqual(reason, "llm_route_unconfirmed")
            self.assertEqual(len(sent), 1)
