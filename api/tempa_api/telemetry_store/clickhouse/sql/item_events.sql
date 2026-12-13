-- query: item_events
-- engine: clickhouse
-- title: Work item events
-- Every event of the given sessions since {since}, oldest first, with the attributes the work item log shows
-- (TEMPA-049). Never prompt text or tool parameters: only names, decisions, steps, timings and cost.
-- tempa-api keeps the events in the stretches that belong to the item and names `named` people.
-- Parameters: {tenant:String}, {paths:Array(String)}, {sessions:Array(String)}, {since:DateTime}
SELECT
    toString(ts) AS at,
    session_id,
    event,
    user_hash,
    work_board,
    node,
    team,
    profile_version,
    attributes['tool_name'] AS tool,
    attributes['decision'] AS verdict,
    attributes['source'] AS origin_source,
    attributes['policy_ids'] AS policies,
    attributes['step'] AS step_id,
    attributes['sub_step'] AS sub_step_id,
    attributes['key'] AS item_key,
    attributes['url'] AS item_url,
    attributes['title'] AS item_title,
    attributes['tracker'] AS item_tracker,
    attributes['success'] AS success,
    attributes['duration_ms'] AS duration_ms,
    attributes['model'] AS model,
    attributes['cost_usd'] AS cost_usd,
    attributes['status_code'] AS status_code
FROM events
WHERE tenant = {tenant:String}
  AND session_id IN {sessions:Array(String)}
  AND ts >= {since:DateTime}
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
ORDER BY ts
LIMIT 5001
