-- query: policy_sessions
-- engine: clickhouse
-- title: Sessions with a decision of one policy
-- The sessions in scope where one Tempa policy decided a tool call in the period: the work board's policy
-- filter, so a decision count on the dashboard opens the work behind it. '(none)' is a decision no policy
-- made, as the policy_decisions KPI names it.
-- Parameters: {tenant:String}, {paths:Array(String)}, {from:DateTime}, {to:DateTime}, {policy:String}
SELECT DISTINCT session_id
FROM tool_decisions
WHERE tenant = {tenant:String}
  AND origin = 'tempa'
  AND session_id != ''
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND ts >= {from:DateTime}
  AND ts < {to:DateTime}
  AND if({policy:String} = '(none)', empty(policy_ids), has(policy_ids, {policy:String}))
LIMIT 50000
