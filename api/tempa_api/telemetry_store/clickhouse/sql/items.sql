-- query: items
-- engine: clickhouse
-- title: Work items
-- Work items (by key) with work events in [{from}, {to}) that were not delivered before {from}: the item, the
-- team, its latest step and sub-step and since when, when it first reached the deliver step, the sessions and
-- people (pseudonym, row visibility, node). The kanban view of the work board (TEMPA-047).
-- tempa-api names `named` people and marks items with a live session; the API never returns a pseudonym.
-- Parameters: {tenant:String}, {paths:Array(String)}, {from:DateTime}, {to:DateTime},
-- {window:DateTime} (how far back to look for an item's first event and step)
SELECT
    key,
    -- Output names differ from the columns: ClickHouse would read a same-named alias inside the other aggregates.
    argMaxIf(url, ts, url != '') AS item_url,
    argMaxIf(title, ts, title != '') AS item_title,
    argMaxIf(tracker, ts, tracker != '') AS item_tracker,
    argMax(team, ts) AS item_team,
    toString(min(ts)) AS first_at,
    toString(max(ts)) AS last_at,
    argMaxIf(step, ts, event = 'work.step') AS latest_step,
    argMaxIf(sub_step, ts, event = 'work.step') AS latest_sub_step,
    toString(maxIf(ts, event = 'work.step')) AS step_at,
    toString(minIf(ts, event = 'work.step' AND step = 'deliver')) AS delivered_at,
    groupUniqArray(session_id) AS session_ids,
    groupUniqArray((user_hash, work_board, node)) AS people
FROM work_events
WHERE tenant = {tenant:String}
  AND key != ''
  AND ts >= {window:DateTime}
  AND ts < {to:DateTime}
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
GROUP BY key
HAVING max(ts) >= {from:DateTime}
   AND (countIf(event = 'work.step' AND step = 'deliver') = 0
        OR minIf(ts, event = 'work.step' AND step = 'deliver') >= {from:DateTime})
ORDER BY max(ts) DESC
LIMIT 500
