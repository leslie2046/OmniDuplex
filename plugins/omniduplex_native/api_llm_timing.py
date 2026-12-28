"""Fixed numeric, request-local diagnostics. Never inspect HTTP trace payloads."""
from contextvars import ContextVar
import json
import logging
import re
from time import perf_counter
from uuid import uuid4

from . import otel_logs

HEADER="X-OD-LLM-Request-Ref"
REF=re.compile(r"native_[a-f0-9]{16}")
CURRENT=ContextVar("llm_request_timing",default=None)
FIELDS=("head_dispatch_ms","head_task_start_ms","head_rpc_start_ms","head_request_sent_ms","head_headers_ms",
        "head_first_text_ms","head_terminal_ms","head_rpc_end_ms",
        "head_first_output_enqueued_ms","head_terminal_enqueued_ms",
        "head_first_output_dequeued_ms","head_terminal_dequeued_ms","request_parse_end_ms","resolver_start_ms",
        "resolver_end_ms","pool_start_ms","pool_end_ms","http_start_ms","tcp_start_ms",
        "tcp_end_ms","tls_start_ms","tls_end_ms","http_headers_send_start_ms",
        "http_request_sent_ms","http_headers_ms","first_sse_ms","first_text_ms",
        "provider_terminal_ms","drain_end_ms","total_ms")


class Timing:
    def __init__(self,side,ref=None):
        self.side=side
        self.ref=ref if isinstance(ref,str) and REF.fullmatch(ref) else "native_"+uuid4().hex[:16]
        self.start=perf_counter()
        self.points={}
        self.finished=False
        self.stage_owned=False
        self.rpc_outcome=None

    def mark(self,key):
        if key in FIELDS:
            self.points.setdefault(key,round((perf_counter()-self.start)*1000))

    async def trace(self,name,_info):
        names={
            "connection.connect_tcp.started":"tcp_start_ms",
            "connection.connect_tcp.complete":"tcp_end_ms",
            "connection.start_tls.started":"tls_start_ms",
            "connection.start_tls.complete":"tls_end_ms",
            "http11.send_request_headers.started":"http_headers_send_start_ms",
            "http2.send_request_headers.started":"http_headers_send_start_ms",
            "http11.send_request_body.complete":"http_request_sent_ms",
            "http2.send_request_body.complete":"http_request_sent_ms",
        }
        if name in names:self.mark(names[name])

    async def head_trace(self,name,_info):
        if name in ("http11.send_request_body.complete","http2.send_request_body.complete"):
            self.mark("head_request_sent_ms")

    def rpc_finished(self,outcome):
        self.rpc_outcome=outcome
        self.mark("head_rpc_end_ms")
        if not self.stage_owned:
            self.finish(outcome)

    def finish(self,outcome):
        if self.finished:return
        self.finished=True
        self.mark("total_ms")
        if outcome not in otel_logs.OUTCOMES:outcome="failed"
        # A sent HTTP request without a connect event observed by httpcore used
        # an existing socket; absence of any transport trace is unknown.
        reused=None
        if self.side=="worker" and "http_request_sent_ms" in self.points:
            reused="tcp_start_ms" not in self.points
        row={"request_ref":self.ref,"side":self.side,"outcome":outcome,"reused":reused,
             **{key:self.points.get(key) for key in FIELDS}}
        line="API LLM timing "+json.dumps(row,separators=(",",":"))
        if self.side=="head":
            # Native's module INFO logger may be filtered by the upstream
            # EngineCore/root logging configuration. This one fixed-field
            # operational record is deliberately independent of that logger.
            try:
                print(line,flush=True)
            except (OSError,ValueError):
                pass
        else:
            logging.getLogger("uvicorn.error").info("%s",line)
        otel_logs.emit_detail("llm" if self.side=="worker" else "cascade",
                             "llm.request.timing.finished",phase=self.side,outcome=outcome,
                             request_ref=self.ref,reused=reused,timing=self.points)
