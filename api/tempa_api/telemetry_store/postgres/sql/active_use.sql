-- kpi: active_use
-- engine: postgres-telemetry
-- Developers with a session per team and week (its Monday), sessions read from :since (a day before :from),
-- each counted in the week of its first activity since then. As the ClickHouse store's active_use.sql.
WITH {sessions}
SELECT
    team,
    to_char(date_trunc('week', started_at AT TIME ZONE 'UTC'), 'YYYY-MM-DD') AS week,
    count(DISTINCT user_hash) AS active_developers,
    count(*) AS sessions
FROM sessions
WHERE team <> ''
  AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
  AND started_at >= :from
  AND started_at < :to
  AND (:harness = '' OR harness = :harness)
GROUP BY team, week
ORDER BY team COLLATE "C", week
