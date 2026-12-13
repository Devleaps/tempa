"""Config sources from any Git URL (TEMPA-079).

Nothing here reaches a real Git host: the end-to-end tests use a local bare repository through `file://`
(allowed for tests only, `git_url.ALLOW_FILE_URLS`), and the SSH and HTTPS paths run the real git against that
repository with the network commands' remote swapped by a recording runner, so the command lines and
environments git gets are inspected exactly as tempa-api builds them.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import socket
import stat
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigVersion, Tenant
from tempa_api.routes.config import Clients, catch_up_once, get_clients, sync_intervals
from tempa_api.secret_store import kek_provider
from tempa_api.services import git_url, tenant_secrets
from tempa_api.services import tenant_settings as ts
from tempa_api.services.git_client import Credentials, GitClient, GitError, run
from tempa_api.services.git_url import GitUrlError
from tempa_api.services.sync_status import TRACKER
from tempa_api.services.tenant_settings import GitSourceSettings, SettingsPatch
from tempa_api.services.users import ensure_tenant
from tests import test_mcp_server as mcp
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, DirectoriesVerifier, auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_config_sync import FakeGitHub
from tests.test_tenant_isolation import SIDES, acme_config

ACME_OWNER = SIDES["acme"].owner
DEVLEAPS_OWNER = SIDES["devleaps"].owner
LEAD = auth(entra_token("lead@example.com", ["grp-platform-leads"]))
TOKEN = "acme-token-never-shown-0123"  # not a real token's format, so secret scanners stay quiet
WEBHOOK_SECRET = "acme-webhook-secret-never-shown"
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("140.82.121.3", 0))]


def public_resolver(*_: Any, **__: Any) -> list[tuple[Any, ...]]:
    return PUBLIC


# --- a local Git server ------------------------------------------------------------------------------------


def git(*args: str, cwd: Path) -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    done = subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class Remote:
    """A bare repository (the "server") and a working copy that pushes to it."""

    def __init__(self, tmp: Path, branch: str = "main") -> None:
        tmp.mkdir(parents=True, exist_ok=True)
        self.bare = tmp / "remote.git"
        self.work = tmp / "work"
        self.branch = branch
        git("init", "--quiet", "--bare", str(self.bare), cwd=tmp)
        git("init", "--quiet", str(self.work), cwd=tmp)
        git("checkout", "--quiet", "-b", branch, cwd=self.work)

    @property
    def url(self) -> str:
        return f"file://{self.bare}"

    def commit(
        self, files: Mapping[str, str | None] | None = None, tree: Path | None = None, at: str = ""
    ) -> str:
        """Write `tree` (under `at`) and `files` (None deletes) in the working copy, commit and push."""
        if tree is not None:
            target = self.work / at if at else self.work
            shutil.copytree(tree, target, dirs_exist_ok=True)
        for rel, content in (files or {}).items():
            path = self.work / rel
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        git("add", "--all", cwd=self.work)
        git("commit", "--quiet", "--allow-empty", "-m", "change", cwd=self.work)
        git("push", "--quiet", str(self.bare), f"HEAD:refs/heads/{self.branch}", cwd=self.work)
        return git("rev-parse", "HEAD", cwd=self.work)


@pytest.fixture
def allow_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(git_url, "ALLOW_FILE_URLS", True)


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    """acme's config in the folder `config/` of a repo whose root has other things too."""
    repo = Remote(tmp_path / "server")
    repo.commit({"README.md": "# acme\n"}, tree=acme_config(tmp_path), at="config")
    return repo


def git_source(url: str, **extra: Any) -> dict[str, Any]:
    return {
        "kind": "git",
        "url": url,
        "branch": "main",
        "path": "config",
        "sync_interval_seconds": 120,
    } | extra


def set_source(db: Session, tenant: str, source: Mapping[str, Any] | None, **more: Any) -> None:
    row = ensure_tenant(db, tenant)
    platform = dict(row.platform_settings or {})
    platform["config_source"] = source
    platform |= more
    row.platform_settings = platform
    db.commit()


def store_secret(
    db: Session, settings: Settings, tenant: str, name: str, value: str | None = None
) -> str | None:
    """A secret in the tenant's encrypted store (turned on with a throwaway KEK); for a git_ssh_key without a
    value, a generated key: the public key is returned."""
    if settings.secrets_kek is None:
        settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())
    ensure_tenant(db, tenant)
    prepared = (
        tenant_secrets.generate_ssh_key(name, tenant)
        if value is None
        else tenant_secrets.prepare(name, value, None)
    )
    tenant_secrets.put(db, kek_provider(settings), tenant, name, prepared, "test")
    db.commit()
    return prepared.public_key


def versions(db: Session, tenant: str = "acme") -> list[tuple[str, str, str]]:
    db.expire_all()
    rows = db.scalars(
        select(ConfigVersion).where(ConfigVersion.tenant_id == tenant).order_by(ConfigVersion.created_at)
    )
    return [(v.source, v.source_ref, v.status) for v in rows]


def git_versions(db: Session, tenant: str = "acme") -> list[tuple[str, str]]:
    return [(ref, status) for source, ref, status in versions(db, tenant) if source == "git"]


