"""No network, supplier credentials, database, or GPU needed."""
import asyncio
import json
from time import monotonic
from types import SimpleNamespace as Box
import unittest
from unittest.mock import patch

import httpx

from app.mcp_sessions import SessionPool
from app.mcp_transport import mcp_session


def route(server="server", version=1):
    return Box(server_id=server, server_version=version)


def connection():
    return Box(endpoint=Box(get_secret_value=lambda:"https://example.test/mcp"),
               authorization=Box(get_secret_value=lambda:"Bearer fixture-only"))


class Peer:
    def __init__(self, stateful=True, delay=0):
        self.stateful, self.delay = stateful, delay
        self.events, self.clients = [], []
        self.expire = False
        self.hang = False
        self.started = asyncio.Event()

    def client_factory(self, **kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        assert kwargs["limits"].max_connections == 4
        self.clients.append(True)
        return self.original(transport=httpx.MockTransport(self.handle), **kwargs)

    async def handle(self, request):
        assert request.url.host == "example.test"
        assert request.headers["authorization"] == "Bearer fixture-only"
        if request.method == "DELETE":
            assert request.headers["mcp-session-id"].startswith("fixture-")
            self.events.append(("DELETE", None, request.headers["mcp-session-id"]))
            return httpx.Response(204)
        msg = json.loads(request.content)
        method = msg["method"]
        sid = request.headers.get("mcp-session-id")
        self.events.append((method, msg.get("id"), sid))
        await asyncio.sleep(self.delay)
        if method == "initialize":
            assert not sid
            headers = {"Mcp-Session-Id":f"fixture-{len(self.clients)}"} if self.stateful else {}
            return httpx.Response(200, headers=headers, json={"id":msg["id"],"result":{"protocolVersion":"2025-06-18"}})
        assert request.headers["mcp-protocol-version"] == "2025-06-18"
        assert bool(sid) == self.stateful
        if method in ("notifications/initialized","notifications/cancelled"):
            if method == "notifications/cancelled":
                assert any(i == msg["params"]["requestId"] and m == "tools/call" for m,i,_ in self.events)
            return httpx.Response(202)
        if method == "tools/call":
            self.started.set()
            if self.expire:
                self.expire = False
                return httpx.Response(404)
            if self.hang:
                await asyncio.Future()
        result = {"tools":[]} if method == "tools/list" else {"content":[]}
        return httpx.Response(200, json={"id":msg["id"],"result":result})

    def mock(self):
        self.original = httpx.AsyncClient
        return patch("app.mcp_transport.httpx.AsyncClient", self.client_factory)

    def methods(self):
        return [event[0] for event in self.events]


class SessionReuse(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_and_two_calls_share_one_init_but_two_relays_do_not(self):
        for stateful in (True, False):
            p, r, c = Peer(stateful), route(), connection()
            with p.mock():
                first, other = SessionPool(), SessionPool()
                try:
                    first.prune({"tool":r})
                    async with first.session(r,c,mcp_session) as (rpc,warm):
                        self.assertFalse(warm)
                        await rpc("tools/list", {}, 2)
                    first.restrict({"tool":r})
                    async def call():
                        async with first.session(r,c,mcp_session) as (rpc,warm):
                            self.assertTrue(warm)
                            await rpc("tools/call", {"name":"lookup","arguments":{}}, 2)
                    await asyncio.gather(call(), call())
                    self.assertEqual(p.methods(), ["initialize","notifications/initialized","tools/list","tools/call","tools/call"])
                    self.assertEqual(len(p.clients),1)
                    self.assertEqual(len({i for _,i,_ in p.events if i is not None}),4)
                    async with other.session(r,c,mcp_session) as (rpc,warm):
                        self.assertFalse(warm)
                        await rpc("tools/call",{},2)
                    self.assertEqual(len(p.clients),2)
                finally:
                    await first.close()
                    await other.close()
                self.assertEqual(p.methods().count("DELETE"),2 if stateful else 0)

    async def test_404_retires_old_session_and_next_call_initializes_no_replay(self):
        p, r, c = Peer(), route(), connection()
        with p.mock():
            pool=SessionPool()
            try:
                p.expire=True
                with self.assertRaises(ValueError):
                    async with pool.session(r,c,mcp_session) as (rpc,warm):
                        await rpc("tools/call",{},2)
                self.assertEqual(p.methods().count("tools/call"),1)
                async with pool.session(r,c,mcp_session) as (rpc,warm):
                    self.assertFalse(warm)
                    await rpc("tools/call",{},2)
            finally:
                await pool.close()
            self.assertEqual(p.methods().count("initialize"),2)
            self.assertEqual(p.methods().count("tools/call"),2)
            self.assertEqual(p.methods().count("DELETE"),1)
            self.assertEqual(p.events[-1][2],"fixture-2")

    async def test_revoke_and_idle_retire_and_never_reopen_revoked_version(self):
        p, r, c = Peer(), route(), connection()
        with p.mock():
            pool=SessionPool(idle=.03)
            try:
                pool.restrict({"tool":r})
                async with pool.session(r,c,mcp_session): pass
                await asyncio.sleep(.12)
                self.assertEqual(p.methods().count("DELETE"),1)
                async with pool.session(r,c,mcp_session) as (_rpc,warm):
                    self.assertFalse(warm)
                pool.prune({})
                pool.prune({"tool":r})
                with self.assertRaises(ValueError):
                    async with pool.session(r,c,mcp_session): pass
            finally:
                await pool.close()
            self.assertEqual(p.methods().count("DELETE"),2)
            self.assertEqual(len(p.clients),2)

    async def test_cancellation_without_replay_and_release(self):
        p,r,c = Peer(),route(),connection()
        p.hang=True
        with p.mock():
            pool=SessionPool()
            async def invoke():
                async with pool.session(r,c,mcp_session) as (rpc,_warm):
                    await rpc("tools/call",{},2)
            task=asyncio.create_task(invoke())
            try:
                await asyncio.wait_for(p.started.wait(),1)
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
                self.assertEqual(p.methods().count("tools/call"),1)
            finally:
                await pool.close()
            self.assertEqual(p.methods().count("DELETE"),1)
            self.assertEqual(p.methods().count("notifications/cancelled"),1)

    async def test_controlled_latency_reuse_removes_repeat_handshake(self):
        p,r,c=Peer(False,.025),route(),connection()
        with p.mock():
            stamp=monotonic()
            async with mcp_session(c) as rpc:
                await rpc("tools/call",{},2)
            baseline=monotonic()-stamp
            pool=SessionPool()
            try:
                async with pool.session(r,c,mcp_session) as (rpc,_):
                    await rpc("tools/list",{},2)
                stamp=monotonic()
                async with pool.session(r,c,mcp_session) as (rpc,warm):
                    self.assertTrue(warm)
                    await rpc("tools/call",{},2)
                warm_elapsed=monotonic()-stamp
                self.assertEqual(p.methods().count("initialize"),2)
                self.assertEqual(p.methods().count("tools/call"),2)
                print(f"synthetic 25ms each RPC: baseline={baseline*1000:.1f}ms warm={warm_elapsed*1000:.1f}ms")
                # Counts are deterministic; timing is supplemental and must not
                # fail CI merely because the runner was descheduled.
            finally:
                await pool.close()

    async def test_http_keepalive_uses_same_loopback_tcp_connection(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        requests = []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args):
                pass
            def do_POST(self):
                item = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = item["method"]
                requests.append((method,self.client_address[1]))
                if method == "notifications/initialized":
                    body, code = b"", 202
                else:
                    result = {"protocolVersion":"2025-06-18"} if method == "initialize" else {}
                    body, code = json.dumps({"id":item["id"],"result":result}).encode(), 200
                self.send_response(code)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        pool = SessionPool()
        c=Box(endpoint=Box(get_secret_value=lambda:f"http://127.0.0.1:{server.server_port}/mcp"),
              authorization=Box(get_secret_value=lambda:""))
        r=route()
        try:
            async with pool.session(r,c,mcp_session) as (rpc,_):
                await rpc("tools/list",{},2)
            for _ in range(2):
                async with pool.session(r,c,mcp_session) as (rpc,warm):
                    self.assertTrue(warm)
                    await rpc("tools/call",{},2)
            self.assertEqual([method for method,_ in requests],
                ["initialize","notifications/initialized","tools/list","tools/call","tools/call"])
            self.assertEqual(len({port for _,port in requests}),1)
        finally:
            await pool.close()
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join(timeout=1)

    async def test_cold_single_flight_and_credential_version_boundary(self):
        p,r,c = Peer(delay=.01),route(),connection()
        with p.mock():
            pool=SessionPool(maximum=1)
            pool.restrict({"tool":r})
            try:
                async def call():
                    async with pool.session(r,c,mcp_session) as (rpc,_):
                        await rpc("tools/call",{},2)
                await asyncio.gather(call(),call())
                self.assertEqual(p.methods().count("initialize"),1)
                self.assertEqual(len(p.clients),1)
                newer=route(version=2)
                pool.prune({"tool":newer})
                for candidate in (r,newer):
                    with self.assertRaises(ValueError):
                        async with pool.session(candidate,c,mcp_session): pass
                self.assertEqual(p.methods().count("tools/call"),2)
            finally:
                await pool.close()
            self.assertEqual(p.methods().count("DELETE"),1)
