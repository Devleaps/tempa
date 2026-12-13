from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from tempa_api.db.models import Node, Tenant

EXPECTED_TABLES = {
    "tenants",
    "nodes",
    "repos",
    "members",
    "users",
    "devices",
    "config_versions",
    "assets",
    "assignments",
    "profiles",
    "kill_list",
    "audit_log",
}


def test_first_migration_creates_all_tables(db: Session) -> None:
    tables = set(inspect(db.get_bind()).get_table_names())
    assert tables >= EXPECTED_TABLES


def test_node_paths_are_ltree(db: Session) -> None:
    db.add(Tenant(id="devleaps", name="Devleaps"))
    db.flush()
    root = Node(tenant_id="devleaps", key="devleaps", kind="tenant", name="Devleaps", path="devleaps")
    opco = Node(tenant_id="devleaps", key="opco-nl", kind="opco", name="NL", path="devleaps.opco_nl")
    team = Node(tenant_id="devleaps", key="team-a", kind="team", name="A", path="devleaps.opco_nl.team_a")
    other = Node(tenant_id="devleaps", key="opco-sr", kind="opco", name="SR", path="devleaps.opco_sr")
    db.add_all([root, opco, team, other])
    db.commit()

    subtree = db.scalars(select(Node.key).where(text("path <@ 'devleaps.opco_nl'")).order_by(Node.path)).all()
    assert subtree == ["opco-nl", "team-a"]
