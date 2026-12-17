"""The collector and ClickHouse deploy files agree with each other and with the ingest code."""

import re
from pathlib import Path
from typing import Any

import yaml

from tempa_api.telemetry.processing import CONTENT_KEYS, FLAG_KEYS, SHAPE

DEPLOY = Path(__file__).parents[2] / "deploy"


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text())


def test_helm_values_and_compose_config_are_the_same_collector() -> None:
    compose = load(DEPLOY / "otel-collector" / "config.yaml")
    helm = load(DEPLOY / "otel-collector" / "values.yaml")
    assert helm["alternateConfig"] == compose


def test_collector_config() -> None:
    config = load(DEPLOY / "otel-collector" / "config.yaml")
    http = config["receivers"]["otlp"]["protocols"]
    assert set(http) == {"http"}
    assert http["http"]["auth"]["authenticator"] == "bearertokenauth"
    assert config["extensions"]["bearertokenauth"]["token"] == "${env:TEMPA_COLLECTOR_TOKEN}"
    pipelines = config["service"]["pipelines"]
    # Traces: GitHub Copilot exports spans and metrics, no logs (TEMPA-165).
    assert set(pipelines) == {"logs", "metrics", "traces"}
    for pipeline in pipelines.values():
        assert pipeline["receivers"] == ["otlp"]
        assert pipeline["exporters"] == ["clickhouse"]
        assert "filter/unstamped" in pipeline["processors"]
    assert "transform/content" in pipelines["logs"]["processors"]
    assert "transform/content" in pipelines["traces"]["processors"]
    filters = config["processors"]["filter/unstamped"]
    assert filters["trace_conditions"] == filters["log_conditions"] == filters["metric_conditions"]


def statements(statements_key: str) -> list[str]:
    config = load(DEPLOY / "otel-collector" / "config.yaml")
    found: list[str] = config["processors"]["transform/content"][statements_key]
    return found


def backstop(statements_key: str) -> set[str]:
    """The keys the backstop's one `delete_matching_keys` deletes whatever their value."""
    [statement] = [st for st in statements(statements_key) if st.startswith("delete_matching_keys(")]
    pattern = re.search(r'"\^\((.*)\)\$"', statement)
    assert pattern
    return set(pattern.group(1).split("|"))


def test_collector_content_backstop_covers_the_content_keys() -> None:
    """Claude Code's content arrives as log attributes, Copilot's as GenAI span attributes."""
    logs = {k for k in CONTENT_KEYS if not k.startswith("gen_ai.")}
    assert backstop("log_statements") == logs - FLAG_KEYS
    assert backstop("trace_statements") == {k for k in CONTENT_KEYS if k.startswith("gen_ai.")}


def test_collector_content_backstop_keeps_a_yes_or_no_in_a_flag_key() -> None:
    """#648: an `error` message is a tool detail, but the tempa CLI's `error: true` is not."""
    condition = 'resource.attributes["tempa.content"] != "true"'
    for key in FLAG_KEYS:
        expected = (
            f'delete_key(log.attributes, "{key}") where {condition} and not IsBool(log.attributes["{key}"])'
        )
        assert expected in statements("log_statements")


def test_collector_backstop_keeps_a_command_shape_only_in_its_format() -> None:
    """#679: the collector drops a `command_shape` outside ingest's format too, with the same regex."""
    [statement] = [st for st in statements("log_statements") if '"command_shape"' in st]
    assert statement.startswith('delete_key(log.attributes, "command_shape") where ')
    pattern = re.search(r'IsMatch\(log\.attributes\["command_shape"\], "(.*)"\)$', statement)
    assert pattern and pattern.group(1) == f"^(?:{SHAPE.pattern})$"
    assert "\\" not in pattern.group(1)


def merged(base: Any, overlay: Any) -> Any:
    """Two collector config files as the collector merges them (`--config` twice): maps merge, the rest is
    replaced."""
    if isinstance(base, dict) and isinstance(overlay, dict):
        return {
            k: merged(base[k], overlay[k]) if k in base and k in overlay else overlay.get(k, base.get(k))
            for k in base | overlay
        }
    return overlay


