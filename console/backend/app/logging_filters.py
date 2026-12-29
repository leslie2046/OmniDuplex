"""Suppress only the redundant successful WebSocket-open marker."""
import logging


class _DuplicateWebSocketOpen(logging.Filter):
    def filter(self, record):
        # Uvicorn passes uvicorn.error to the websockets connection protocol.
        # Its accepted record is separate and must remain. Scope this exact
        # INFO message to websockets' server module, not application logs.
        origin = record.pathname.replace("\\", "/")
        return not (
            record.name == "uvicorn.error"
            and record.levelno == logging.INFO
            and record.msg == "connection open"
            and not record.args
            and origin.endswith(("/websockets/server.py",
                                 "/websockets/legacy/server.py"))
        )


def configure_connection_logging():
    logger = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, _DuplicateWebSocketOpen) for f in logger.filters):
        logger.addFilter(_DuplicateWebSocketOpen())
