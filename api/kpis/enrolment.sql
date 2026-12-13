-- kpi: enrolment
-- engine: postgres
-- title: Enrolment and live config
-- Share of a team's known developers with an enrolled device (logged in, not revoked, heartbeat within the
-- stale window), and the share of those devices whose profile is the live config version.
-- Known developers: users whose default team is the team (synced from Entra groups at login; SCIM later).
-- Parameters: :tenant, :paths (text[] of ltree paths in scope), :since (stale cut-off), :live_version
WITH team_users AS (
    SELECT u.id AS user_id, n.key AS team, n.path AS team_path
    FROM users u
    JOIN nodes n ON n.id = u.default_node_id
    WHERE u.tenant_id = :tenant
      AND n.path <@ ANY (CAST(:paths AS ltree[]))
),
active_devices AS (
    SELECT d.user_id, d.profile_version
    FROM devices d
    WHERE d.revoked_at IS NULL AND d.last_seen_at >= :since
)
SELECT
    t.team,
    count(DISTINCT t.user_id) AS developers,
    count(DISTINCT a.user_id) AS enrolled,
    count(DISTINCT a.user_id) FILTER (WHERE a.profile_version = :live_version) AS in_sync
FROM team_users t
LEFT JOIN active_devices a ON a.user_id = t.user_id
GROUP BY t.team
ORDER BY t.team
