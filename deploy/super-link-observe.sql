-- Read-only sampling; no API lifespan, event consumption or notification writes.
-- Execute on the migrated PostgreSQL database. Timeout is a failed sample,
-- never a zero backlog. This file does not schedule collection or send alerts.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '5s';
SELECT json_build_object(
    'sampled_at', CURRENT_TIMESTAMP,
    'database', current_database(),
    'legacy_version', (SELECT version_num FROM alembic_version),
    'super_link_version', (SELECT version_num FROM super_link_alembic_version),
    'event_heads', (SELECT count(*) FROM super_link_event_heads),
    'events_bytes_including_indexes', pg_total_relation_size('super_link_events'),
    'heads_bytes_including_indexes', pg_total_relation_size('super_link_event_heads'),
    'unnotified_count', (SELECT count(*) FROM super_link_events WHERE notified_at IS NULL),
    'oldest_unnotified_age_seconds', (
        SELECT coalesce(greatest(0, extract(epoch FROM CURRENT_TIMESTAMP - min(recorded_at))), 0)
        FROM super_link_events WHERE notified_at IS NULL
    ),
    'active_runs', (SELECT count(*) FROM runs WHERE status IN ('queued', 'running'))
) AS observation;
COMMIT;
