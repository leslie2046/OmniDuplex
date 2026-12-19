"""Consolidate application and gateway service identifiers into cascade."""
from alembic import op

revision = "0040"
down_revision = "0039"
OLD = "'cascade-local', 'cascade-api'"


def upgrade():
    # Admission and maintenance must be quiescent during this mode contract change.
    # Aborting needs a source decision and is safer than silently invalidating a live lease.
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM realtime_sessions WHERE ended_at IS NULL
                AND lease_until > clock_timestamp() AND model IN ('cascade-local','cascade-api'))
          THEN RAISE EXCEPTION 'Drain cascade session leases before upgrading'; END IF;
          IF EXISTS (SELECT 1 FROM rolling_jobs WHERE service IN ('cascade-local','cascade-api')
                AND state NOT IN ('completed','failed','stopped'))
          THEN RAISE EXCEPTION 'Resolve cascade rolling jobs before upgrading'; END IF;
          IF EXISTS (SELECT 1 FROM stage_operations WHERE service IN ('cascade-local','cascade-api')
                AND state IN ('submitting','running','unknown','restart_returned'))
          THEN RAISE EXCEPTION 'Resolve cascade stage operations before upgrading'; END IF;
        END $$;
    """)
    op.drop_constraint("apps_model_check", "apps", type_="check")
    # A legacy externally configured mode with no binding couldn't connect;
    # do not turn it into a local app that suddenly starts serving requests.
    op.execute("UPDATE apps SET enabled = false WHERE model = 'cascade-api' AND provider_model_id IS NULL")
    op.execute(f"UPDATE apps SET model = 'cascade', version = version + 1 WHERE model IN ({OLD})")
    op.create_check_constraint("apps_model_check", "apps", "model IN ('cascade','minicpm-o','aura')")
    op.execute(f"UPDATE realtime_sessions SET model = 'cascade' WHERE model IN ({OLD})")
    # Combine the admission gates conservatively. Existing per-endpoint gates
    # don't use either public name and remain unchanged.
    op.execute(f"""
        INSERT INTO service_maintenance(issuer_ref, service, paused, version, updated_at)
        SELECT issuer_ref,'cascade',bool_or(paused),max(version)+1,max(updated_at)
          FROM service_maintenance WHERE service IN ({OLD}) GROUP BY issuer_ref
    """)
    op.execute(f"DELETE FROM service_maintenance WHERE service IN ({OLD})")
    # Use the stricter values if both old modes had individually tuned
    # thresholds, avoiding a silently relaxed policy after consolidation.
    op.execute(f"""
        INSERT INTO inference_alert_policies(issuer_ref, service, version, gpu_percent, ttfa_ms,
                                            failure_percent, min_samples, consecutive)
        SELECT issuer_ref,'cascade',max(version)+1,min(gpu_percent),min(ttfa_ms),
               min(failure_percent),min(min_samples),min(consecutive)
          FROM inference_alert_policies WHERE service IN ({OLD}) GROUP BY issuer_ref
    """)
    op.execute(f"DELETE FROM inference_alert_policies WHERE service IN ({OLD})")
    for table in ("inference_alert_events", "stage_operations", "rolling_jobs"):
        op.execute(f"UPDATE {table} SET service = 'cascade' WHERE service IN ({OLD})")
    # Active observations were keyed by two former services. Historical
    # alert events stay available; start evaluating new consolidated states
    # instead of showing permanently stale active alerts.
    op.execute(f"DELETE FROM inference_alert_states WHERE service IN ({OLD})")


def downgrade():
    # A unified gate/policy cannot reconstruct the pre-upgrade identities,
    # differing thresholds or the original enabled flag of unbound API apps.
    raise RuntimeError("Restore the pre-upgrade database backup and configuration to roll back")
