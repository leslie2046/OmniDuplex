"""Regression through the pinned Uvicorn/WebSockets logging path."""
import asyncio
import logging
import socket
import unittest

import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from app.logging_filters import configure_connection_logging


class ConnectionLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_accepted_rejected_and_close(self):
        logger = logging.getLogger("uvicorn.error")
        before = list(logger.filters)
        server = None
        task = None

        async def app(scope, receive, send):
            if scope["type"] != "websocket":
                return
            await receive()
            if scope["path"] == "/reject":
                await send({"type": "websocket.close", "code": 1008})
                return
            await send({"type": "websocket.accept"})
            await receive()
            await send({"type": "websocket.close", "code": 1011})

        # The actual Console entrypoint calls this after Uvicorn log setup.
        # A real local-only TCP listener exercises the library log records.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        try:
            config = uvicorn.Config(app, lifespan="off", log_config=None,
                                    access_log=False, ws="auto")
            server = uvicorn.Server(config)
            configure_connection_logging()
            installed = len(logger.filters)
            configure_connection_logging()
            self.assertEqual(len(logger.filters), installed)
            self.assertIn(installed, (len(before), len(before) + 1))
            with self.assertLogs(logger, logging.INFO) as capture:
                task = asyncio.create_task(server.serve(sockets=[sock]))
                async with asyncio.timeout(3):
                    while not server.started:
                        await asyncio.sleep(.01)
                    async with connect(f"ws://127.0.0.1:{port}/accept") as ws:
                        await ws.send("fixture")
                        await ws.wait_closed()
                        self.assertEqual(ws.close_code, 1011)
                    with self.assertRaises(InvalidStatus):
                        async with connect(f"ws://127.0.0.1:{port}/reject"):
                            pass
                logger.warning("connection open")
                logger.info("connection open")  # application log, not library
                logger.error("fixture abnormal connection")
                server.should_exit = True
                await asyncio.wait_for(task, 3)
            records = capture.records
            messages = [r.getMessage() for r in records]
            self.assertEqual(sum("[accepted]" in m for m in messages), 1)
            self.assertTrue(any("403" in m for m in messages))
            self.assertIn("fixture abnormal connection", messages)
            self.assertEqual(sum(m == "connection open" for m in messages), 2)
            self.assertFalse(any(r.getMessage() == "connection open"
                                 and r.pathname.endswith("/websockets/legacy/server.py")
                                 for r in records))
        finally:
            if server is not None:
                server.should_exit = True
            if task is not None and not task.done():
                await asyncio.wait_for(task, 3)
            sock.close()
            logger.filters[:] = before
