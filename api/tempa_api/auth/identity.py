"""What a login provider vouches for (TEMPA-060): the provider-neutral input of `services.accounts.sign_in`.

Each provider (Entra, Google and GitHub; Microsoft for any organisation and e-mail links next) verifies its
own token and turns it into a `ProviderIdentity`. Nothing after that point knows the provider, except the one
rule for Google's hosted domain when joining by e-mail domain.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderIdentity:
    provider: str
    """Short provider name: `entra`, `google`, `github`, `oidc`, `email`, `demo`, `devtools`."""
    subject: str
    """The provider's stable, never reassigned id for the person (not the e-mail, which can change)."""
    email: str
    email_verified: bool
    """Only true when the provider itself verified that the person controls this address: account linking
    trusts it. When in doubt, False (the login then gets its own account)."""
    name: str | None = None
    user_subject: str | None = None
    """The legacy `users.subject` this login wrote before accounts existed (Entra: the oid); defaults to
    `<provider>:<subject>`. Finds a membership created before TEMPA-060 until that column is dropped."""
    hosted_domain: str | None = None
    """Google only (TEMPA-062): the `hd` claim, the Google Workspace domain that manages the account (None for
    a personal Google account, also one whose address is at a company's domain). Joining a tenant through a
    verified e-mail domain needs it to equal that domain (`services.domains.domain_join_allowed`)."""
    mfa: bool = False
    """The provider's token proves multi-factor authentication (TEMPA-067, `services.login_policy`): Entra's
    `amr`/`acrs`, Google's and an OIDC provider's `amr`. Never for GitHub or an e-mail link."""
    groups: tuple[str, ...] = ()
    """An OIDC provider's groups claim (TEMPA-336, `TEMPA_OIDC_GROUPS_CLAIM`): the groups whose `groups`
    bindings in the home tenant's config give the person roles there. Empty for every other provider (Entra
    groups travel in `EntraClaims`)."""

    @property
    def legacy_subject(self) -> str:
        return self.user_subject or f"{self.provider}:{self.subject}"
