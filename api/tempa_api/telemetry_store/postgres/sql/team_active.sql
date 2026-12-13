-- query: team_active
-- engine: postgres-telemetry
-- Developers with a session in [:from, :to) per team in the whole tenant (sessions from :since, a day before).
WITH {sessions}
SELECT team, count(DISTINCT user_hash) AS active_developers
FROM sessions
WHERE team <> '' AND started_at >= :from AND started_at < :to
GROUP BY team
ORDER BY team COLLATE "C"
