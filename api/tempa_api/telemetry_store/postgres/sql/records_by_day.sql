-- query: records_by_day
-- engine: postgres-telemetry
-- Telemetry records (log records, spans, metric data points) and the people behind them per UTC day from :first
-- to :last. Pseudonyms only leave the store to be counted.
SELECT
    to_char(day, 'YYYY-MM-DD') AS day,
    sum(n) AS records,
    coalesce(array_agg(DISTINCT u) FILTER (WHERE u <> ''), '{}') AS people
FROM
(
    SELECT (ts AT TIME ZONE 'UTC')::date AS day, user_hash AS u, count(*) AS n
    FROM telemetry_logs WHERE tenant_id = :tenant AND ts >= :start AND ts < :end GROUP BY 1, 2
    UNION ALL
    SELECT (ts AT TIME ZONE 'UTC')::date, user_hash, count(*)
    FROM telemetry_spans WHERE tenant_id = :tenant AND ts >= :start AND ts < :end GROUP BY 1, 2
    UNION ALL
    SELECT (ts AT TIME ZONE 'UTC')::date, user_hash, count(*)
    FROM telemetry_metrics WHERE tenant_id = :tenant AND ts >= :start AND ts < :end GROUP BY 1, 2
) AS per_table
GROUP BY day
ORDER BY day
