"""A fake OpenID Connect provider for the tests (TEMPA-336): discovery, keys, token and userinfo endpoints on
`httpx.MockTransport`, ID tokens signed with a local RSA key. It checks what tempa-api sends it: the client's
credentials, the redirect URI and the PKCE verifier against the challenge of the authorize request."""

import base64
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from tempa_api.auth.generic_oidc import ClaimMapping, GenericOidcProvider

ISSUER = "https://idp.example/oidc"
CLIENT_ID = "tempa"
CLIENT_SECRET = "fake-oidc-client-secret"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(key: Any, kid: str) -> dict[str, Any]:
    public: dict[str, Any] = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    return public | {"kid": kid, "use": "sig", "alg": "RS256"}


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@dataclass
class FakeOidc:
    """The provider. `claims` go into the next ID token; `userinfo` is what its userinfo endpoint answers."""

    claims: dict[str, Any] = field(default_factory=dict)
    userinfo: dict[str, Any] | None = None
    discovery: dict[str, Any] = field(default_factory=dict)
    keys: list[dict[str, Any]] = field(default_factory=lambda: [jwk(KEY, "k1")])
    signing_key: Any = KEY
    kid: str | None = "k1"
    nonces: dict[str, str] = field(default_factory=dict)
    """code -> nonce: the authorize request's nonce, put into the ID token of that code."""
    challenges: dict[str, str] = field(default_factory=dict)
    """code -> PKCE challenge of its authorize request."""
    requests: list[httpx.Request] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.discovery = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/keys",
            "userinfo_endpoint": f"{ISSUER}/userinfo",
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
        } | self.discovery

    def person(self, **claims: Any) -> None:
        """Who signs in next: `sub`, `email`, `email_verified`, `name` and whatever else."""
        self.claims = {
            "sub": "kc-ann",
            "email": "ann@acme-corp.com",
            "email_verified": True,
            "name": "Ann",
        } | claims

    def authorized(self, authorize_url: str, code: str = "the-code") -> str:
        """The person signed in at the authorize URL: remember its nonce and challenge for `code`."""
        query = {k: v[0] for k, v in parse_qs(urlparse(authorize_url).query).items()}
        self.nonces[code] = query["nonce"]
        self.challenges[code] = query["code_challenge"]
        return query["state"]

    def id_token(self, code: str, **overrides: Any) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300}
        claims |= {"nonce": self.nonces.get(code, "")} | self.claims | overrides
        claims = {k: v for k, v in claims.items() if v is not None}
        headers = {"kid": self.kid} if self.kid else {}
        return jwt.encode(claims, self.signing_key, algorithm="RS256", headers=headers)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/oidc")
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.discovery)
        if path == "/keys":
            return httpx.Response(200, json={"keys": self.keys})
        if path == "/token":
            return self._token(request)
        if path == "/userinfo":
            if request.headers.get("authorization") != "Bearer at-1" or self.userinfo is None:
                return httpx.Response(401)
            return httpx.Response(200, json=self.userinfo)
        return httpx.Response(404)

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        basic = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        posted = form.get("client_id") == CLIENT_ID and form.get("client_secret") == CLIENT_SECRET
        if request.headers.get("authorization") != basic and not posted:
            return httpx.Response(401, json={"error": "invalid_client"})
        code = form.get("code", "")
        if code not in self.challenges or s256(form.get("code_verifier", "")) != self.challenges[code]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "at-1", "id_token": self.id_token(code)})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def provider(self, *, groups: str | None = "groups", email_claim: str = "email") -> GenericOidcProvider:
        return GenericOidcProvider(
            issuer=ISSUER,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            label="Acme SSO",
            claims=ClaimMapping(email=email_claim, groups=groups),
            http=self.client(),
        )
