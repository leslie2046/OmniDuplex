"""Authenticated, isolated, short-lived R01 staging HTTP/SSE fixture.

Only loopback or a verified local Docker bridge; no external calls or real model credentials. The dedicated
App must be operator-confirmed. A synthetic probe must prove actual routing
before the fixture will admit the intentional failure and concurrent peer.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import hmac
import ipaddress
import json
import math
import re
from pathlib import Path
import subprocess

MODEL = "qwen3.5"
SYSTEM_PROMPT = "R01 isolated fixture; synthetic test only."
DEFAULT_PORT = 18198
PATH = "/v1/chat/completions"
CATALOG_PATH = "/v1/models"
CATALOG_BODY = json.dumps({"object": "list", "data": [{"id": MODEL, "kind": "llm"}]}).encode()
RFC1918 = tuple(ipaddress.IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
TOKEN_PATTERN = re.compile(r"od_fixture_[0-9a-f]{64}")
MARKER_PATTERN = re.compile(r"[0-9a-f]{32}")
MAX_TTL = 120
MAX_HEADER = 8192
MAX_BODY = 8192
MAX_CONNECTIONS = 8
MAX_ACTIVE = 3
MAX_TOKENS = 64
BARRIER_TIMEOUT = 15
FAULT_BODY = b'{"error":{"code":"fixture_fault","message":"synthetic fixture failure"}}'
STOP = b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


def validate_host(host) -> bool:
    """Validate only a local loopback or assigned Docker bridge IPv4 address.

    Never resolve a hostname; never bind a public, physical, wildcard or
    unassigned interface. No environment-derived command or shell invocation.
    """
    try:
        if not isinstance(host, str):
            raise ValueError
        addr = ipaddress.IPv4Address(host)
        if host != str(addr):
            raise ValueError
        if host == "127.0.0.1":
            return True
        if not any(addr in network for network in RFC1918):
            raise ValueError
        command = subprocess.run(["ip", "-j", "addr", "show"], check=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=2)
        if len(command.stdout) > 1024 * 1024:
            raise ValueError
        links = json.loads(command.stdout)
        if not isinstance(links, list):
            raise ValueError
        matches = []
        for link in links:
            if not isinstance(link, dict):
                raise ValueError
            addresses = link.get("addr_info", [])
            if not isinstance(addresses, list):
                raise ValueError
            if any(isinstance(item, dict) and item.get("family") == "inet"
                   and item.get("local") == host and item.get("scope") == "global"
                   for item in addresses):
                matches.append(link.get("ifname"))
        if (len(matches) != 1 or not isinstance(matches[0], str)
                or re.fullmatch(r"docker0|br-[0-9a-f]{12}", matches[0]) is None
                or not (Path("/sys/class/net") / matches[0] / "bridge").is_dir()):
            raise ValueError
        return True
    except (ValueError, TypeError, OSError, subprocess.SubprocessError, RecursionError):
        return False


def _delta(value):
    return ("data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": value},
                                              "finish_reason": None}]}) + "\n\n").encode()


class InvalidRequest(ValueError):
    def __init__(self, status=400):
        self.status = status
        super().__init__("invalid_fixture_request")


class R01ProviderFixture:
    """Real minimal HTTP/1.1 fixture, using only standard-library sockets."""

    def __init__(self, token, *, marker, port=DEFAULT_PORT, ttl=90, host="127.0.0.1",
                 catalog_only=False):
        if (not isinstance(token, str) or TOKEN_PATTERN.fullmatch(token) is None
                or not isinstance(marker, str) or MARKER_PATTERN.fullmatch(marker) is None
                or type(port) is not int or not 1024 <= port <= 65535
                or type(ttl) not in (int, float) or not 0 < ttl <= MAX_TTL
                or type(catalog_only) is not bool):
            raise ValueError("Invalid isolated R01 fixture configuration")
        self._bearer = ("Bearer " + token).encode("ascii")
        self.port, self.ttl = port, ttl
        if not validate_host(host):
            raise ValueError("R01 fixture host must be loopback or an assigned private Docker bridge IPv4")
        self.host = host
        self.catalog_only = catalog_only
        self.probe_prompt = "R01_PROBE_" + marker
        self.probe_answer = "R01_PROBED_" + marker
        self.fault_prompt = "R01_FAULT_" + marker
        self.peer_prompt = "R01_PEER_REQUEST_" + marker
        self.peer_prefix = "R01_PEER_" + marker[:16]
        self.peer_suffix = marker[16:] + "_OK"
        self.peer_answer = self.peer_prefix + self.peer_suffix
        self.recovery_prompt = "R01_RECOVERY_" + marker
        self.recovery_answer = "R01_RECOVERED_" + marker
        self.counts = Counter()
        self.requests = self.rejected = 0
        self.probe_sent = self.peer_first_sent = self.fault_503_sent = False
        self.peer_suffix_sent = self.peer_done = self.recovery_done = False
        self._probe = asyncio.Event()
        self._fault_admitted = asyncio.Event()
        self._peer = asyncio.Event()
        self._fault = asyncio.Event()
        self.server = self._expiry = None
        self._tasks, self._writers = set(), set()
        self.expired = self.closed = self._stopping = False

    async def __aenter__(self):
        if self.server is not None or self.closed:
            raise RuntimeError("Fixture cannot be restarted")
        if not validate_host(self.host):  # Recheck assignment immediately before bind.
            raise ValueError("R01 fixture host must be loopback or an assigned private Docker bridge IPv4")
        self.server = await asyncio.start_server(self._handle, self.host, self.port,
                                                 limit=MAX_HEADER + 1, backlog=MAX_ACTIVE)
        self.base_url = f"http://{self.host}:{self.port}/v1"
        self._expiry = asyncio.create_task(self._expire())
        return self

    async def _expire(self):
        await asyncio.sleep(self.ttl)
        self.expired = True
        await self._stop()

    async def _stop(self):
        self._stopping = True
        if self.server is not None:
            self.server.close()
        # Python 3.12 Server.wait_closed may await active connections.
        # Close/cancel handlers before waiting for listener cleanup.
        for writer in tuple(self._writers):
            writer.close()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
        if self.server is not None:
            await asyncio.wait_for(self.server.wait_closed(), 2)
        self.closed = not self._tasks and not self._writers

    async def __aexit__(self, *_):
        if self._expiry is not None:
            if not self._expiry.done():
                self._expiry.cancel()
            await asyncio.gather(self._expiry, return_exceptions=True)
        await self._stop()

    def probe_observed(self):
        if not self.expired and not self.closed and self.probe_sent and not self._probe.is_set():
            self._probe.set()
            return True
        return False

    def peer_observed(self):
        if (not self.expired and not self.closed and self._probe.is_set()
                and self._fault_admitted.is_set() and self.peer_first_sent and not self._peer.is_set()):
            self._peer.set()
            return True
        return False

    def fault_observed(self):
        if (not self.expired and not self.closed and self._peer.is_set()
                and self.fault_503_sent and not self._fault.is_set()):
            self._fault.set()
            return True
        return False

    def assert_complete(self):
        return (not self.catalog_only and self.closed and not self.expired and self.requests == 4 and self.rejected == 0
                and self.counts == {"probe": 1, "fault": 1, "peer": 1, "recovery": 1}
                and all((self.probe_sent, self._probe.is_set(), self.peer_first_sent,
                         self._peer.is_set(), self.fault_503_sent, self._fault.is_set(),
                         self.peer_suffix_sent, self.peer_done, self.recovery_done)))

    def summary(self):
        return {"requests": self.requests, "rejected": self.rejected,
                "catalog_only": self.catalog_only,
                "accepted": dict(self.counts), "active_connections": len(self._writers),
                "probe_completed": self.probe_sent, "probe_observed": self._probe.is_set(),
                "peer_prefix_emitted": self.peer_first_sent,
                "peer_prefix_observed": self._peer.is_set(),
                "synthetic_http503_emitted": self.fault_503_sent,
                "fault_terminal_observed": self._fault.is_set(),
                "peer_suffix_emitted": self.peer_suffix_sent, "peer_completed": self.peer_done,
                "recovery_completed": self.recovery_done, "closed": self.closed,
                "expired": self.expired, "complete": self.assert_complete()}

    @staticmethod
    async def _send(writer, data):
        writer.write(data)
        await asyncio.wait_for(writer.drain(), 2)

    async def _simple(self, writer, status, body=b""):
        reason = {200: b"OK", 400: b"Bad Request", 403: b"Forbidden", 405: b"Method Not Allowed",
                  413: b"Payload Too Large",
                  429: b"Too Many Requests", 503: b"Service Unavailable"}[status]
        await self._send(writer, b"HTTP/1.1 " + str(status).encode() + b" " + reason
                         + b"\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)

    async def _sse_start(self, writer):
        await self._send(writer, b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
                         b"Content-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")

    async def _chunk(self, writer, payload):
        await self._send(writer, f"{len(payload):x}\r\n".encode() + payload + b"\r\n")

    async def _finish(self, writer):
        await self._chunk(writer, STOP)
        await self._send(writer, b"0\r\n\r\n")

    def _kind(self, data):
        allowed = {"model", "stream", "messages", "stream_options", "max_tokens", "temperature",
                   "top_p", "presence_penalty", "frequency_penalty", "enable_thinking", "tools"}
        if (not isinstance(data, dict) or set(data) - allowed
                or data.get("model") != MODEL or data.get("stream") is not True
                or data.get("stream_options", {"include_usage": True}) != {"include_usage": True}
                or data.get("enable_thinking", False) is not False
                or data.get("tools", []) != []
                or type(data.get("max_tokens", MAX_TOKENS)) is not int
                or not 1 <= data.get("max_tokens", MAX_TOKENS) <= MAX_TOKENS):
            raise InvalidRequest()
        for key, lo, hi in (("temperature", 0, 2), ("top_p", 0, 1),
                            ("presence_penalty", -2, 2), ("frequency_penalty", -2, 2)):
            if key in data:
                val = data[key]
                if type(val) not in (int, float) or not math.isfinite(val) or not lo <= val <= hi:
                    raise InvalidRequest()
        messages = data.get("messages")
        if (not isinstance(messages, list) or not 1 <= len(messages) <= 6
                or any(not isinstance(msg, dict) or set(msg) != {"role", "content"}
                       or not isinstance(msg["content"], str) for msg in messages)):
            raise InvalidRequest()
        messages = [(msg["role"], msg["content"]) for msg in messages]
        if messages[0][0] == "system":
            if messages[0][1] not in ("", SYSTEM_PROMPT):
                raise InvalidRequest()
            messages = messages[1:]
        if not messages or messages[-1][0] != "user":
            raise InvalidRequest()
        kind = {self.probe_prompt: "probe", self.fault_prompt: "fault",
                self.peer_prompt: "peer", self.recovery_prompt: "recovery"}.get(messages[-1][1])
        history = messages[:-1]
        prior = [("user", self.probe_prompt), ("assistant", self.probe_answer)]
        if kind == "recovery":
            prior.append(("user", self.fault_prompt))
        if kind in ("probe", "peer"):
            valid_history = not history
        else:
            # Native may trim old complete turns or remove the failed user item.
            variants = [prior, prior[:2], prior[2:], []]
            valid_history = history in variants
        if (kind is None or not valid_history or self.counts[kind]
                or kind != "probe" and not self._probe.is_set()
                or kind == "recovery" and not self._fault.is_set()):
            raise InvalidRequest()
        return kind

    async def _read(self, reader):
        async with asyncio.timeout(3):
            raw = await reader.readuntil(b"\r\n\r\n")
            if len(raw) > MAX_HEADER:
                raise InvalidRequest(413)
            lines = raw[:-4].split(b"\r\n")
            if not lines:
                raise InvalidRequest()
            headers = {}
            for line in lines[1:]:
                name, sep, value = line.partition(b":")
                name = name.lower()
                if not sep or not re.fullmatch(rb"[a-z0-9-]+", name) or name in headers:
                    raise InvalidRequest()
                headers[name] = value.strip()
            if not hmac.compare_digest(headers.get(b"authorization", b""), self._bearer):
                raise InvalidRequest(403)
            if self.catalog_only:
                if lines[0] != b"GET " + CATALOG_PATH.encode() + b" HTTP/1.1":
                    raise InvalidRequest(405)
                if b"transfer-encoding" in headers or headers.get(b"content-length", b"0") != b"0":
                    raise InvalidRequest()
                return "catalog"
            if lines[0] != b"POST " + PATH.encode() + b" HTTP/1.1":
                raise InvalidRequest(405)
            length = headers.get(b"content-length", b"")
            if (headers.get(b"content-type") != b"application/json"
                    or b"transfer-encoding" in headers
                    or not re.fullmatch(rb"[0-9]{1,6}", length)):
                raise InvalidRequest()
            length = int(length)
            if not 0 < length <= MAX_BODY:
                raise InvalidRequest(413)
            data = json.loads(await reader.readexactly(length))
            return self._kind(data)

    async def _serve_kind(self, writer, kind):
        if kind == "catalog":
            await self._simple(writer, 200, CATALOG_BODY)
            return
        if kind == "fault":
            self._fault_admitted.set()
            await asyncio.wait_for(self._peer.wait(), BARRIER_TIMEOUT)
            await self._simple(writer, 503, FAULT_BODY)
            self.fault_503_sent = True
            return
        if kind == "peer":
            await asyncio.wait_for(self._fault_admitted.wait(), BARRIER_TIMEOUT)
        await self._sse_start(writer)
        if kind == "peer":
            await self._chunk(writer, _delta(self.peer_prefix))
            self.peer_first_sent = True
            await asyncio.wait_for(self._fault.wait(), BARRIER_TIMEOUT)
            await self._chunk(writer, _delta(self.peer_suffix))
            self.peer_suffix_sent = True
            await self._finish(writer)
            self.peer_done = True
        elif kind == "probe":
            await self._chunk(writer, _delta(self.probe_answer))
            await self._finish(writer)
            self.probe_sent = True
        else:
            await self._chunk(writer, _delta(self.recovery_answer))
            await self._finish(writer)
            self.recovery_done = True

    async def _handle(self, reader, writer):
        task = asyncio.current_task()
        self.requests += 1
        if self.requests > MAX_CONNECTIONS or len(self._tasks) >= MAX_ACTIVE or self.expired or self._stopping:
            self.rejected += 1
            writer.close()
            return
        self._tasks.add(task)
        self._writers.add(writer)
        admitted = False
        try:
            kind = await self._read(reader)
            # No await between admission check in _kind and increment.
            self.counts[kind] += 1
            admitted = True
            await self._serve_kind(writer, kind)
        except (InvalidRequest, ValueError, TypeError, UnicodeError, TimeoutError,
                asyncio.IncompleteReadError, asyncio.LimitOverrunError, OverflowError,
                RecursionError, OSError) as exc:
            self.rejected += 1
            if not admitted:
                try:
                    await self._simple(writer, exc.status if isinstance(exc, InvalidRequest) else 400)
                except (OSError, TimeoutError):
                    pass
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), .5)
            except (OSError, TimeoutError):
                pass
            finally:
                self._writers.discard(writer)
                self._tasks.discard(task)
