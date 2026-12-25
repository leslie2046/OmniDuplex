"""Gateway-local MCP summaries and optional isolated private terminal capture."""
import hashlib
from time import monotonic

from .access import now
from .performance import identifier, span

TERMINAL = frozenset({
    "completed", "cancelled", "invalid_tool_call", "invalid_tool_arguments",
    "tool_not_authorized", "tool_invalid_result", "tool_result_too_large",
    "tool_error", "tool_execution_failed",
})


def response_ref(session_id, response_id):
    if not identifier(response_id):
        return None
    try:
        return hashlib.sha256((session_id + "\0response\0" + response_id).encode()).hexdigest()
    except UnicodeError:
        return None


class CallObservation:
    def __init__(self, emit, session_id, request_id, route, response_id, *, clock=monotonic, content=None):
        self.emit, self.clock = emit, clock
        self.content, self.arguments = content, None
        self.started, self.entered = clock(), None
        self.row = dict(id=request_id, session_id=session_id,
            response_ref=response_ref(session_id, response_id),
            tool_name=route.name, server_id=route.server_id, tool_id=route.tool_id,
            started_at=now(), ended_at=None, status="pending",
            queue_ms=None, execution_ms=None, total_ms=None)
        self.write()

    def write(self):
        # The writer uses a bounded non-blocking queue; failures never affect a tool.
        try:
            self.emit(("mcp", dict(self.row)))
        except Exception:
            pass

    def enter(self, arguments=None):
        if self.entered is None and self.row["ended_at"] is None:
            self.entered = self.clock()
            self.arguments = arguments

    def finish(self, status, output=None):
        if self.row["ended_at"] is not None:
            return
        stamp = self.clock()
        self.row.update(status=status if status in TERMINAL else "tool_execution_failed",
            ended_at=now(), queue_ms=span(self.started, self.entered if self.entered is not None else stamp),
            execution_ms=span(self.entered, stamp), total_ms=span(self.started, stamp))
        self.write()
        if self.content is not None:
            try:
                self.content(self.row["id"], self.arguments if self.row["status"] not in {"tool_not_authorized", "cancelled"} else None,
                             output if self.row["status"] in {"completed", "tool_error"} else None, self.row["status"])
            except Exception:
                pass
        self.arguments = None
