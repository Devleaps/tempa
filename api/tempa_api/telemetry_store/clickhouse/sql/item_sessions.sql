-- query: item_sessions
-- engine: clickhouse
-- title: Work item sessions
-- The work.item events since {since} of every session in scope that worked on {key} since then: when each
-- session switched to which item. tempa-api cuts each session into the stretches that belong to {key} (TEMPA-049,
-- the work item log).
-- Parameters: {tenant:String}, {paths:Array(String)}, {key:String}, {since:DateTime}
-- A join, not `IN (subquery)`: ClickHouse fails on a subquery set over these views ("Not-ready Set").
SELECT w.session_id AS session_id, toString(w.ts) AS at, w.key AS item_key, w.cleared AS cleared
FROM work_events AS w
INNER JOIN
(
    SELECT DISTINCT session_id
    FROM work_events
    WHERE tenant = {tenant:String}
      AND key = {key:String}
      AND ts >= {since:DateTime}
      AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
) AS s ON s.session_id = w.session_id
WHERE w.tenant = {tenant:String} AND w.event = 'work.item' AND w.ts >= {since:DateTime}
ORDER BY w.session_id, w.ts
LIMIT 10000
