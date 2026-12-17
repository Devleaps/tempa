"""A tenant's login policy (TEMPA-067): which logins may enter it, how long a sign-in lasts, and whether the
login provider must have proven multi-factor authentication.

The policy is a typed key of the tenant's platform settings (`platform_settings.login_policy`, TEMPA-052),
changed by the tenant's `platform_owner` (`PATCH /v1/tenant/settings`, the MCP tool, tempa-web's Config page).
Unset, every login the installation offers is allowed, sign-ins last `TEMPA_USER_SESSION_HOURS` and devices
keep their refresh tokens' own lifetime: exactly as before.

Pure logic only (no I/O): `refusal` says why a login may not enter (None: it may), `lockout` why a change
would lock its author out, `mfa_proven_*` what each provider's token proves. The callers are listed in
docs/auth.md ("Login policy"): every sign-in path, the token refreshes and every request of a web sign-in.

**Which providers can prove MFA.** Tempa never asks for a second factor itself; the login provider must say it
did:

- `entra`: the token's `amr` contains `mfa`, or its `acrs` names a Conditional Access authentication context
  the installation lists in `TEMPA_ENTRA_MFA_AUTH_CONTEXTS` (a context whose policy requires MFA);
- `google`: the ID token's `amr` contains `mfa` (Google sends `amr` only for some sign-ins; without it the
  sign-in proves nothing and is refused when MFA is required);
- `oidc` (TEMPA-336): the ID token's `amr` contains `mfa`, as for Google (Keycloak and Okta send it when
  configured to);
- `github`: never (GitHub's OAuth tokens say nothing about how the person signed in);
- `email`: never (a link or code from the mailbox is one factor).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

LoginProvider = Literal["entra", "google", "github", "oidc", "email"]
PROVIDERS: tuple[str, ...] = get_args(LoginProvider)
LABELS = {
    "entra": "Microsoft",
    "google": "Google",
    "github": "GitHub",
    "oidc": "single sign-on (OIDC)",
    "email": "an e-mail link",
}
CAN_PROVE_MFA = frozenset({"entra", "google", "oidc"})
"""The providers whose tokens can say the person used a second factor (see the module docstring)."""

DEFAULT_SESSION_HOURS = 12
MAX_SESSION_HOURS = 24
MAX_DEVICE_DAYS = 90


class LoginPolicy(BaseModel):
    """`platform_settings.login_policy`. Every field has a default, so `{}` is the policy of an unset key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_providers: list[LoginProvider] | None = Field(default=None, min_length=1)
    """The logins that may enter the tenant; None (the default): every login the installation offers."""
    session_hours: int = Field(default=DEFAULT_SESSION_HOURS, ge=1, le=MAX_SESSION_HOURS)
    """How long a web sign-in (a Tempa user token, tempa-web's session cookie) lasts."""
    device_days: int | None = Field(default=None, ge=1, le=MAX_DEVICE_DAYS)
    """How long a CLI device login lasts (`tempa login` again after); None: the refresh token's own lifetime
    (`TEMPA_REFRESH_TOKEN_TTL_DAYS`, renewed on every use)."""
    require_mfa: StrictBool = False
    """Only sign-ins whose login provider proved multi-factor authentication."""

    @field_validator("allowed_providers")
    @classmethod
    def _distinct(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [p for p in PROVIDERS if p in set(value)]  # one order, no duplicates

    def allows(self, provider: str | None) -> bool:
        """Whether a login of `provider` may enter. A device logged in before TEMPA-067 has no recorded
        provider (None): allowed, since nothing says otherwise (its MFA counts as not proven)."""
        if provider is None or self.allowed_providers is None:
            return True
        return provider in self.allowed_providers


def label(provider: str | None) -> str:
    return LABELS.get(provider or "", provider or "an unknown login")


def _allowed_text(policy: LoginPolicy) -> str:
    allowed: list[str] = list(policy.allowed_providers or PROVIDERS)
    if policy.require_mfa:
        allowed = [p for p in allowed if p in CAN_PROVE_MFA]
    names = [label(p) for p in allowed]
    if not names:
        return "no login this installation can prove MFA for"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


@dataclass(frozen=True)
class Refusal:
    reason: Literal["provider_not_allowed", "mfa_required"]
    """The code tempa-web shows a message for."""
    message: str

    def __str__(self) -> str:
        return self.message


def refusal(policy: LoginPolicy, provider: str | None, mfa: bool) -> Refusal | None:
    """Why a login of `provider` (MFA proven or not) may not enter a tenant with `policy`; None: it may."""
    if not policy.allows(provider):
        return Refusal(
            "provider_not_allowed",
            f"This Tempa organisation does not allow signing in with {label(provider)}. "
            f"Sign in with {_allowed_text(policy)}.",
        )
    if policy.require_mfa and not mfa:
        if provider in CAN_PROVE_MFA:
            how = (
                f"Your {label(provider)} sign-in did not prove multi-factor authentication. Sign in again "
                f"with a second factor (your organisation's {label(provider)} admin can require it)."
            )
        else:
            how = f"A sign-in with {label(provider)} cannot prove it. Sign in with {_allowed_text(policy)}."
        return Refusal("mfa_required", f"This Tempa organisation requires multi-factor authentication. {how}")
    return None


def lockout(new: LoginPolicy, provider: str | None, mfa: bool, *, home: bool) -> str | None:
    """Why `new` would lock out the platform owner who sets it, signed in with `provider` (MFA or not); None
    when it does not. For the home tenant also: operators sign in with Microsoft only (TEMPA-055), so
    Microsoft stays allowed there."""
    if home and not new.allows("entra"):
        return (
            "The home tenant must keep allowing Microsoft: the installation's operators sign in with it. "
            "Add entra to allowed_providers."
        )
    refused = refusal(new, provider, mfa)
    if refused is None:
        return None
    if refused.reason == "provider_not_allowed":
        return (
            f"You are signed in with {label(provider)}, which this policy does not allow: it would lock you "
            f"out. Keep {provider} in allowed_providers, or sign in with an allowed login first."
        )
    if provider is None:
        return (
            "This device's login is from before login policies, so it cannot prove multi-factor "
            "authentication: require_mfa would lock you out. Change it in tempa-web, or run 'tempa login' "
            "first."
        )
    return (
        f"Your current {label(provider)} sign-in did not prove multi-factor authentication, so require_mfa "
        "would lock you out. Sign in again with a second factor first"
        + ("." if provider in CAN_PROVE_MFA else ", with a login that can prove it (Microsoft or Google).")
    )


def mfa_in_amr(amr: Any) -> bool:
    """RFC 8176 `amr`: a list of method names; `mfa` says several factors were used."""
    return isinstance(amr, list) and "mfa" in amr


def mfa_proven_entra(
    auth_methods: Iterable[str], auth_contexts: Iterable[str], mfa_contexts: list[str]
) -> bool:
    """An Entra token proves MFA with `mfa` in `amr`, or an authentication context (`acrs`) the installation
    trusts to require MFA (`TEMPA_ENTRA_MFA_AUTH_CONTEXTS`)."""
    return "mfa" in set(auth_methods) or bool(set(auth_contexts) & set(mfa_contexts))
