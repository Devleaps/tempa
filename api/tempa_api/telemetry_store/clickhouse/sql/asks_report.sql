-- query: asks_report
-- engine: clickhouse
-- title: Asks per rule and shape
-- One row per rule (the sorted policy ids) and command shape: Tempa's asks in [{from}, {to}) and in the period
-- before it, with the harness's answers (`tempa_asks_between` in deploy/clickhouse/views.sql pairs them, #679).
-- Parameters: {tenant:String}, {paths:Array(String)}, {previous:DateTime}, {from:DateTime}, {to:DateTime},
-- {harness:String}, {limit:UInt32}
SELECT
    arraySort(policy_ids) AS policies,
    command_shape,
    any(tool_name) AS tool_name,
    countIf(at >= {from:DateTime}) AS asks,
    countIf(at < {from:DateTime}) AS previous_asks,
    countIf(at >= {from:DateTime} AND outcome = 'approved') AS approved,
    countIf(at >= {from:DateTime} AND outcome = 'rejected') AS rejected,
    countIf(at >= {from:DateTime} AND outcome = 'abandoned') AS abandoned,
    countIf(at >= {from:DateTime} AND outcome = 'pending') AS pending,
    uniqExactIf(user_hash, at >= {from:DateTime} AND user_hash != '') AS developers,
    uniqExactIf(user_hash, at >= {from:DateTime} AND user_hash != '' AND outcome = 'approved')
        AS approving_developers,
    uniqExactIf(team, at >= {from:DateTime} AND team != '') AS teams
FROM tempa_asks_between(since = {previous:DateTime}, until = {to:DateTime})
WHERE tenant = {tenant:String}
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND ({harness:String} = '' OR harness = {harness:String})
GROUP BY policies, command_shape
HAVING asks > 0
ORDER BY asks DESC, command_shape, policies
LIMIT {limit:UInt32}
