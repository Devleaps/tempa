-- query: team_active
-- engine: clickhouse
-- title: Active developers per team
-- Developers with a harness session in [{from}, {to}), per team: counts only, never a pseudonym (a partner's
-- overview of a client, TEMPA-281). Sessions are read from a day before {from} on, as in active_use.sql.
-- Parameters: {tenant:String}, {from:DateTime}, {to:DateTime}
SELECT team, uniqExact(user_hash) AS active_developers
FROM sessions_rollup_since(since = {from:DateTime} - INTERVAL 1 DAY)
WHERE tenant = {tenant:String}
  AND team != ''
  AND started_at >= {from:DateTime}
  AND started_at < {to:DateTime}
GROUP BY team
