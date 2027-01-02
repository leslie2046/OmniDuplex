"""Read-only, issuer-scoped physical lease lookup for operators inside the Console API image."""
import argparse
import json
from pathlib import Path
import re
import sys

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from .config import Settings
from .lifecycle import scope
from .models import RealtimeSession

plugins = Path(__file__).resolve().parents[3] / "plugins"
if plugins.is_dir():
    sys.path.append(str(plugins))
from omniduplex_native import cluster_config as cfg, cluster_routes as routes


def lookup(db, settings, *, pipeline=None, node=None, ref=None, include_ended=False, limit=30):
    if (pipeline is not None and pipeline not in cfg.UNITS or node is not None and not cfg.NAME.fullmatch(node)
            or ref is not None and not re.fullmatch("[a-f0-9]{32}", ref) or not cfg.positive(limit, 100)):
        raise ValueError("Invalid trace filter")
    allocation = RealtimeSession.native_allocation
    active = (RealtimeSession.ended_at.is_(None) & (RealtimeSession.lease_until > func.clock_timestamp()))
    query = select(RealtimeSession.started_at, RealtimeSession.ended_at, RealtimeSession.lease_until,
                   RealtimeSession.app_id, allocation, active, RealtimeSession.end_reason).where(
                       scope(settings), allocation.is_not(None))
    if not include_ended:
        query = query.where(active)
    if pipeline:
        query = query.where(RealtimeSession.model == pipeline)
    if ref:
        query = query.where(allocation["ref"].as_string() == ref)
    if node:
        query = query.where(text(
            "EXISTS (SELECT 1 FROM jsonb_each(native_allocation -> 'workers') AS worker "
            "WHERE worker.value ->> 'node' = :node)").bindparams(node=node))
    rows = []
    for start, end, deadline, app, plan, live, reason in db.execute(
            query.order_by(RealtimeSession.started_at.desc()).limit(limit)):
        rows.append({**{k: plan.get(k) for k in ("ref", "cluster", "pipeline", "generation", "profile",
                                                "workers", "path", "actual", "fault")},
                     "app_ref": routes.reference(app), "active": bool(live),
                     "end_reason": reason if reason and re.fullmatch("[a-z_]{1,32}", reason) else None,
                     "started_at": start.isoformat(), "ended_at": end.isoformat() if end else None,
                     "lease_until": deadline.isoformat() if deadline else None})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline", choices=cfg.UNITS)
    parser.add_argument("--node")
    parser.add_argument("--ref")
    parser.add_argument("--include-ended", action="store_true")
    parser.add_argument("--limit", type=int, default=30)
    settings = Settings()
    engine = create_engine(settings.database_url.get_secret_value(), hide_parameters=True)
    with Session(engine) as db, db.begin():
        db.execute(text("SET TRANSACTION READ ONLY"))
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        print(json.dumps(lookup(db, settings, **vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
