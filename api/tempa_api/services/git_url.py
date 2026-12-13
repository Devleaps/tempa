"""Git URLs a tenant's config source may name (TEMPA-079), and the egress rule against internal addresses.

A tenant's platform owner chooses the URL, and tempa-api connects to it from inside the cluster, so the URL is
untrusted input that could point Tempa at something it must never reach (server-side request forgery):

- **Forms**: `https://host[:port]/path`, `ssh://[user@]host[:port]/path` and scp-like `user@host:path`.
  Nothing else: no `http://`, `git://`, `file://` (tests only, `ALLOW_FILE_URLS`), no local paths, no remote
  helpers (`ext::<command>` runs a command), nothing that starts with `-` (an option to git or ssh).
- **No credentials in the URL** (`https://user:token@…`): a token belongs in the tenant's secret store, and a
  URL is shown in settings, the audit log and errors. An SSH user name (`git@`) is not a credential.
- **Host names**: a public DNS name with at least one dot, not `localhost` or a name under `.local`,
  `.localhost`, `.internal`, `.cluster.local`, `.svc` or `.home.arpa`; or a public IP address literal.
- **Addresses** (`resolve`, at every connection): every address the name resolves to must be public: not
  private, loopback, link-local (the cloud metadata service), shared (CGNAT), multicast, reserved or
  unspecified, also when written as an IPv4-mapped, 6to4 or Teredo IPv6 address. The client then connects to
  the address that was checked (`git_client`), so a second DNS answer (rebinding) cannot redirect it.

The syntax checks are pure (`parse`) and run when the setting is saved; the DNS check runs before each sync.
"""

import ipaddress
import re
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

ALLOW_FILE_URLS = False
"""Tests only: allow `file://` URLs (a local bare repository). Never set in tempa-api itself."""

MAX_URL = 2048
DEFAULT_PORTS = {"https": 443, "ssh": 22, "scp": 22}
DENIED_NAMES = ("localhost",)
DENIED_SUFFIXES = (".localhost", ".local", ".internal", ".cluster.local", ".svc", ".home.arpa")

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})+$")
_USER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
"""An SSH user starts with a letter or digit (TEMPA-235): `-oProxyCommand=…` never reaches ssh as a user."""
SSH_USER_RULE = "the SSH user in a Git URL starts with a letter or digit, then letters, digits, '.', '_', '-'"
_PATH = re.compile(r"^[A-Za-z0-9._~/@+%=:,-]{1,1024}$")
_SCP = re.compile(r"^(?:(?P<user>[^@/:\[\]]+)@)?(?P<host>\[[0-9A-Fa-f:.]+\]|[^@/:\[\]]+):(?P<path>.+)$")
_HELPER = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*::")

Scheme = Literal["https", "ssh", "scp", "file"]
Resolver = Callable[..., Sequence[tuple[Any, ...]]]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class GitUrlError(ValueError):
    """A URL a config source may not use. The message names the rule, never more than the URL's host."""


@dataclass(frozen=True)
class GitUrl:
    raw: str
    scheme: Scheme
    host: str
    """Lower-cased host name or IP address (no brackets); empty for `file://`."""
    port: int | None
    user: str | None
    path: str

    @property
    def effective_port(self) -> int:
        return self.port or DEFAULT_PORTS.get(self.scheme, 0)

    @property
    def is_ssh(self) -> bool:
        return self.scheme in ("ssh", "scp")

    def at(self, address: str) -> str:
        """The URL with the host replaced by `address` (a checked IP), for SSH: the host key stays pinned
        under the host's name (`HostKeyAlias`). HTTPS keeps its name (TLS) and pins the address instead."""
        literal = f"[{address}]" if ":" in address else address
        user = f"{self.user}@" if self.user else ""
        if self.scheme == "scp":
            return f"{user}{literal}:{self.path}"
        if self.scheme == "ssh":
            port = f":{self.port}" if self.port else ""
            return f"ssh://{user}{literal}{port}/{self.path.lstrip('/')}"
        return self.raw


def _refuse(message: str) -> GitUrlError:
    return GitUrlError(message)


