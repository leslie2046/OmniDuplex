"""Per-WebSocket ownership of shared cascade responses and client tools."""

from .protocol import pending_semantic_commit

class SharedSession:
    # Fail closed on ambiguous ID reuse, without retaining unbounded payloads.
    LIMIT = 4096

    def __init__(self):
        self.current = None
        self.streaming = False
        self.cancelled = False
        self.pending_create = False
        self.cancel_next = False
        self.responses = set()
        self.seen_calls = set()
        self.calls = {}
        self.submitted = set()
        self.retired = True
        self.abandoned = False

    def _retire_tools(self):
        self.retired = True
        self.abandoned = False
        self.calls.clear()
        self.submitted.clear()

    def upload(self, event):
        kind = event["type"]
        item = event.get("item")
        if kind == "conversation.item.create" and isinstance(item, dict):
            if item.get("type") == "function_call":
                raise ValueError("upstream_owned_call")
            if item.get("type") == "function_call_output":
                cid = item.get("call_id")
                if (not isinstance(cid, str) or not self.calls.get(cid)
                        or cid in self.submitted or not isinstance(item.get("output"), str)):
                    raise ValueError("invalid_function_output")
                self.submitted.add(cid)
            elif item.get("role") == "user":
                self._retire_tools()
        if kind == "input_audio_buffer.commit":
            self.cancel_next = False
            self._retire_tools()
        if kind == "response.create":
            # Gateway-managed MCP continuations use McpRelay.maybe_follow.
            # Client continuations need the entire live batch, exactly once.
            if self.calls and (self.pending_create or self.abandoned
                               or not self.calls.keys() <= self.submitted):
                return False
            self.pending_create = True
            self.cancel_next = False
        if kind in ("response.cancel", "playback.interrupted", "output_audio_buffer.clear"):
            target = event.get("response_id")
            if target is not None and target != self.current:
                return False
            self.cancel_next = self.pending_create and target is None and kind == "response.cancel"
            self.cancelled = True
            self._retire_tools()
        return True

    def _call(self, cid, complete):
        if not isinstance(cid, str) or not cid or len(cid) > 512:
            raise ValueError("invalid_call_id")
        if cid not in self.calls:
            if cid in self.seen_calls or len(self.seen_calls) >= self.LIMIT:
                raise ValueError("ambiguous_call_id")
            self.seen_calls.add(cid)
        self.calls[cid] = complete or self.calls.get(cid, False)

    def download(self, event):
        kind = event["type"]
        response = event.get("response")
        response = response if isinstance(response, dict) else {}
        rid = event.get("response_id") or response.get("id")
        if kind == "overlap.decision" and event.get("reason") in ("text_stop", "text_listen", "text_cancelled"):
            self.pending_create = False
        if kind == "response.created":
            if not isinstance(rid, str) or not rid or len(rid) > 512:
                raise ValueError("missing_response_id")
            if rid in self.responses or len(self.responses) >= self.LIMIT:
                raise ValueError("ambiguous_response_id")
            self.responses.add(rid)
            self._retire_tools()
            self.retired = False
            self.current = rid
            self.streaming = True
            self.cancelled = self.cancel_next
            self.pending_create = False
            self.cancel_next = False
        elif kind == "response.done":
            if not self.streaming or rid != self.current:
                return False
            self.streaming = False
            if self.retired or self.cancelled or response.get("status") != "completed":
                self._retire_tools()
            else:
                for item in response.get("output") or []:
                    if isinstance(item, dict) and item.get("type") == "function_call":
                        self._call(item.get("call_id"), True)
            self.cancelled = False
        elif kind.startswith(("response.output_audio.", "response.output_text.",
                              "response.output_audio_transcript.", "response.output_item.",
                              "response.function_call_arguments.", "response.content_part.")):
            if not self.streaming or self.cancelled or rid != self.current:
                return False
            item = event.get("item")
            item = item if isinstance(item, dict) else {}
            if (kind.startswith("response.function_call_arguments.") or
                    (kind.startswith("response.output_item.") and item.get("type") == "function_call")):
                if self.retired:
                    return False
                cid = event.get("call_id") or item.get("call_id")
                if cid or kind.endswith(".done") and item.get("type") == "function_call":
                    self._call(cid, kind.endswith(".done"))
        elif kind == "input_audio_buffer.committed" and not pending_semantic_commit(event):
            self._retire_tools()
        elif kind == "output_audio_buffer.cleared":
            if rid and rid != self.current:
                return False
            self.cancelled = True
            self._retire_tools()
        elif kind == "duplex.function_call.settled":
            status = event.get("event")
            if isinstance(status, dict) and status.get("state") in ("cancelled", "timed_out", "accepted"):
                cid = status.get("call_id")
                if isinstance(cid, str) and cid in self.calls:
                    # response.done may repeat the item. Keep it consumed.
                    self.submitted.add(cid)
                    if status["state"] != "accepted":
                        self.abandoned = True
        return True
