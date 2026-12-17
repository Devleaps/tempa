"""Verifies Microsoft Entra ID access tokens for the web app and admin API calls.

One directory (the default): only tokens of the installation's own directory (`TEMPA_ENTRA_TENANT_ID`), with
that directory's keys and issuer. Any organisation (`TEMPA_ENTRA_MULTI_TENANT=true`, TEMPA-061): tokens of
every Entra directory, with the keys of the common endpoint and the issuer checked per token against the
directory the token itself names (`tid`); personal Microsoft accounts are refused. Which tenant a
directory's sign-in enters is not decided here (`tempa_api.tenancy`, `auth.deps`).
"""

import re
from dataclasses import dataclass
from typing import Any, Protocol

import jwt

from tempa_api.auth.identity import ProviderIdentity


class SigningKeySource(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


@dataclass(frozen=True)
class EntraClaims:
    subject: str
    """Entra object id (oid) of the user."""
    tenant_id: str
    email: str
    name: str | None
    groups: frozenset[str]
    email_domain_verified: bool = False
    """The token says the domain of the address Tempa uses was verified by its owner: `xms_edov` is true and
    the token's `email` claim is that address. Necessary, not sufficient, for the e-mail to count as verified;
    `tenancy.entra_email_trusted` adds where the directory and the domain stand (TEMPA-061)."""
    auth_methods: frozenset[str] = frozenset()
    """The token's `amr` (how the person signed in: `pwd`, `mfa`, ...); empty when the token has none."""
    auth_contexts: frozenset[str] = frozenset()
    """The token's `acrs`: the Conditional Access authentication contexts the sign-in satisfied."""


def entra_identity(
    claims: EntraClaims, *, email_verified: bool = False, mfa: bool = False
) -> ProviderIdentity:
    """The identity an Entra sign-in vouches for (TEMPA-060): the oid within its directory.

    An object id is only unique inside its directory, so the subject is `<directory>/<oid>`. The e-mail is not
    verified by default: Entra's user name and mail attributes are set by the directory's admins and are not
    proof that the person controls the mailbox. The caller passes `email_verified` only when
    `tenancy.entra_email_trusted` says the address counts (TEMPA-061).
    """
    return ProviderIdentity(
        provider="entra",
        subject=f"{claims.tenant_id.strip().lower()}/{claims.subject}",
        email=claims.email,
        email_verified=email_verified,
        name=claims.name,
        user_subject=claims.subject,  # users.subject before accounts: the oid
        mfa=mfa,
    )


class InvalidToken(Exception):
    pass


MSA_DIRECTORY = "9188040d-6c67-4c5b-b112-36a304b66dad"
"""The directory of personal Microsoft accounts (outlook.com, live.com, ...): never accepted (TEMPA-061)."""
COMMON_KEYS = "https://login.microsoftonline.com/common/discovery/v2.0/keys"
"""The signing keys of every Entra directory: one key set signs every organisation's tokens."""
_DIRECTORY_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def issuers_for(directory: str) -> list[str]:
    """The issuers of an Entra directory's tokens: v2.0 and v1."""
    return [f"https://login.microsoftonline.com/{directory}/v2.0", f"https://sts.windows.net/{directory}/"]


def _flag(value: Any) -> bool:
    """`xms_edov` is a boolean; some token versions send it as the string "true" or "1", or as 1."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    return isinstance(value, str) and value.strip().lower() in {"true", "1"}


class EntraVerifier:
    """Checks signature, issuer, audience and expiry; accepts v1 and v2 tokens.

    `multi_tenant=False`: the directory's own keys, and issuer and `tid` must be `tenant_id`'s. True
    (TEMPA-061): the common keys and any directory, but the issuer must be the one of the token's own `tid`
    (a token whose `iss` names another directory than its `tid` is refused), and personal Microsoft accounts
    are refused. The audience is checked the same way in both.
    """

    def __init__(
        self,
        tenant_id: str,
        audiences: list[str],
        keys: SigningKeySource | None = None,
        *,
        multi_tenant: bool = False,
    ) -> None:
        self.tenant_id = tenant_id
        self.audiences = audiences
        self.multi_tenant = multi_tenant
        self.issuers = issuers_for(tenant_id)
        self.jwks_url = (
            COMMON_KEYS
            if multi_tenant
            else f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
        )
        self.keys = keys or jwt.PyJWKClient(self.jwks_url, cache_keys=True)

    def verify(self, token: str) -> EntraClaims:
        try:
            key = self.keys.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.audiences,
                # Any organisation: the issuer depends on the token's own directory and is checked below.
                issuer=None if self.multi_tenant else self.issuers,
                options={"require": ["exp", "iss", "aud", "oid"], "verify_iss": not self.multi_tenant},
            )
        except (jwt.PyJWTError, KeyError) as exc:
            raise InvalidToken(str(exc)) from exc
        if self.multi_tenant:
            _check_directory(claims)
        elif claims.get("tid") != self.tenant_id:
            raise InvalidToken("token is for another Entra tenant")
        email = claims.get("preferred_username") or claims.get("email") or claims.get("upn")
        if not email:
            raise InvalidToken("token has no user name")
        address = str(email).lower()
        mail = claims.get("email")
        return EntraClaims(
            subject=str(claims["oid"]),
            tenant_id=str(claims["tid"]),
            email=address,
            name=claims.get("name"),
            groups=frozenset(str(g) for g in _group_ids(claims)),
            email_domain_verified=(
                _flag(claims.get("xms_edov")) and isinstance(mail, str) and mail.strip().lower() == address
            ),
            auth_methods=_strings(claims.get("amr")),
            auth_contexts=_strings(claims.get("acrs")),
        )


def _strings(value: Any) -> frozenset[str]:
    """A list claim (`amr`, `acrs`) as a set of strings; anything else as empty."""
    return frozenset(str(v) for v in value) if isinstance(value, list) else frozenset()


def _check_directory(claims: dict[str, Any]) -> None:
    """Any organisation: the token's directory is a work or school directory, and it issued the token."""
    directory = claims.get("tid")
    if not isinstance(directory, str) or not _DIRECTORY_ID.match(directory):
        raise InvalidToken("token names no Entra directory")
    if directory == MSA_DIRECTORY:
        raise InvalidToken("personal Microsoft accounts cannot sign in; use a work or school account")
    if claims.get("iss") not in issuers_for(directory):
        raise InvalidToken("token was not issued by its own Entra directory")


def _group_ids(claims: dict[str, Any]) -> list[Any]:
    """Entra group object ids. Our app registrations emit ID-token groups as `roles` (emit_as_roles in the
    infrastructure repo's azure-sso module); Tempa defines no app roles, so `roles` holds group ids then."""
    groups = claims.get("groups")
    if groups:
        return list(groups)
    return list(claims.get("roles") or [])


def looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2 and token.startswith("eyJ")
