-- query: asks_report
-- engine: postgres-telemetry
-- Tempa's asks per rule (the sorted policy ids) and command shape in [:from, :to) and [:previous, :from), each
-- paired with the developer's answer: the harness's own decision in the same session from 5 seconds before to
-- 15 minutes after the ask, on the same tool call (an id) or else the same tool name, the first one, an id over a
-- name; without one `pending` while the 15 minutes run, else `abandoned`. As ClickHouse's `tempa_asks_between`.
WITH asks AS (
    SELECT row_number() OVER () AS ask_id, ts AS at, node_path, team, harness, user_hash, session_id,
        coalesce(attributes ->> 'tool_name', '') AS tool_name,
        coalesce(attributes ->> 'tool_use_id', '') AS tool_use_id,
        ARRAY(SELECT x FROM unnest(policy_ids) AS x ORDER BY x COLLATE "C") AS policies,
        coalesce(attributes ->> 'command_shape', '') AS command_shape
    FROM telemetry_logs
    WHERE tenant_id = :tenant AND event = 'policy.decision' AND decision = 'ask'
      AND ts >= :previous AND ts < :to
),
answers AS (
    SELECT ts AS at, session_id,
        coalesce(nullif(attributes ->> 'tool_name', ''), attributes ->> 'function_name', '') AS tool_name,
        coalesce(nullif(attributes ->> 'call_id', ''), attributes ->> 'tool_use_id', '') AS call_id,
        CASE
            WHEN lower(coalesce(attributes ->> 'source', '')) = 'user_abort' OR decision = 'abort' THEN 'abandoned'
            WHEN decision IN ('accept', 'approved', 'approved_for_session', 'modify')
                 OR starts_with(decision, 'approved') THEN 'approved'
            ELSE 'rejected'
        END AS answer
    FROM telemetry_logs
    WHERE tenant_id = :tenant
      AND event IN ('claude_code.tool_decision', 'codex.tool_decision', 'gemini_cli.tool_call')
      AND session_id <> '' AND session_id IN (SELECT session_id FROM asks)
      AND decision <> '' AND decision <> 'auto_accept'
      AND lower(coalesce(attributes ->> 'source', '')) NOT IN ('config', 'hook')
      AND ts >= CAST(:previous AS timestamptz) - interval '5 seconds'
      AND ts < CAST(:to AS timestamptz) + interval '15 minutes'
),
answered AS (
    SELECT DISTINCT ON (a.ask_id) a.ask_id, h.answer
    FROM asks AS a
    JOIN answers AS h ON h.session_id = a.session_id
    WHERE h.at >= a.at - interval '5 seconds' AND h.at <= a.at + interval '15 minutes'
      AND ((a.tool_use_id <> '' AND h.call_id = a.tool_use_id)
           OR ((a.tool_use_id = '' OR h.call_id = '') AND h.tool_name = a.tool_name))
    ORDER BY a.ask_id, CASE WHEN a.tool_use_id <> '' AND h.call_id = a.tool_use_id THEN 1 ELSE 2 END, h.at
),
paired AS (
    SELECT a.*,
        coalesce(
            x.answer, CASE WHEN a.at > now() - interval '15 minutes' THEN 'pending' ELSE 'abandoned' END
        ) AS outcome
    FROM asks AS a
    LEFT JOIN answered AS x ON x.ask_id = a.ask_id
)
SELECT
    policies,
    command_shape,
    min(tool_name) AS tool_name,
    count(*) FILTER (WHERE at >= :from) AS asks,
    count(*) FILTER (WHERE at < :from) AS previous_asks,
    count(*) FILTER (WHERE at >= :from AND outcome = 'approved') AS approved,
    count(*) FILTER (WHERE at >= :from AND outcome = 'rejected') AS rejected,
    count(*) FILTER (WHERE at >= :from AND outcome = 'abandoned') AS abandoned,
    count(*) FILTER (WHERE at >= :from AND outcome = 'pending') AS pending,
    count(DISTINCT user_hash) FILTER (WHERE at >= :from AND user_hash <> '') AS developers,
    count(DISTINCT user_hash) FILTER (WHERE at >= :from AND user_hash <> '' AND outcome = 'approved')
        AS approving_developers,
    count(DISTINCT team) FILTER (WHERE at >= :from AND team <> '') AS teams
FROM paired
WHERE EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
  AND (:harness = '' OR harness = :harness)
GROUP BY policies, command_shape
HAVING count(*) FILTER (WHERE at >= :from) > 0
ORDER BY asks DESC, command_shape COLLATE "C", policies COLLATE "C"
LIMIT :limit