# --- URL rules (pure) --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "scheme", "host", "user", "path"),
    [
        ("https://gitlab.com/acme/tempa-config.git", "https", "gitlab.com", None, "acme/tempa-config.git"),
        ("https://Git.Example.COM:8443/scm/acme/cfg", "https", "git.example.com", None, "scm/acme/cfg"),
        ("ssh://git@bitbucket.org/acme/cfg.git", "ssh", "bitbucket.org", "git", "acme/cfg.git"),
        ("ssh://git@git.example.com:2222/srv/cfg.git", "ssh", "git.example.com", "git", "srv/cfg.git"),
        ("git@gitlab.com:acme/tempa-config.git", "scp", "gitlab.com", "git", "acme/tempa-config.git"),
        (
            "git@ssh.dev.azure.com:v3/acme/Tempa/config",
            "scp",
            "ssh.dev.azure.com",
            "git",
            "v3/acme/Tempa/config",
        ),
        ("https://dev.azure.com/acme/Tempa%20Config/_git/config", "https", "dev.azure.com", None, None),
        ("git@140.82.121.3:acme/cfg.git", "scp", "140.82.121.3", "git", "acme/cfg.git"),
    ],
)
def test_git_urls_tempa_accepts(url: str, scheme: str, host: str, user: str | None, path: str | None) -> None:
    parsed = git_url.parse(url)
    assert (parsed.scheme, parsed.host, parsed.user) == (scheme, host, user)
    assert path is None or parsed.path == path


@pytest.mark.parametrize(
    ("url", "rule"),
    [
        ("http://gitlab.com/acme/cfg.git", "http:// is not allowed"),
        ("git://gitlab.com/acme/cfg.git", "git:// is not allowed"),
        ("file:///srv/git/cfg.git", "file:// URLs are not allowed"),
        ("/srv/git/cfg.git", "local paths"),
        ("./cfg", "local paths"),
        ("~/cfg.git", "local paths"),
        ("ext::sh -c touch% /tmp/pwned", "spaces"),
        ("ext::ssh-evil", "remote helpers"),
        ("fd::17", "remote helpers"),
        ("-oProxyCommand=evil", "does not start with '-'"),
        ("git@gitlab.com:-oProxyCommand=evil", "path does not start with '-'"),
        ("ssh://-oProxyCommand=evil/x", "not a valid host name"),
        ("ssh://-oProxyCommand=evil@gitlab.com/acme/cfg.git", "starts with a letter or digit"),
        ("_svc@gitlab.com:acme/cfg.git", "starts with a letter or digit"),
        ("https://oauth2:glpat-secret@gitlab.com/acme/cfg.git", "no credentials in the URL"),
        ("https://token@gitlab.com/acme/cfg.git", "no credentials in the URL"),
        ("ssh://git:pw@gitlab.com/acme/cfg.git", "no credentials in the URL"),
        ("https://gitlab.com/acme/cfg.git?private_token=x", "query string"),
        ("https://localhost/acme/cfg.git", "not a valid host name"),
        ("https://gitlab.local/acme/cfg.git", "internal name"),
        ("https://tempa-api.tempa.svc.cluster.local/x", "internal name"),
        ("https://metadata.internal/x", "internal name"),
        ("git@gitlab:acme/cfg.git", "not a valid host name"),
        ("https://127.0.0.1/acme/cfg.git", "not a public address"),
        ("https://10.0.0.5/acme/cfg.git", "not a public address"),
        ("https://169.254.169.254/latest", "not a public address"),
        ("https://[::1]/acme/cfg.git", "not a public address"),
        ("https://[::ffff:10.0.0.1]/x", "not a public address"),
        ("git@[fd00::1]:acme/cfg.git", "not a public address"),
        ("https://100.64.0.1/x", "not a public address"),
        ("https://gitlab.com/", "names the repository's path"),
        ("https://gitlab.com/acme/../../etc", "'..'"),
        ("https://gitlab.com/acme/cfg\n.git", "control characters"),
        ("", "1 to 2048"),
    ],
)
def test_git_urls_tempa_refuses(url: str, rule: str) -> None:
    with pytest.raises(GitUrlError, match=re.escape(rule)):
        git_url.parse(url)


def test_a_refusal_never_repeats_a_credential_from_the_url() -> None:
    with pytest.raises(GitUrlError) as refused:
        git_url.parse("https://oauth2:glpat-secret@gitlab.com/acme/cfg.git")
    assert "glpat-secret" not in str(refused.value)


# --- addresses after DNS (SSRF) ----------------------------------------------------------------------------


def answers(*addresses: str) -> Any:
    def resolver(*_: Any, **__: Any) -> list[tuple[Any, ...]]:
        return [
            (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0))
            for a in addresses
        ]

    return resolver


@pytest.mark.parametrize(
    "addresses",
    [
        ("127.0.0.1",),
        ("10.1.2.3",),
        ("172.16.0.9",),
        ("192.168.1.1",),
        ("169.254.169.254",),  # the cloud metadata service
        ("100.100.100.200",),  # shared address space (CGNAT)
        ("0.0.0.0",),
        ("224.0.0.1",),
        ("::1",),
        ("fe80::1%eth0",),
        ("fd12:3456::1",),
        ("::ffff:127.0.0.1",),
        ("2002:7f00:1::1",),  # 6to4 around 127.0.0.1
        ("64:ff9b::a00:1",),  # NAT64 around 10.0.0.1
        ("140.82.121.3", "10.0.0.7"),  # one public and one internal answer: refused
    ],
)
def test_a_host_that_resolves_to_an_internal_address_is_refused(addresses: tuple[str, ...]) -> None:
    url = git_url.parse("https://git.acme.example/acme/cfg.git")
    with pytest.raises(GitUrlError, match="internal address"):
        git_url.resolve(url, answers(*addresses))


