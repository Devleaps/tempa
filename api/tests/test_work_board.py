"""Work board visibility (TEMPA-035): the setting, the stamp on every row, and names only for named rows."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, User
from tempa_api.profile import UserContext, resolve, work_board_visibility
from tempa_api.services import publish
from tempa_api.services.users import ensure_tenant
from tempa_api.services.work_board import people_for
from tempa_api.telemetry.processing import Scrubber, process_logs
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_config import load_and_validate
from tempa_config.model import ScalarSetting, parse_settings
from tests import telemetry_samples as s

VALID = Path(__file__).parent / "fixtures" / "config" / "valid"
NAMED = (
    "{ mode: open, value: { visibility: named, "
    "approved_ref: 'https://docs.example.org/doc/dpia-work-board' } }"
)


def work_board(value: object) -> object:
    setting = parse_settings({"work_board": {"mode": "open", "value": value}})["work_board"]
    assert isinstance(setting, ScalarSetting)
    return setting.value


def test_setting_accepts_team_and_named_with_approval() -> None:
    assert work_board({"visibility": "team"}) == {"visibility": "team"}
    named = {"visibility": "named", "approved_ref": "https://docs.example.org/doc/dpia"}
    assert work_board(named) == named


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"visibility": "named"}, "needs approved_ref"),
        ({"visibility": "named", "approved_ref": "  "}, "needs approved_ref"),
        ({"visibility": "everyone"}, "team or named"),
        ({"visibility": "team", "who": "x"}, "must be"),
        ("named", "must be"),
    ],
)
def test_setting_rejects(value: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        work_board(value)


def named_repo(tmp_path: Path) -> Path:
    """The valid fixture with team-platform switched to named."""
    repo = tmp_path / "repo"
    shutil.copytree(VALID, repo)
    node = repo / "nodes" / "opco-nl" / "dept-delivery" / "team-platform" / "node.yaml"
    text = node.read_text()
    assert "settings:\n" in text
    node.write_text(text.replace("settings:\n", f"settings:\n  work_board: {NAMED}\n", 1))
    return repo


def test_resolved_visibility_follows_the_node(tmp_path: Path) -> None:
    model, issues = load_and_validate(named_repo(tmp_path))
    assert issues == [] and model is not None
    now = datetime(2026, 10, 18, tzinfo=UTC)
    platform = resolve(model, version="v", user=UserContext(), repo="github.com/Devleaps/shop", now=now)
    assert platform.node.id == "team-platform"
    assert work_board_visibility(platform.profile) == "named"
    data = resolve(model, version="v", user=UserContext(), repo="github.com/Devleaps/analytics", now=now)
    assert data.node.id == "team-data"
    assert work_board_visibility(data.profile) == "team"


@pytest.mark.parametrize("visibility", ["team", "named"])
def test_every_row_is_stamped_with_the_visibility(visibility: str) -> None:
    claims = s.claims().model_copy(update={"work_board": visibility})
    request = s.claude_code_logs("sess-1", "jane.doe@example.com")
    process_logs(request, Scrubber(claims=claims, salt=tenant_salt(s.PSEUDONYM_SECRET, "devleaps")))
    resource = {kv.key: kv.value.string_value for kv in request.resource_logs[0].resource.attributes}
    assert resource["tempa.work_board"] == visibility


def test_names_only_for_known_pseudonyms(db: Session, settings: Settings) -> None:
    settings.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    ensure_tenant(db, "devleaps")
    jane = User(tenant_id="devleaps", subject="oid-jane", email="jane@example.com", name="Jane Doe")
    piet = User(tenant_id="devleaps", subject="oid-piet", email="piet@example.com", name=None)
    db.add_all([jane, piet])
    db.flush()
    salt = tenant_salt(s.PSEUDONYM_SECRET, "devleaps")
    pj, pp = pseudonymise(salt, str(jane.id)), pseudonymise(salt, str(piet.id))
    found = people_for(db, settings, "devleaps", {pj, pp, "0" * 32})
    assert {k: (v.name, v.email) for k, v in found.items()} == {
        pj: ("Jane Doe", "jane@example.com"),
        pp: ("piet@example.com", "piet@example.com"),
    }
    assert people_for(db, settings, "devleaps", set()) == {}
    settings.telemetry_pseudonym_secret = None
    assert people_for(db, settings, "devleaps", {pj}) == {}


class Source:
    def __init__(self, tree: Path) -> None:
        self.tree = tree

    def head(self, repo: str, branch: str) -> str:
        return "named1"

    def fetch(self, repo: str, sha: str, dest: Path) -> None:
        shutil.copytree(self.tree, dest, dirs_exist_ok=True)

    def set_status(self, *args: object) -> None:
        pass


def test_publish_audit_lists_named_nodes(db: Session, settings: Settings, tmp_path: Path) -> None:
    publish.ingest(
        db,
        settings,
        Source(named_repo(tmp_path)),
        "Devleaps/tempa-config-example",
        "named1",
        "t",
        tenant_id="devleaps",
    )
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None
    assert entry.details["work_board_named"] == [
        {"node": "team-platform", "approved_ref": "https://docs.example.org/doc/dpia-work-board"}
    ]
