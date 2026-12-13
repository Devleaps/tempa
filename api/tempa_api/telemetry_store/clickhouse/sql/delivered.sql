-- query: delivered
-- engine: clickhouse
-- title: Delivered
-- Work items that first reached the deliver step in [{from}, {to}): the item, the team, when it was first seen,
-- its step changes up to delivery, the sessions and people (pseudonym, row visibility, node).
-- tempa-api names `named` people and adds the sessions' cost; the API never returns a pseudonym.
-- Parameters: {tenant:String}, {paths:Array(String)}, {from:DateTime}, {to:DateTime},
-- {window:DateTime} (how far back to look for an item's first event, steps and first delivery, as items.sql)
-- An item first delivered before {window} and delivered again in the period counts as delivered in it.
SELECT
    k.key AS key,
    anyIf(k.url, k.url != '') AS url,
    anyIf(k.title, k.title != '') AS title,
    anyIf(k.tracker, k.tracker != '') AS tracker,
    any(k.team) AS team,
    toString(min(k.ts)) AS first_at,
    toString(any(d.delivered_at)) AS delivered_at,
    groupUniqArray(k.session_id) AS session_ids,
    groupUniqArray((k.user_hash, k.work_board, k.node)) AS people,
    arraySort(
        groupArrayIf((toString(k.ts), k.step, k.sub_step), k.event = 'work.step' AND k.ts <= d.delivered_at)
    ) AS steps
FROM
(
    SELECT *
    FROM work_events
    WHERE tenant = {tenant:String}
      AND key != ''
      AND ts >= {window:DateTime}
      AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
) AS k
INNER JOIN
(
    SELECT key, min(ts) AS delivered_at
    FROM work_events
    WHERE tenant = {tenant:String} AND event = 'work.step' AND step = 'deliver' AND key != ''
      AND ts >= {window:DateTime}
    GROUP BY key
    HAVING delivered_at >= {from:DateTime} AND delivered_at < {to:DateTime}
) AS d ON d.key = k.key
GROUP BY k.key
ORDER BY any(d.delivered_at) DESC
LIMIT 1000