def test_the_checked_address_is_the_one_returned() -> None:
    url = git_url.parse("git@gitlab.com:acme/cfg.git")
    assert git_url.resolve(url, answers("172.65.251.78", "2606:4700::6810:84e5")) == "172.65.251.78"
    assert url.at("172.65.251.78") == "git@172.65.251.78:acme/cfg.git"
    assert git_url.parse("ssh://git@h.example.com:2222/x.git").at("2606:4700::1") == (
        "ssh://git@[2606:4700::1]:2222/x.git"
    )


def test_a_host_that_does_not_resolve_is_refused() -> None:
    def fails(*_: Any, **__: Any) -> list[tuple[Any, ...]]:
        raise socket.gaierror("no such host")

    with pytest.raises(GitUrlError, match="does not resolve"):
        git_url.resolve(git_url.parse("https://nowhere.acme.example/x.git"), fails)


# --- the source setting (pure) -----------------------------------------------------------------------------


def test_a_git_source_setting() -> None:
    source = GitSourceSettings.model_validate(
        {"kind": "git", "url": "git@gitlab.com:acme/cfg.git", "path": "/config/", "auth": {"type": "ssh_key"}}
    )
    assert (source.path, source.auth.secret, source.branch, source.host) == (
        "config",
        "git_ssh_key",
        "main",
        "gitlab.com",
    )
    https = SettingsPatch.model_validate(
        {
            "config_source": {
                "kind": "git",
                "url": "https://dev.azure.com/acme/_git/cfg",
                "auth": {"type": "https_token", "secret": "git_token:azure"},
            }
        }
    )
    assert (
        isinstance(https.config_source, GitSourceSettings)
        and https.config_source.secret_name == "git_token:azure"
    )
    public = GitSourceSettings.model_validate(
        {"kind": "git", "url": "https://gitlab.com/acme/public-cfg.git"}
    )
    assert public.auth.type == "none" and public.secret_name is None


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ({"url": "git@gitlab.com:acme/cfg.git"}, "an ssh URL needs auth type ssh_key"),
        ({"url": "https://gitlab.com/acme/cfg.git", "auth": {"type": "ssh_key"}}, "https URL takes"),
        (
            {"url": "git@gitlab.com:a/b.git", "auth": {"type": "ssh_key", "secret": "git_token"}},
            "git_ssh_key secret",
        ),
        (
            {"url": "https://gitlab.com/a/b", "auth": {"type": "https_token", "secret": "webhook_secret"}},
            "git_token",
        ),
        (
            {"url": "https://gitlab.com/a/b", "auth": {"type": "none", "secret": "git_token"}},
            "takes no secret",
        ),
        ({"url": "https://gitlab.com/a/b", "path": "../etc"}, "path is a folder"),
        ({"url": "https://gitlab.com/a/b", "branch": "-x/../y"}, "branch"),
        ({"url": "https://10.0.0.1/a/b"}, "not a public address"),
        ({"url": "https://gitlab.com/a/b", "token": "x"}, "Extra inputs"),
    ],
)
def test_a_git_source_setting_is_validated(source: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(message)):
        SettingsPatch.model_validate({"config_source": {"kind": "git"} | source})


# --- end to end: a local bare repository -------------------------------------------------------------------


@pytest.fixture
def acme_git(db: Session, remote: Remote, allow_file: None) -> Remote:
    """acme (not the home tenant) with a git source on the local repository, no credentials (public)."""
    set_source(db, "acme", git_source(remote.url, auth={"type": "none"}))
    return remote


def test_a_git_source_is_published_from_its_branch_and_folder(
    acme_git: Remote, settings: Settings, db: Session
) -> None:
    head = git("rev-parse", "HEAD", cwd=acme_git.work)
    catch_up_once(settings, "acme")
    assert git_versions(db) == [(head, "live")]
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.source == "git"))
    assert version is not None and version.git_sha is None and version.bundle_id
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.live_config_version_id == version.id
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and (entry.tenant_id, entry.actor, entry.target, entry.channel) == (
        "acme",
        "tempa:catch-up",
        head,
        "catch-up",
    )
    assert entry.details["source"] == "git" and entry.details["branch"] == "main"
    assert entry.details["path"] == "config" and entry.details["host"] is None  # file:// has no host
    # The bundle is the folder: README.md at the repo's root is not in it, tenant.yaml is at its root.
    files = {f["path"] for f in api_files(db, version)}
    assert "tenant.yaml" in files and "README.md" not in files


def api_files(db: Session, version: ConfigVersion) -> list[dict[str, Any]]:
    from tempa_api.db.models import ConfigBundle
    from tempa_api.services import config_store

    bundle = db.get(ConfigBundle, (version.tenant_id, version.bundle_id))
    assert bundle is not None
    return [f.json() for f in config_store.files_of(db, bundle)]


def test_an_unchanged_head_makes_no_new_version_and_a_new_commit_does(
    acme_git: Remote, settings: Settings, db: Session
) -> None:
    first = git("rev-parse", "HEAD", cwd=acme_git.work)
    catch_up_once(settings, "acme")
    TRACKER.clear()
    catch_up_once(settings, "acme")
    assert git_versions(db) == [(first, "live")]
    assert TRACKER.of("acme")["last_run"]["outcome"] == "up_to_date"  # type: ignore[index]
    second = acme_git.commit({"config/standards/extra.md": "# Extra\n"})
    catch_up_once(settings, "acme")
    assert git_versions(db) == [(first, "superseded"), (second, "live")]
    # A commit outside the folder is a new commit too, but the same tree: a new version of the same bundle.
    third = acme_git.commit({"README.md": "# acme, again\n"})
    catch_up_once(settings, "acme")
    rows = {
        v.source_ref: v.bundle_id
        for v in db.scalars(select(ConfigVersion).where(ConfigVersion.source == "git"))
    }
    assert rows[third] == rows[second]
    TRACKER.clear()