EXPORTERS = DEPLOY / "otel-collector" / "exporters"


def test_the_clickhouse_config_is_the_forwarding_guard_plus_the_clickhouse_exporter() -> None:
    """TEMPA-330: config.yaml (dev and prd) is forward.yaml + exporters/clickhouse.yaml: one guard."""
    forward = load(DEPLOY / "otel-collector" / "forward.yaml")
    assert merged(forward, load(EXPORTERS / "clickhouse.yaml")) == load(
        DEPLOY / "otel-collector" / "config.yaml"
    )
    assert "exporters" not in forward and "pipelines" not in forward["service"]


def test_every_exporter_file_keeps_the_guard_in_its_own_pipelines() -> None:
    """Each product's file adds pipelines named after it with the base pipelines' receivers and processors, so
    several files go together and no product gets what the guard drops."""
    base = load(DEPLOY / "otel-collector" / "config.yaml")["service"]["pipelines"]
    files = sorted(EXPORTERS.glob("*.yaml"))
    assert {f.stem for f in files} == {
        "clickhouse",
        "azuremonitor",
        "elasticsearch",
        "datadog",
        "grafana",
        "splunk",
    }
    names: set[str] = set()
    for path in files:
        overlay = load(path)
        assert set(overlay) == {"exporters", "service"}, path.name
        for name, pipeline in overlay["service"]["pipelines"].items():
            signal = name.split("/")[0]
            assert (pipeline["receivers"], pipeline["processors"]) == (
                base[signal]["receivers"],
                base[signal]["processors"],
            ), (path.name, name)
            assert set(pipeline["exporters"]) <= set(overlay["exporters"]), (path.name, name)
            assert name not in names, name
            names.add(name)
        assert {n.split("/")[0] for n in overlay["service"]["pipelines"]} == {"logs", "metrics", "traces"}


def test_images_are_pinned() -> None:
    helm = load(DEPLOY / "otel-collector" / "values.yaml")
    assert re.fullmatch(r"\d+\.\d+\.\d+", helm["image"]["tag"])
    compose = load(DEPLOY.parent / "docker-compose.yml")
    images = {name: svc["image"] for name, svc in compose["services"].items() if "image" in svc}
    assert images["otel-collector"] == f"otel/opentelemetry-collector-contrib:{helm['image']['tag']}"
    for name in ("clickhouse", "clickhouse-init"):
        assert re.fullmatch(r"clickhouse/clickhouse-server:\d+\.\d+\.\d+\.\d+", images[name])


def test_views_and_retention() -> None:
    sql = (DEPLOY / "clickhouse" / "views.sql").read_text()
    views = set(re.findall(r"CREATE OR REPLACE VIEW (\w+)", sql))
    assert {"sessions", "tool_decisions", "token_usage", "profile_syncs", "genai_spans"} <= views
    ttl_tables = set(re.findall(r"ALTER TABLE (\w+) MODIFY TTL", sql))
    assert ttl_tables == {*TENANT_TABLES, TRACE_ID_INDEX}
    alters = "\n".join(re.findall(r"ALTER TABLE \w+ MODIFY TTL[^;]+;", sql))
    assert alters.count("ResourceAttributes['tempa.retention_days']") == len(TENANT_TABLES)


ROLLUPS = {"rollup_session_days", "rollup_decision_days", "rollup_ask_calls", "rollup_answer_calls"}

# Materialized views whose definition was wrong: views.sql drops them, and their successor has a new name
# (#679: `rollup_answer_calls_logs` kept Claude Code's `source` hook decisions as answers).
RETIRED_VIEWS = {"rollup_answer_calls_logs"}


