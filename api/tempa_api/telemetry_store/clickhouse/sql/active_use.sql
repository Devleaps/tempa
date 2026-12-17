-- kpi: active_use
-- engine: clickhouse
-- title: Active use
-- Developers with at least one harness session per week, per team. tempa-api divides by the team's
-- known developers (Postgres) to get the share. Only counts leave this query, never pseudonyms.
-- Sessions are read from a day before {from} on (`sessions_rollup_since`: the per-day session rollup, with the
-- same rows as `sessions_since`, #674): a session counts in the week of its first activity since then, so one
-- resumed after a pause of more than a day counts again in the period it was resumed in.
-- Parameters: {tenant:String}, {paths:Array(String)} (dotted node key paths in scope), {from:DateTime},
-- {to:DateTime}, {harness:String} (one harness, or '' for all of them; TEMPA-136)
SELECT
    team,
    toString(toMonday(started_at)) AS week,
    uniqExact(user_hash) AS active_developers,
    count() AS sessions
FROM sessions_rollup_since(since = {from:DateTime} - INTERVAL 1 DAY)
WHERE tenant = {tenant:String}
  AND team != ''
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND started_at >= {from:DateTime}
  AND started_at < {to:DateTime}
  AND ({harness:String} = '' OR harness = {harness:String})
GROUP BY team, week
ORDER BY team, week