def test_an_invalid_commit_keeps_the_live_version(acme_git: Remote, settings: Settings, db: Session) -> None:
    good = git("rev-parse", "HEAD", cwd=acme_git.work)
    catch_up_once(settings, "acme")
    bad = acme_git.commit({"config/tenant.yaml": "id: someone-else\nname: X\n"})
    catch_up_once(settings, "acme")
    assert git_versions(db) == [(good, "live"), (bad, "invalid")]
    catch_up_once(settings, "acme")  # an invalid head is not fetched again
    assert len(git_versions(db)) == 2


def test_the_branch_is_the_sources(acme_git: Remote, settings: Settings, db: Session, tmp_path: Path) -> None:
    git("checkout", "--quiet", "-b", "release", cwd=acme_git.work)
    acme_git.branch = "release"
    release = acme_git.commit({"config/standards/release.md": "# Release\n"})
    set_source(db, "acme", git_source(acme_git.url, branch="release"))
    catch_up_once(settings, "acme")
    assert git_versions(db) == [(release, "live")]
    set_source(db, "acme", git_source(acme_git.url, branch="nope"))
    catch_up_once(settings, "acme")
    state = TRACKER.of("acme")
    assert state is not None and "branch 'nope' does not exist" in state["last_error"]["error"]
    TRACKER.clear()


@pytest.mark.parametrize(
    ("change", "issue"),
    [
        ({"config/nodes/link": None}, "a symbolic link"),
        ({}, "no such folder"),
    ],
)
def test_a_tree_that_cannot_be_a_bundle_is_an_invalid_version(
    acme_git: Remote, settings: Settings, db: Session, change: dict[str, None], issue: str
) -> None:
    if change:
        os.symlink("/etc/passwd", acme_git.work / "config" / "nodes" / "link")
        head = acme_git.commit()
    else:
        head = git("rev-parse", "HEAD", cwd=acme_git.work)
        set_source(db, "acme", git_source(acme_git.url, path="elsewhere"))
    catch_up_once(settings, "acme")
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.source_ref == head))
    assert version is not None and version.status == "invalid" and version.bundle_id is None
    assert issue in version.errors[0]["message"]


def test_the_bundle_caps_are_checked_before_a_blob_is_read(
    acme_git: Remote, settings: Settings, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tempa_api.services import git_client

    monkeypatch.setattr(git_client, "MAX_FILES", 3)
    head = git("rev-parse", "HEAD", cwd=acme_git.work)
    catch_up_once(settings, "acme")
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.source_ref == head))
    assert version is not None and version.status == "invalid"
    assert version.errors[0]["message"] == "more than 3 files"


def test_the_catch_up_polls_git_sources_on_their_interval(acme_git: Remote, settings: Settings) -> None:
    settings.config_repo = ""  # no home source from the environment
    assert sync_intervals(settings) == {"acme": 120}


# --- SSH and HTTPS: what git runs with ---------------------------------------------------------------------

HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
OTHER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBwB2lHjBmnZgsqdIM9F3OFL8bDJsk3hwMpe7m6yHfS2"


class Recorder:
    """Runs git for real, against the local bare repository instead of the network: the remote in `ls-remote`
    and `fetch` is swapped for the repository's file:// URL. With SSH it acts as ssh's host key check: a host
    seen for the first time is written to the known_hosts file (accept-new), a different key fails. Records
    every command line, environment and the key file as git saw them."""

    def __init__(self, bare: Path, host_key: str = HOST_KEY) -> None:
        self.bare = bare
        self.host_key = host_key
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.key_files: list[tuple[str, int, bytes]] = []

    def __call__(
        self, argv: Sequence[str], *, env: Mapping[str, str], cwd: str, stdin: bytes | None, timeout: float
    ) -> subprocess.CompletedProcess[bytes]:
        argv, env = list(argv), dict(env)
        self.calls.append((argv, env))
        network = "ls-remote" in argv or "fetch" in argv
        if network and "GIT_SSH_COMMAND" in env:
            refused = self.ssh(env["GIT_SSH_COMMAND"])
            if refused is not None:
                return refused
        if network:
            remote = argv.index("--") + 1
            argv = [*argv[:remote], f"file://{self.bare}", *argv[remote + 1 :]]
            env = env | {"GIT_ALLOW_PROTOCOL": "file"}
            env.pop("GIT_SSH_COMMAND", None)
        return run(argv, env=env, cwd=cwd, stdin=stdin, timeout=timeout)

    def ssh(self, command: str) -> subprocess.CompletedProcess[bytes] | None:
        options = dict(re.findall(r"-o '?(\w+)=([^ ']+)'?", command))
        key = re.search(r"-i '?([^ ']+)'?", command)
        assert key is not None
        path = Path(key.group(1))
        self.key_files.append((str(path), stat.S_IMODE(path.stat().st_mode), path.read_bytes()))
        known = Path(options["UserKnownHostsFile"])
        alias = options["HostKeyAlias"]
        lines = [line for line in known.read_text().splitlines() if line.split(" ", 1)[0] == alias]
        if not lines:
            with known.open("a") as out:
                out.write(f"{alias} {self.host_key}\n")
            return None
        if any(line.split(" ", 1)[1] == self.host_key for line in lines):
            return None
        stderr = (
            b"@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            b"@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
            b"@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            b"Host key verification failed.\nfatal: Could not read from remote repository.\n"
        )
        return subprocess.CompletedProcess([], 128, b"", stderr)

    def everything(self) -> str:
        return json.dumps(self.calls)


