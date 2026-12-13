"""Ingest quota per tenant (TEMPA-054), on the shared rate limiter (TEMPA-056)."""

from fastapi.testclient import TestClient
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest

from tempa_api.config import get_settings
from tempa_api.main import create_app
from tempa_api.ratelimit import RateLimiter
from tempa_api.telemetry import codec
from tempa_api.telemetry.forwarder import get_forwarder
from tempa_api.telemetry.quota import count_records, ingest_limit
from tests import telemetry_samples as s
from tests.test_telemetry import FakeForwarder, configured_settings


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def take(limiter: RateLimiter, tenant: str, records: int, per_minute: int) -> int | None:
    """The ingest route's use of the limiter: None when the records fit, else the seconds to wait."""
    refusal = limiter.admit([ingest_limit(tenant, per_minute)], cost=records)
    return refusal.retry_after if refusal else None


def test_bucket_admits_a_minute_then_refuses_with_the_wait() -> None:
    clock = Clock()
    quota = RateLimiter(clock)
    assert take(quota, "acme", 50, per_minute=60) is None
    assert take(quota, "acme", 10, per_minute=60) is None
    assert take(quota, "acme", 5, per_minute=60) == 5  # one record a second
    clock.now += 5
    assert take(quota, "acme", 5, per_minute=60) is None
    assert take(quota, "acme", 1, per_minute=60) == 1


def test_buckets_are_per_tenant() -> None:
    quota = RateLimiter(Clock())
    assert take(quota, "acme", 60, per_minute=60) is None
    assert take(quota, "acme", 1, per_minute=60) is not None
    assert take(quota, "devleaps", 60, per_minute=60) is None


def test_refill_is_capped_at_one_minute() -> None:
    clock = Clock()
    quota = RateLimiter(clock)
    assert take(quota, "acme", 60, per_minute=60) is None
    clock.now += 3600
    assert take(quota, "acme", 60, per_minute=60) is None
    assert take(quota, "acme", 1, per_minute=60) is not None


def test_zero_turns_the_limit_off() -> None:
    quota = RateLimiter(Clock())
    for _ in range(10):
        assert take(quota, "acme", 10_000, per_minute=0) is None


def test_a_batch_larger_than_the_bucket_is_admitted_once_full_and_leaves_debt() -> None:
    clock = Clock()
    quota = RateLimiter(clock)
    assert take(quota, "acme", 120, per_minute=60) is None
    assert take(quota, "acme", 1, per_minute=60) == 61  # 60 records of debt plus the one asked for
    clock.now += 61
    assert take(quota, "acme", 1, per_minute=60) is None


def test_a_changed_limit_applies_at_once() -> None:
    clock = Clock()
    quota = RateLimiter(clock)
    assert take(quota, "acme", 10, per_minute=60) is None  # 50 left
    assert take(quota, "acme", 15, per_minute=20) is None  # clamped to 20, 5 left
    assert take(quota, "acme", 15, per_minute=20) is not None
    assert take(quota, "acme", 5, per_minute=600) is None  # 0 left
    clock.now += 1
    assert take(quota, "acme", 10, per_minute=600) is None  # refills at the new 10 a second


def test_count_records() -> None:
    assert count_records(s.claude_code_logs("sess", "a@b.c")) == 3
    metrics = s.claude_code_metrics("sess", "a@b.c")
    points = sum(
        len(m.sum.data_points)
        for rm in metrics.resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
    )
    assert count_records(metrics) == points > 0
    assert count_records(ExportLogsServiceRequest()) == count_records(ExportMetricsServiceRequest()) == 0
    assert count_records(s.copilot_traces("conv", "a@b.c")) == 3


# --- the ingest route ---------------------------------------------------------------------------------------

PROTO = {"Content-Type": codec.PROTOBUF}
LOGS = s.claude_code_logs("sess-1", "jane@example.com").SerializeToString()  # three records


def client_for(forwarder: FakeForwarder, per_minute: int) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: configured_settings(
        telemetry_ingest_per_minute=per_minute
    )
    app.dependency_overrides[get_forwarder] = lambda: forwarder
    return TestClient(app)


def bearer(tenant: str = "devleaps", per_minute: int | None = None) -> dict[str, str]:
    claims = s.claims(tenant=tenant).model_copy(update={"ingest_per_minute": per_minute})
    return {"Authorization": f"Bearer {s.token(claims)}"} | PROTO


def test_over_the_quota_is_429_with_retry_after_and_not_forwarded() -> None:
    forwarder = FakeForwarder()
    client = client_for(forwarder, per_minute=3)
    assert client.post("/v1/otlp/v1/logs", content=LOGS, headers=bearer()).status_code == 200
    refused = client.post("/v1/otlp/v1/logs", content=LOGS, headers=bearer())
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) >= 1
    assert len(forwarder.calls) == 1
    # Another tenant has its own bucket.
    assert client.post("/v1/otlp/v1/logs", content=LOGS, headers=bearer("acme")).status_code == 200


def test_the_tenant_override_in_the_token_wins() -> None:
    client = client_for(FakeForwarder(), per_minute=3)
    for _ in range(5):
        assert (
            client.post("/v1/otlp/v1/logs", content=LOGS, headers=bearer(per_minute=100)).status_code == 200
        )
    unlimited = client_for(FakeForwarder(), per_minute=3)
    for _ in range(5):
        assert (
            unlimited.post("/v1/otlp/v1/logs", content=LOGS, headers=bearer(per_minute=0)).status_code == 200
        )


def test_metrics_count_against_the_same_bucket() -> None:
    forwarder = FakeForwarder()
    client = client_for(forwarder, per_minute=3)
    metrics = s.claude_code_metrics("sess-1", "jane@example.com").SerializeToString()
    assert client.post("/v1/otlp/v1/metrics", content=metrics, headers=bearer()).status_code == 200
    assert client.post("/v1/otlp/v1/logs", content=LOGS, headers=bearer()).status_code == 429
