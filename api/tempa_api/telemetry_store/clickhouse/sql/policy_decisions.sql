-- kpi: policy_decisions
-- engine: clickhouse
-- title: Policy decisions by policy
-- Tempa's policy decisions per team, policy and decision: friction (ask, deny) and guidance per policy.
-- Read from `tempa_decisions_between` (the decisions rollup for the whole days, `tool_decisions` for the hours
-- at either end, #674): the same counts as `tool_decisions` with origin 'tempa'.
-- Parameters: {tenant:String}, {paths:Array(String)}, {from:DateTime}, {to:DateTime}, {harness:String} (the
-- harness whose hook decided, or '' for all of them; TEMPA-136)
SELECT
    team,
    policy_id,
    decision,
    sum(decisions) AS decisions
FROM tempa_decisions_between(since = {from:DateTime}, until = {to:DateTime})
WHERE tenant = {tenant:String}
  AND team != ''
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND ({harness:String} = '' OR harness = {harness:String})
GROUP BY team, policy_id, decision
ORDER BY team, policy_id, decision