def clients(recorder: Recorder) -> Clients:
    return Clients(git=GitClient(runner=recorder, resolver=public_resolver))


@pytest.fixture
def ssh_source(db: Session, settings: Settings, remote: Remote) -> Recorder:
    """acme with an SSH URL and a generated deploy key; the "server" is the local repository."""
    assert store_secret(db, settings, "acme", "git_ssh_key") is not None
    set_source(db, "acme", git_source("git@gitlab.com:acme/tempa-config.git", auth={"type": "ssh_key"}))
    return Recorder(remote.bare)


def private_key(db: Session, settings: Settings, name: str = "git_ssh_key") -> bytes:
    value = tenant_secrets.reveal(db, kek_provider(settings), "acme", name)
    assert value is not None
    return value


def test_ssh_with_a_deploy_key_in_a_temp_file_and_host_key_pinning(
    ssh_source: Recorder, remote: Remote, settings: Settings, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    recorder = ssh_source
    catch_up_once(settings, "acme", clients=clients(recorder))
    head = git("rev-parse", "HEAD", cwd=remote.work)
    assert git_versions(db) == [(head, "live")]

    key = private_key(db, settings)
    # The key reached ssh as a 0600 file, removed afterwards; never in argv, the environment or a log.
    assert recorder.key_files and all(
        mode == 0o600 and data.strip() == key.strip() for _, mode, data in recorder.key_files
    )
    assert not any(Path(path).exists() for path, _, _ in recorder.key_files)
    body = key.decode().splitlines()[1]
    assert body not in recorder.everything() and body not in caplog.text

    ls_remote = next(argv for argv, _ in recorder.calls if "ls-remote" in argv)
    assert ls_remote[-2:] == [
        "git@140.82.121.3:acme/tempa-config.git",
        "refs/heads/main",
    ]  # the checked address
    env = next(env for argv, env in recorder.calls if "ls-remote" in argv)
    ssh = env["GIT_SSH_COMMAND"]
    for option in (
        "StrictHostKeyChecking=accept-new",
        "HostKeyAlias=gitlab.com",
        "BatchMode=yes",
        "IdentitiesOnly=yes",
        "ProxyCommand=none",
    ):
        assert option in ssh
    assert env["GIT_ALLOW_PROTOCOL"] == "https:ssh" and env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert not {"HTTP_PROXY", "HTTPS_PROXY", "SSH_AUTH_SOCK"} & set(env)

    # First seen: the host key is pinned in the tenant's settings, audited.
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.platform_settings["git_known_hosts"] == [f"gitlab.com {HOST_KEY}"]
    pinned = db.scalar(select(AuditLog).where(AuditLog.action == "config.source_change"))
    assert pinned is not None and pinned.details == {
        "git_known_hosts": "pinned",
        "host": "gitlab.com",
        "keys": 1,
    }
    assert audit.verify(db).ok


def test_a_changed_host_key_fails_the_sync_until_it_is_reset(
    ssh_source: Recorder,
    remote: Remote,
    settings: Settings,
    db: Session,
    client: TestClient,
    acme_owner: None,
) -> None:
    recorder = ssh_source
    catch_up_once(settings, "acme", clients=clients(recorder))
    first = git_versions(db)
    second = remote.commit({"config/standards/new.md": "# New\n"})

    TRACKER.clear()
    changed = Recorder(
        recorder.bare, host_key=OTHER_KEY
    )  # the server (or someone in between) has another key
    catch_up_once(settings, "acme", clients=clients(changed))
    assert git_versions(db) == first
    state = TRACKER.of("acme")
    assert state is not None and "HostKeyChanged" in state["last_error"]["error"]
    assert "not the one Tempa pinned" in state["last_error"]["error"]
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.platform_settings["git_known_hosts"] == [f"gitlab.com {HOST_KEY}"]

    # The platform owner resets the pinned key: the next sync pins the new one.
    response = client.patch("/v1/tenant/settings", json={"git_known_hosts": None}, headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    reset = db.scalars(
        select(AuditLog).where(AuditLog.action == "config.source_change").order_by(AuditLog.id.desc())
    ).first()
    assert reset is not None
    assert reset.details == {"keys": ["git_known_hosts"], "cleared": ["git_known_hosts"]}
    catch_up_once(settings, "acme", clients=clients(changed))
    assert git_versions(db)[-1] == (second, "live")
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.platform_settings["git_known_hosts"] == [f"gitlab.com {OTHER_KEY}"]
    TRACKER.clear()


def test_https_with_a_token_only_in_the_environment(
    db: Session, settings: Settings, remote: Remote, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    store_secret(db, settings, "acme", "git_token", TOKEN)
    source = git_source(
        "https://gitlab.com/acme/tempa-config.git", auth={"type": "https_token", "username": "oauth2"}
    )
    set_source(db, "acme", source)
    recorder = Recorder(remote.bare)
    catch_up_once(settings, "acme", clients=clients(recorder))
    assert len(git_versions(db)) == 1

    header = "Authorization: Basic " + base64.b64encode(f"oauth2:{TOKEN}".encode()).decode()
    for argv, env in recorder.calls:
        assert TOKEN not in " ".join(argv) and header.split()[-1] not in " ".join(argv)
        assert TOKEN not in json.dumps({k: v for k, v in env.items() if k != "GIT_CONFIG_VALUE_0"})
        assert (env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == (
            "1",
            "http.extraHeader",
            header,
        )
    fetch = next(argv for argv, _ in recorder.calls if "fetch" in argv)
    assert "http.curloptResolve=gitlab.com:443:140.82.121.3" in fetch  # git connects to the checked address
    assert "http.followRedirects=false" in fetch and "credential.helper=" in fetch
    assert fetch[fetch.index("--") + 1] == "https://gitlab.com/acme/tempa-config.git"
    assert TOKEN not in caplog.text and header not in caplog.text


def test_git_errors_never_show_the_secret(tmp_path: Path) -> None:
    def leaky(argv: Sequence[str], *, env: Mapping[str, str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        echoed = f"fatal: unable to access: {env.get('GIT_CONFIG_VALUE_0')} {TOKEN} 401".encode()
        return subprocess.CompletedProcess(list(argv), 128, b"", echoed)

    client = GitClient(runner=leaky, resolver=public_resolver)
    url = git_url.parse("https://gitlab.com/acme/cfg.git")
    with (
        pytest.raises(GitError) as failed,
        client.connect(url, Credentials("https_token", TOKEN.encode())) as conn,
    ):
        conn.head("main")
    assert TOKEN not in str(failed.value) and "[secret]" in str(failed.value)
    assert base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode() not in str(failed.value)


def test_git_gets_a_timeout_and_reports_it() -> None:
    def slow(argv: Sequence[str], *, timeout: float, **_: Any) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(list(argv), timeout)

    client = GitClient(runner=slow, resolver=public_resolver, timeout=7)
    with (
        pytest.raises(GitError, match="no answer within 7s"),
        client.connect(git_url.parse("https://gitlab.com/acme/cfg.git"), Credentials()) as conn,
    ):
        conn.head("main")


def test_ssrf_is_checked_at_every_connection(db: Session, settings: Settings, remote: Remote) -> None:
    set_source(db, "acme", git_source("https://git.acme.example/acme/cfg.git"))
    recorder = Recorder(remote.bare)
    catch_up_once(
        settings, "acme", clients=Clients(git=GitClient(runner=recorder, resolver=answers("10.0.0.8")))
    )
    assert recorder.calls == []  # git never ran
    state = TRACKER.of("acme")
    assert state is not None and "internal address" in state["last_error"]["error"]
    TRACKER.clear()


def test_a_missing_secret_is_a_clear_sync_error(db: Session, settings: Settings, remote: Remote) -> None:
    set_source(db, "acme", git_source("git@gitlab.com:acme/cfg.git", auth={"type": "ssh_key"}))
    catch_up_once(settings, "acme", clients=clients(Recorder(remote.bare)))
    state = TRACKER.of("acme")
    assert state is not None
    assert "git_ssh_key is not set" in state["last_error"]["error"]
    assert "generate it" in state["last_error"]["error"]
    TRACKER.clear()


# --- the API, MCP and webhooks -----------------------------------------------------------------------------


@pytest.fixture
def acme_owner(app: FastAPI, settings: Settings, db: Session, tmp_path: Path) -> None:
    """devleaps (home) and acme with a live config each, acme's platform owner signing in."""
    app.dependency_overrides[get_entra_verifier] = lambda: DirectoriesVerifier(
        ENTRA_TENANT, ACME_ENTRA_TENANT
    )
    row = ensure_tenant(db, "acme")
    row.platform_settings = (row.platform_settings or {}) | {"entra_tenant_ids": [ACME_ENTRA_TENANT]}
    db.commit()
    publish_config(db, CONFIG_FIXTURE, sha="devleaps-1")
    publish_config(db, acme_config(tmp_path / "live"), sha="acme-1")


def test_a_platform_owner_sets_up_a_git_source_with_a_deploy_key(
    client: TestClient, acme_owner: None, db: Session, settings: Settings, app: FastAPI, remote: Remote
) -> None:
    store_secret(db, settings, "acme", "webhook_secret", WEBHOOK_SECRET)
    generated = client.post("/v1/tenant/secrets/git_ssh_key/generate", headers=ACME_OWNER)
    assert generated.status_code == 200, generated.text
    public_key = generated.json()["secret"]["public_key"]
    source = git_source("git@gitlab.com:acme/tempa-config.git", auth={"type": "ssh_key"})
    response = client.patch("/v1/tenant/settings", json={"config_source": source}, headers=ACME_OWNER)
    assert response.status_code == 200, response.text  # not the home tenant, and no installation token needed
    assert response.json()["platform"]["config_source"]["auth"] == {
        "type": "ssh_key",
        "secret": "git_ssh_key",
        "username": None,
    }
    change = db.scalar(select(AuditLog).where(AuditLog.action == "config.source_change"))
    assert change is not None and change.details == {
        "keys": ["config_source"],
        "cleared": [],
        "kind": "git",
        "branch": "main",
        "host": "gitlab.com",
        "path": "config",
        "auth": "ssh_key",
        "secret": "git_ssh_key",
    }

    state = client.get("/v1/config/source", headers=ACME_OWNER)
    assert state.status_code == 200, state.text
    body = state.json()
    assert body["syncable"] is True and body["source"]["kind"] == "git"
    assert body["credentials"]["public_key"] == public_key
    assert body["credentials"]["instructions"].startswith("Add this public key as a read-only deploy key")
    assert "GitLab: the project's Settings → Repository → Deploy keys" in body["credentials"]["instructions"]
    webhook = body["webhook"]
    assert webhook.pop("setup")["gitlab"].startswith("Settings → Webhooks")
    assert webhook == {
        "url": "https://tempa.test/v1/config/source/webhook/acme",
        "secret": "webhook_secret",
        "secret_present": True,
        "branches": ["main"],
    }
    assert "PRIVATE KEY" not in state.text and WEBHOOK_SECRET not in state.text

    recorder = Recorder(remote.bare)
    app.dependency_overrides[get_clients] = lambda: clients(recorder)
    synced = client.post("/v1/config/sync", headers=ACME_OWNER)
    assert synced.status_code == 202, synced.text
    sync = db.scalar(select(AuditLog).where(AuditLog.action == "config.sync"))
    assert sync is not None and (sync.actor, sync.details) == (
        "owner@acme.example",
        {"kind": "git", "trigger": "manual"},
    )
    head = git("rev-parse", "HEAD", cwd=remote.work)
    assert git_versions(db) == [(head, "live")]
    publish = db.scalars(select(AuditLog).where(AuditLog.action == "config.publish")).all()[-1]
    assert (publish.actor, publish.channel) == ("owner@acme.example", "api")
    after = client.get("/v1/config/source", headers=ACME_OWNER).json()
    assert after["last_sync"]["last_run"]["outcome"] == "ingested"
    assert after["last_sync"]["last_run"]["trigger"] == "manual"
    assert after["newest_version"]["source"] == "git" and after["newest_version"]["sha"] == head
    assert after["git_known_hosts"] == [f"gitlab.com {HOST_KEY}"]
    assert audit.verify(db).ok
    TRACKER.clear()


def test_a_git_source_without_its_key_says_how_to_get_one(client: TestClient, acme_owner: None) -> None:
    source = git_source("git@gitlab.com:acme/tempa-config.git", auth={"type": "ssh_key"})
    assert (
        client.patch("/v1/tenant/settings", json={"config_source": source}, headers=ACME_OWNER).status_code
        == 200
    )
    body = client.get("/v1/config/source", headers=ACME_OWNER).json()
    assert body["credentials"]["present"] is False
    assert "POST /v1/tenant/secrets/git_ssh_key/generate" in body["credentials"]["instructions"]
    assert body["webhook"]["secret_present"] is False


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://127.0.0.1/acme/cfg.git", "not a public address"),
        ("https://oauth2:glpat-x@gitlab.com/acme/cfg.git", "no credentials in the URL"),
        ("file:///srv/git/cfg.git", "file:// URLs are not allowed"),
    ],
)
def test_the_api_refuses_a_url_tempa_must_not_reach(
    client: TestClient, acme_owner: None, url: str, message: str
) -> None:
    response = client.patch(
        "/v1/tenant/settings", json={"config_source": git_source(url)}, headers=ACME_OWNER
    )
    assert response.status_code == 422 and message in response.text
    assert "glpat-x" not in response.text.replace(url, "")


def test_a_non_home_tenant_with_its_own_github_token_may_have_a_github_source(
    client: TestClient, app: FastAPI, acme_owner: None, db: Session, settings: Settings
) -> None:
    readable = FakeGitHub()
    readable.heads["main"] = "a" * 40  # TEMPA-235: the source is set once Tempa can read it
    app.dependency_overrides[get_clients] = lambda: Clients(github=readable.client)
    source = {"kind": "github", "repo": "acme/tempa-config"}
    refused = client.patch("/v1/tenant/settings", json={"config_source": source}, headers=ACME_OWNER)
    assert refused.status_code == 422 and refused.json()["detail"] == ts.NEEDS_OWN_CREDENTIALS
    store_secret(db, settings, "acme", "git_token:github", TOKEN)
    named = source | {"credentials": "git_token:github"}
    response = client.patch("/v1/tenant/settings", json={"config_source": named}, headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    assert set(ts.config_sources(db, settings)) >= {"acme"}
    change = db.scalar(select(AuditLog).where(AuditLog.action == "config.source_change"))
    assert change is not None and change.details["secret"] == "git_token:github"
    assert TOKEN not in json.dumps(change.details)


def test_only_platform_owners_see_and_sync_the_source(client: TestClient, acme_owner: None) -> None:
    for who in (LEAD,):
        assert client.get("/v1/config/source", headers=who).status_code == 403
        assert client.post("/v1/config/sync", headers=who).status_code == 403
    assert client.post("/v1/config/sync", headers=ACME_OWNER).status_code == 409  # no source


def test_mcp_tools_show_the_source_and_sync_it(
    client: TestClient, acme_owner: None, db: Session, app: FastAPI, remote: Remote, allow_file: None
) -> None:
    set_source(db, "acme", git_source(remote.url))
    app.dependency_overrides[get_clients] = lambda: Clients()
    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, body = mcp.call(client, owner, "get_config_source")
    assert ok and body["source"]["url"] == remote.url
    ok, body = mcp.call(client, owner, "sync_config_now")
    assert ok and body["status"] == "accepted" and body["run"]
    assert len(git_versions(db)) == 1
    sync = db.scalar(select(AuditLog).where(AuditLog.action == "config.sync"))
    assert sync is not None and sync.channel == "mcp"
    TRACKER.clear()


def test_mcp_sets_a_git_source_with_a_deploy_key(
    client: TestClient, acme_owner: None, db: Session, settings: Settings
) -> None:
    """TEMPA-094: an agent points the config at a Git repo without writing the settings JSON itself."""
    settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())
    owner = ACME_OWNER["Authorization"].removeprefix("Bearer ")
    ok, generated = mcp.call(client, owner, "generate_deploy_key")
    assert ok, generated
    ok, body = mcp.call(
        client, owner, "set_git_source", url="git@gitlab.com:acme/tempa-config.git", path="config"
    )
    assert ok, body
    assert body["platform"]["config_source"] == {
        "kind": "git",
        "url": "git@gitlab.com:acme/tempa-config.git",
        "branch": "main",
        "path": "config",
        "auth": {"type": "ssh_key", "secret": "git_ssh_key", "username": None},  # the default for ssh
        "sync_interval_seconds": 300,
    }
    change = db.scalar(select(AuditLog).where(AuditLog.action == "config.source_change"))
    assert change is not None and (change.channel, change.details["host"]) == ("mcp", "gitlab.com")
    ok, state = mcp.call(client, owner, "get_config_source")
    assert ok and state["credentials"]["public_key"] == generated["secret"]["public_key"]

    ok, body = mcp.call(client, owner, "set_git_source", url="https://gitlab.com/acme/public-cfg.git")
    assert ok and body["platform"]["config_source"]["auth"]["type"] == "none"  # the default for https
    ok, text = mcp.call(client, owner, "set_git_source", url="http://gitlab.com/acme/cfg.git")
    assert not ok and "422: http:// is not allowed" in text
    lead = LEAD["Authorization"].removeprefix("Bearer ")
    ok, text = mcp.call(client, lead, "set_git_source", url="https://gitlab.com/acme/cfg.git")
    assert not ok and "403" in text


# --- generic push webhooks (GitLab, Bitbucket, Azure DevOps) -----------------------------------------------


@pytest.fixture
def hooked(app: FastAPI, acme_git: Remote, db: Session, settings: Settings) -> Remote:
    store_secret(db, settings, "acme", "webhook_secret", WEBHOOK_SECRET)
    app.dependency_overrides[get_clients] = lambda: Clients()
    return acme_git


def gitlab(secret: str) -> dict[str, str]:
    return {"X-Gitlab-Token": secret, "X-Gitlab-Event": "Push Hook"}


def signed(secret: str, body: bytes) -> dict[str, str]:
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature": signature, "X-Event-Key": "repo:push"}


def basic(secret: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"tempa:{secret}".encode()).decode()}


BODY = b'{"object_kind": "push", "ref": "refs/heads/main"}'


@pytest.mark.parametrize(
    ("headers", "actor"),
    [
        (gitlab(WEBHOOK_SECRET), "webhook:gitlab"),
        (signed(WEBHOOK_SECRET, BODY), "webhook:bitbucket"),
        (basic(WEBHOOK_SECRET), "webhook:git"),
        ({"X-Tempa-Token": WEBHOOK_SECRET}, "webhook:git"),
    ],
)
def test_a_verified_push_webhook_syncs_the_tenant(
    client: TestClient, hooked: Remote, db: Session, headers: dict[str, str], actor: str
) -> None:
    response = client.post("/v1/config/webhook/git/acme", content=BODY, headers=headers)
    assert response.status_code == 202 and response.json() == {"status": "accepted"}
    head = git("rev-parse", "HEAD", cwd=hooked.work)
    assert git_versions(db) == [(head, "live")]
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and (entry.actor, entry.channel) == (actor, "webhook")
    TRACKER.clear()


@pytest.mark.parametrize(
    ("tenant", "headers"),
    [
        ("acme", gitlab("wrong-secret-0123456789")),
        ("acme", signed("wrong-secret-0123456789", BODY)),
        ("acme", {"X-Hub-Signature": "sha256=" + "0" * 64}),
        ("acme", basic("wrong")),
        ("acme", {}),
        ("devleaps", gitlab(WEBHOOK_SECRET)),  # another tenant's secret
        ("nobody", gitlab(WEBHOOK_SECRET)),
        ("Not A Tenant", gitlab(WEBHOOK_SECRET)),
    ],
)
def test_an_unverified_push_webhook_is_refused(
    client: TestClient, hooked: Remote, db: Session, tenant: str, headers: dict[str, str]
) -> None:
    response = client.post(f"/v1/config/webhook/git/{tenant}", content=BODY, headers=headers)
    assert response.status_code == 401 and response.json() == {"detail": "Unauthorized"}
    assert git_versions(db) == []


def test_a_verified_webhook_for_a_tenant_without_a_source_is_ignored(
    client: TestClient, db: Session, settings: Settings, app: FastAPI
) -> None:
    store_secret(db, settings, "acme", "webhook_secret", WEBHOOK_SECRET)
    response = client.post("/v1/config/webhook/git/acme", content=BODY, headers=gitlab(WEBHOOK_SECRET))
    assert response.json() == {"status": "ignored", "reason": "no config source"}


def test_no_secret_value_is_logged_by_a_sync_or_a_webhook(
    client: TestClient, hooked: Remote, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client.post("/v1/config/webhook/git/acme", content=BODY, headers=gitlab("wrong-secret-0123456789"))
    client.post("/v1/config/webhook/git/acme", content=BODY, headers=gitlab(WEBHOOK_SECRET))
    assert WEBHOOK_SECRET not in caplog.text and "wrong-secret" not in caplog.text
    TRACKER.clear()


@pytest.fixture(autouse=True)
def _clean_tracker() -> Iterator[None]:
    yield
    TRACKER.clear()
