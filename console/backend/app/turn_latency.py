"""One gateway first-packet sample per reliably linked completed turn."""
from sqlalchemy import case, false, func, select

from .models import RealtimeResponse


def completed_turn_latency(scope):
    """Scope contains authorized session ids; do NOT prefilter responses by time/status.

    All response fragments of an input contribute actual first packets, including
    cancelled prefixes. Only the latest terminal observation decides eligibility.
    Historical unlinked responses remain independent (cannot reconstruct turns).
    A new tool-pending terminal observation is not a completed turn; legacy
    observations without a flag keep their recorded terminal semantics.
    """
    r = RealtimeResponse
    key = (r.session_id, r.input_ref, case((r.input_ref.is_(None), r.id)))
    observed = select(
        r.session_id, r.ended_at, r.status,
        func.coalesce(r.trace_detail["turn_pending"].as_boolean(), false()).label("pending"),
        func.min(r.ttft_ms).over(partition_by=key).label("ttft_ms"),
        func.min(r.ttfa_ms).over(partition_by=key).label("ttfa_ms"),
        func.row_number().over(partition_by=key,
                               order_by=(r.ended_at.desc(), r.started_at.desc(), r.id.desc())).label("latest"),
    ).join(scope, scope.c.id == r.session_id).subquery()
    return select(observed.c.session_id, observed.c.ended_at,
                  observed.c.ttft_ms, observed.c.ttfa_ms).where(
                      observed.c.latest == 1, observed.c.status == "completed",
                      ~observed.c.pending).subquery()