def is_public(ip: IPAddress) -> bool:
    """Whether `ip` is a public unicast address, looking through IPv6 forms that embed an IPv4 one."""
    if isinstance(ip, ipaddress.IPv6Address):
        embedded: list[ipaddress.IPv4Address] = []
        if ip.ipv4_mapped is not None:
            embedded.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            embedded.append(ip.sixtofour)
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
        if any(not is_public(e) for e in embedded):
            return False
        # IPv4-compatible (::a.b.c.d, deprecated) and NAT64 (64:ff9b::/96) carry an IPv4 address too.
        if ip in ipaddress.ip_network("::/96") or ip in ipaddress.ip_network("64:ff9b::/96"):
            return is_public(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return bool(ip.is_global) and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


def check_host(host: str) -> str:
    """A host name or IP literal a config source may name (no DNS here). Returns it lower-cased."""
    host = host.strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not is_public(ip):
            raise _refuse(f"{host} is not a public address; Tempa does not connect to internal addresses")
        return host
    if not _HOSTNAME.match(host):
        raise _refuse(f"not a valid host name: {host[:80]!r} (a public DNS name, like gitlab.example.com)")
    if host in DENIED_NAMES or host.endswith(DENIED_SUFFIXES):
        raise _refuse(f"{host} is an internal name; Tempa does not connect to internal hosts")
    return host


def _check_path(path: str) -> str:
    if not _PATH.match(path) or ".." in path.split("/"):
        raise _refuse("the repository path has characters a Git URL does not need, or a '..'")
    if path.lstrip("/").startswith("-"):
        raise _refuse("the repository path does not start with '-'")
    return path


def parse(url: str) -> GitUrl:
    """Check a config source URL against the rules above (syntax and host name only, no DNS)."""
    if not url or len(url) > MAX_URL:
        raise _refuse(f"a Git URL is 1 to {MAX_URL} characters")
    if url != url.strip() or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise _refuse("a Git URL has no spaces or control characters")
    if url.startswith("-"):
        raise _refuse("a Git URL does not start with '-'")
    if _HELPER.match(url):
        raise _refuse("Git remote helpers (<transport>::<address>) are not allowed")
    if "://" in url:
        return _parse_scheme(url)
    if url.startswith(("/", ".", "~")) or re.match(r"^[A-Za-z]:[\\/]", url):
        raise _refuse("local paths are not allowed; use an https:// or ssh:// URL of a Git server")
    match = _SCP.match(url)
    if match is None:
        raise _refuse("not a Git URL: use https://host/path, ssh://user@host/path or user@host:path")
    user, host, path = match.group("user"), match.group("host"), match.group("path")
    if user is not None and not _USER.match(user):
        raise _refuse(SSH_USER_RULE)
    return GitUrl(url, "scp", check_host(host), None, user, _check_path(path))


def _parse_scheme(url: str) -> GitUrl:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise _refuse("not a valid URL (check the host and port)") from None
    scheme = parts.scheme.lower()
    if scheme == "file":
        if not ALLOW_FILE_URLS:
            raise _refuse("file:// URLs are not allowed; use an https:// or ssh:// URL of a Git server")
        if parts.netloc or not parts.path:
            raise _refuse("a file:// URL is file:///absolute/path")
        return GitUrl(url, "file", "", None, None, parts.path)
    if scheme not in ("https", "ssh"):
        raise _refuse(f"{scheme}:// is not allowed: use https://, ssh:// or user@host:path")
    if parts.password is not None or (scheme == "https" and "@" in parts.netloc):
        raise _refuse(
            "no credentials in the URL: store a git_token secret and name it in auth "
            "(it is never shown again)"
        )
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise _refuse("a Git URL has no query string or fragment")
    if not parts.hostname:
        raise _refuse("a Git URL names a host")
    user = parts.username
    if user is not None and not _USER.match(user):
        raise _refuse(SSH_USER_RULE)
    path = parts.path.lstrip("/")
    if not path:
        raise _refuse("a Git URL names the repository's path")
    return GitUrl(
        url,
        "https" if scheme == "https" else "ssh",
        check_host(parts.hostname),
        port,
        user,
        _check_path(path),
    )


def resolve(url: GitUrl, resolver: Resolver = socket.getaddrinfo) -> str:
    """The address to connect to for `url`: every address its host resolves to must be public (else
    GitUrlError), and the first is returned. `file://` (tests) has none: an empty string."""
    if url.scheme == "file":
        return ""
    try:
        literal = ipaddress.ip_address(url.host)
    except ValueError:
        literal = None
    if literal is not None:
        if not is_public(literal):
            raise _refuse(f"{url.host} is not a public address")
        return url.host
    try:
        answers = resolver(url.host, url.effective_port, 0, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise _refuse(f"{url.host} does not resolve") from None
    addresses: list[str] = []
    for answer in answers:
        address = str(answer[4][0]).split("%", 1)[0]
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise _refuse(f"{url.host} does not resolve")
    for address in addresses:
        if not is_public(ipaddress.ip_address(address)):
            raise _refuse(
                f"{url.host} resolves to an internal address; Tempa only connects to public Git servers"
            )
    return addresses[0]
