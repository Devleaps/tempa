-- query: my_decisions
-- engine: clickhouse
-- title: My decisions
-- Tempa's own decisions (`tool_decisions` with origin `tempa`), read from `events` for the `decision_reason`
-- attribute the CLI adds since TEMPA-259 (kept only where the repo's profile turns on tool details), so the
-- deployed views need no change. Same rows, time and policy ids as the view. `at` keeps microseconds: it is part
-- of the decision's id.
-- Parameters: {tenant:String}, {user:String}, {from:DateTime}, {to:DateTime}, {limit:UInt32}
SELECT
    toString(toDateTime64(ts, 6, 'UTC')) AS at,
    session_id,
    node,
    team,
    harness,
    attributes['tool_name'] AS tool_name,
    attributes['decision'] AS decision,
    arrayFilter(x -> x != '', if(startsWith(attributes['policy_ids'], '['),
        JSONExtract(attributes['policy_ids'], 'Array(String)'), splitByChar(',', attributes['policy_ids'])))
        AS policy_ids,
    attributes['decision_reason'] AS reason,
    user_hash
FROM events
WHERE tenant = {tenant:String}
  AND event = 'policy.decision'
  AND user_hash = {user:String}
  AND attributes['decision'] IN ('deny', 'ask')
  AND ts >= {from:DateTime}
  AND ts < {to:DateTime}
ORDER BY ts DESC
LIMIT {limit:UInt32}
