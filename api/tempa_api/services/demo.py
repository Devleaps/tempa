"""Demo identities on dev (TEMPA-040): fictional developers that log in without Entra.

A demo user is an ordinary user with subject `demo:<id>` and email `<id>@demo.tempa.invalid` (`.invalid` can
never be a real mailbox), bound as developer to their demo team with `source="demo"`, so an Entra sync never
touches them and the reset can find them.
"""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.config import DemoUser, Settings
from tempa_api.db.models import Member, Node, User
from tempa_api.services.accounts import sign_in
from tempa_api.services.users import ensure_tenant

SUBJECT_PREFIX = "demo:"
EMAIL_DOMAIN = "demo.tempa.invalid"


class DemoTeamMissing(Exception):
    pass


def is_demo(user: User) -> bool:
    return user.subject.startswith(SUBJECT_PREFIX)


def find(settings: Settings, user_id: str) -> DemoUser | None:
    return next((u for u in settings.demo_users if u.id == user_id), None)


def ensure_user(session: Session, tenant_id: str, demo: DemoUser) -> User:
    """Create or update the demo user in `tenant_id`; developer on their team, and only there."""
    ensure_tenant(session, tenant_id)
    team = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.key == demo.team))
    if team is None:
        raise DemoTeamMissing(f"demo team '{demo.team}' is not in the live config")
    # A demo login is an identity like any other (provider `demo`, TEMPA-060); its `.invalid` e-mail is never
    # verified, so it never links to a real account.
    login = ProviderIdentity(
        provider="demo",
        subject=demo.id,
        email=f"{demo.id}@{EMAIL_DOMAIN}",
        email_verified=False,
        name=demo.name,
    )
    user = sign_in(session, login, tenant_id).user
    user.default_node_id = team.id
    session.flush()
    session.execute(delete(Member).where(Member.user_id == user.id))
    session.add(Member(user_id=user.id, node_id=team.id, role="developer", source="demo"))
    session.flush()
    return user


def demo_users(session: Session, tenant_id: str) -> list[User]:
    return list(
        session.scalars(
            select(User).where(User.tenant_id == tenant_id, User.subject.startswith(SUBJECT_PREFIX))
        )
    )
