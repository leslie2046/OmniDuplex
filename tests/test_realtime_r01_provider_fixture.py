"""Staging R01 authenticated probe and overlapping fault fixture tests."""

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

import httpx
from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError, stream_chat

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from realtime_r01_provider_fixture import (
    MODEL, SYSTEM_PROMPT, R01ProviderFixture, MAX_BODY, MAX_TOKENS, validate_host,
)

TOKEN = "od_fixture_" + "a" * 64
MARKER = "b" * 32


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def fixture(**kwargs):
    return R01ProviderFixture(TOKEN, marker=MARKER, port=free_port(), **kwargs)


def messages(prompt, previous=()):
    return [{"role": "system", "content": SYSTEM_PROMPT},
            *[{"role": role, "content": content} for role, content in previous],
            {"role": "user", "content": prompt}]


class R01FixtureTest(unittest.IsolatedAsyncioTestCase):
    async def test_actual_adapter_probe_peer_half_before_fault_suffix_after_recovery(self):
        f = fixture()
        async with f:
            config = ApiLLMConfig(f.base_url, MODEL, TOKEN, timeout=5, provider="xinference",
                                  enable_thinking=False)
            sampling = {"max_tokens": 64, "temperature": 0, "top_p": .9,
                        "presence_penalty": 0, "frequency_penalty": 0}
            probe = [output async for output in stream_chat(config, messages(f.probe_prompt),
                                                             sampling=sampling)]
            self.assertEqual(probe[-1].text, f.probe_answer)
            self.assertEqual(probe[-1].finish_reason, "stop")
            self.assertTrue(f.probe_observed())
            self.assertFalse(f.probe_observed())
            history = [("user", f.probe_prompt), ("assistant", f.probe_answer)]
            order = []

            async def fault():
                try:
                    async for _ in stream_chat(config, messages(f.fault_prompt, history),
                                               sampling=sampling):
                        self.fail("Fault emitted actual text")
                except ApiLLMError as error:
                    self.assertIn("HTTP 503", str(error))
                    order.append("fault_terminal")
                    self.assertTrue(f.fault_observed())
                    self.assertFalse(f.fault_observed())

            async def peer():
                fragments = []
                async for output in stream_chat(config, messages(f.peer_prompt), sampling=sampling):
                    if not fragments:
                        self.assertEqual(output.text, f.peer_prefix)
                        self.assertIsNone(output.finish_reason)
                        self.assertFalse(f.fault_503_sent)
                        order.append("peer_prefix")
                        self.assertTrue(f.peer_observed())
                    elif output.finish_reason is None:
                        self.assertEqual(output.text, f.peer_answer)
                        order.append("peer_suffix")
                    fragments.append(output)
                self.assertEqual(fragments[-1].text, f.peer_answer)
                self.assertEqual(fragments[-1].finish_reason, "stop")

            async with asyncio.timeout(6):
                async with asyncio.TaskGroup() as tg:
                    tg.create_task(fault())
                    tg.create_task(peer())
            self.assertEqual(order, ["peer_prefix", "fault_terminal", "peer_suffix"])
            recovery = [output async for output in stream_chat(
                config, messages(f.recovery_prompt, history + [("user", f.fault_prompt)]),
                sampling=sampling)]
            self.assertEqual(recovery[-1].text, f.recovery_answer)
            self.assertEqual(recovery[-1].finish_reason, "stop")
        self.assertTrue(f.assert_complete())
        summary = json.dumps(f.summary())
        self.assertNotIn(TOKEN, summary)
        self.assertNotIn(MARKER, summary)
        self.assertNotIn(SYSTEM_PROMPT, summary)
        self.assertEqual(f.summary()["active_connections"], 0)
        self.assertEqual(f.summary()["requests"], 4)

    async def test_refuse_unprobed_fault_wrong_key_non_synthetic_history_and_limits(self):
        f = fixture()
        async with f:
            endpoint = f.base_url + "/chat/completions"
            headers = {"Authorization": "Bearer " + TOKEN}
            payload = {"model": MODEL, "stream": True,
                       "messages": messages(f.probe_prompt), "max_tokens": MAX_TOKENS}
            async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                for body, auth, status in (
                    (payload, {}, 403),
                    ({**payload, "messages": messages(f.fault_prompt)}, headers, 400),
                    ({**payload, "messages": messages("unapproved")}, headers, 400),
                    ({**payload, "messages": messages(f.probe_prompt, [("assistant", "real data")])}, headers, 400),
                    ({**payload, "max_tokens": MAX_TOKENS + 1}, headers, 400),
                    ({**payload, "enable_thinking": True}, headers, 400),
                ):
                    response = await client.post(endpoint, json=body, headers=auth)
                    self.assertEqual(response.status_code, status)
                response = await client.post(endpoint, content=b"x" * (MAX_BODY + 1),
                                             headers={**headers, "Content-Type": "application/json"})
                self.assertEqual(response.status_code, 413)
            self.assertFalse(f.probe_observed())
            self.assertFalse(f.peer_observed())
            self.assertFalse(f.fault_observed())
        self.assertFalse(f.assert_complete())
        self.assertEqual(f.summary()["accepted"], {})
        self.assertEqual(f.summary()["rejected"], 7)

    async def test_authenticated_catalog_only_get_and_no_inference(self):
        f = fixture(catalog_only=True)
        async with f:
            endpoint = f.base_url + "/models"
            headers = {"Authorization": "Bearer " + TOKEN}
            async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                result = await client.get(endpoint)
                self.assertEqual(result.status_code, 403)
                result = await client.get(endpoint, headers={"Authorization": "Bearer wrong"})
                self.assertEqual(result.status_code, 403)
                result = await client.get(endpoint, headers=headers)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["data"], [{"id": "qwen3.5", "kind": "llm"}])
                result = await client.post(f.base_url + "/chat/completions", headers=headers,
                                           json={"model": MODEL, "stream": True,
                                                 "messages": messages(f.probe_prompt)})
                self.assertEqual(result.status_code, 405)
                result = await client.get(endpoint + "?unexpected=1", headers=headers)
                self.assertEqual(result.status_code, 405)
        self.assertEqual(f.summary()["accepted"], {"catalog": 1})
        self.assertEqual(f.summary()["rejected"], 4)
        self.assertFalse(f.assert_complete())

    def test_only_assigned_private_docker_bridge_ipv4_can_bind(self):
        self.assertTrue(validate_host("127.0.0.1"))
        for host in ("localhost", "127.0.0.2", "0.0.0.0", "8.8.8.8", "::1", "169.254.1.1",
                     "192.0.2.1", "172.32.0.1"):
            with self.subTest(host=host):
                self.assertFalse(validate_host(host))
        ip = "172.18.0.1"
        def output(ifname, local=ip):
            return json.dumps([{"ifname": ifname, "addr_info": [
                {"family": "inet", "local": local, "scope": "global"}]}]).encode()
        with patch("realtime_r01_provider_fixture.subprocess.run") as run, patch(
                "realtime_r01_provider_fixture.Path.is_dir", return_value=True):
            run.return_value.stdout = output("br-0123456789ab")
            self.assertTrue(validate_host(ip))
            run.return_value.stdout = output("eth0")
            self.assertFalse(validate_host(ip))
            run.return_value.stdout = output("docker0", "172.18.0.2")
            self.assertFalse(validate_host(ip))
        with patch("realtime_r01_provider_fixture.subprocess.run") as run, patch(
                "realtime_r01_provider_fixture.Path.is_dir", return_value=False):
            run.return_value.stdout = output("docker0")
            self.assertFalse(validate_host(ip))

    async def test_expiry_closes_listener_and_bind_collision(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            f = R01ProviderFixture(TOKEN, marker=MARKER, port=sock.getsockname()[1])
            with self.assertRaises(OSError):
                async with f:
                    self.fail("Occupied local port")
        f = fixture(ttl=.05)
        async with f:
            async with asyncio.timeout(1):
                while not f.expired:
                    await asyncio.sleep(.01)
        self.assertTrue(f.closed and f.expired)
        self.assertFalse(f.assert_complete())
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", f.port)

    async def test_shutdown_cancels_actual_peer_waiting_for_fault_admission(self):
        f = fixture()
        task = None
        async with f:
            config = ApiLLMConfig(f.base_url, MODEL, TOKEN, timeout=5, provider="xinference")
            samples = {"max_tokens": MAX_TOKENS}
            probe = [output async for output in stream_chat(config, messages(f.probe_prompt),
                                                             sampling=samples)]
            self.assertEqual(probe[-1].text, f.probe_answer)
            self.assertTrue(f.probe_observed())
            async def wait_peer():
                async for _ in stream_chat(config, messages(f.peer_prompt), sampling=samples):
                    self.fail("Unpaired peer must not emit")
            task = asyncio.create_task(wait_peer())
            async with asyncio.timeout(2):
                while f.summary()["accepted"].get("peer") != 1:
                    await asyncio.sleep(.01)
            self.assertEqual(f.summary()["active_connections"], 1)
            stopped_at = asyncio.get_running_loop().time()
        self.assertLess(asyncio.get_running_loop().time() - stopped_at, 2)
        with self.assertRaises(ApiLLMError):
            await asyncio.wait_for(task, 2)
        self.assertTrue(f.closed)
        self.assertEqual(f.summary()["active_connections"], 0)
        self.assertFalse(f.assert_complete())

    @unittest.skipUnless(os.getenv("OMNI_R01_GATEWAY_FIXTURE") == "1",
                         "explicit installed Console dependency gate")
    async def test_actual_console_xinference_catalog_discovery(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console/backend"))
        from app.provider_discovery import discover_models
        f = fixture(catalog_only=True)
        async with f:
            self.assertEqual(await discover_models("xinference", f.base_url, TOKEN),
                             {"qwen3.5": "llm"})
        self.assertEqual(f.summary()["accepted"], {"catalog": 1})
        self.assertFalse(f.assert_complete())

    def test_configuration_rejects_nonfixture_token_and_invalid_bounds(self):
        for kwargs in ({"token": "real-provider-key"}, {"marker": "bad"},
                       {"port": 0}, {"ttl": 121}, {"ttl": float("inf")}):
            with self.subTest(fields=list(kwargs)), self.assertRaises(ValueError):
                R01ProviderFixture(**{"token": TOKEN, "marker": MARKER, **kwargs})
