-- The CTE `work`: the tempa CLI's work.item and work.step events of harness sessions since :window, as
-- ClickHouse's `work_events` view reads them (GitHub and GitLab keys in lower case). Included where a query
-- says {work}.
work AS (
    SELECT
        ts, node, node_path, team, user_hash, session_id, work_board, event,
        CASE WHEN coalesce(attributes ->> 'key', '') ~ '^[^#/: ]+/[^#: ]+#[0-9]+$'
             THEN lower(attributes ->> 'key') ELSE coalesce(attributes ->> 'key', '') END AS key,
        coalesce(attributes ->> 'url', '') AS url,
        coalesce(attributes ->> 'title', '') AS title,
        coalesce(attributes ->> 'tracker', '') AS tracker,
        coalesce(attributes ->> 'branch', '') AS branch,
        coalesce(attributes ->> 'cleared', '') = 'true' AS cleared,
        coalesce(attributes ->> 'step', '') AS step,
        coalesce(attributes ->> 'sub_step', '') AS sub_step
    FROM telemetry_logs
    WHERE tenant_id = :tenant
      AND service = 'tempa-cli'
      AND event IN ('work.item', 'work.step')
      AND session_id <> ''
      AND ts >= :window
)