def test_the_rollups_are_created_once_and_expire_with_their_rows() -> None:
    """#674: re-applying views.sql (the PostSync Job, every deploy) never replaces a rollup or its views, and
    never backfills; each rollup row keeps the retention of its raw rows. The only drops are of retired
    materialized views, never a table, and a retired name is never created again."""
    sql = (DEPLOY / "clickhouse" / "views.sql").read_text()
    assert set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql)) == ROLLUPS
    assert "CREATE TABLE " not in sql.replace("CREATE TABLE IF NOT EXISTS", "")
    assert "MATERIALIZED VIEW " not in sql.replace("CREATE MATERIALIZED VIEW IF NOT EXISTS", "")
    assert "POPULATE" not in sql and "INSERT INTO" not in sql
    assert set(re.findall(r"DROP VIEW IF EXISTS (\w+);", sql)) == RETIRED_VIEWS
    assert sql.count("DROP ") == len(RETIRED_VIEWS)
    assert not RETIRED_VIEWS & {name for name, _, _ in materialized_views(sql)}
    for table in ROLLUPS:
        body = re.search(rf"CREATE TABLE IF NOT EXISTS {table}\n\((.*?)\n\)\n(.*?);", sql, re.S)
        assert body, table
        assert "retention_days UInt16" in body.group(1) and "retention_kind" in body.group(1)
        assert "TTL toDateTime(day) + toIntervalDay(retention_days)" in body.group(2)
        assert "PARTITION BY day" in body.group(2)


def materialized_views(sql: str) -> list[tuple[str, str, str]]:
    return re.findall(
        r"CREATE MATERIALIZED VIEW IF NOT EXISTS (\w+) TO (\w+) AS\n(SELECT\n.*?);\n", sql, re.S
    )


def test_the_backfill_runs_the_materialized_views_own_selects() -> None:
    """deploy/clickhouse/backfill-rollups.sql recomputes the days before today with the SELECT of each
    materialized view, verbatim, so the two cannot drift apart."""
    sql = (DEPLOY / "clickhouse" / "views.sql").read_text()
    backfill = (DEPLOY / "clickhouse" / "backfill-rollups.sql").read_text()
    views = materialized_views(sql)
    assert {table for _, table, _ in views} == ROLLUPS and len(views) == 7
    for name, table, select in views:
        insert = rf"-- {name}\nINSERT INTO {table} \((.*?)\)\nSELECT \1\n"
        block = re.search(insert + r"FROM\n\(\n(.*?)\n\)\nWHERE day < today\(\);", backfill, re.S)
        assert block, name
        assert block.group(2) == select, name
    for table in ROLLUPS:
        assert f"ALTER TABLE {table} DELETE WHERE day < today() SETTINGS mutations_sync = 2;" in backfill


# The tables that carry the tenant; the exporter's trace-id index next to otel_traces does not (TEMPA-165).
TENANT_TABLES = {
    "otel_logs",
    "otel_traces",
    "otel_metrics_sum",
    "otel_metrics_gauge",
    "otel_metrics_histogram",
    "otel_metrics_exponential_histogram",
    "otel_metrics_summary",
}
TRACE_ID_INDEX = "otel_traces_trace_id_ts"


def test_tenant_row_policies_cover_every_table_and_view() -> None:
    """TEMPA-054: the reader is bound to one tenant on every otel_* table, and the views read as the invoker
    so the policies apply through them. A table without a tenant is not readable at all."""
    sql = (DEPLOY / "clickhouse" / "views.sql").read_text()
    policies = re.findall(
        r"CREATE ROW POLICY OR REPLACE tempa_tenant ON (\w+) FOR SELECT\s+USING (.+?)\s+TO (\w+);", sql, re.S
    )
    assert {table for table, _, _ in policies} == TENANT_TABLES | ROLLUPS
    assert f"REVOKE SELECT ON tempa.{TRACE_ID_INDEX} FROM tempa_reader;" in sql
    for name, _, _ in materialized_views(sql):
        assert f"REVOKE SELECT ON tempa.{name} FROM tempa_reader;" in sql
    for table, condition, user in policies:
        assert user == "tempa_reader"
        assert "getSettingOrDefault('SQL_tempa_tenant', '')" in condition
        tenant = "tenant" if table in ROLLUPS else "ResourceAttributes['tempa.tenant']"
        assert f"{tenant} != ''" in condition and f"{tenant} = getSettingOrDefault" in condition
    views = re.findall(r"CREATE OR REPLACE VIEW (\w+)( SQL SECURITY INVOKER)? AS", sql)
    assert views and all(invoker for _, invoker in views)
