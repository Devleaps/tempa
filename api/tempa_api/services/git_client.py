"""Read a config tree from any Git server with the system `git` binary (TEMPA-079).

One `GitClient.connect(...)` is one short-lived scratch folder (`tempfile`, mode 0700, removed afterwards)
with:

- a bare repository the branch head is shallow-fetched into (`--depth 1`, no tags, no submodules); the tree is
  then read from Git's objects (`ls-tree`, `cat-file`), so nothing from the repo is ever checked out: no
  symlinks, hooks, filters or attributes run. Sizes and counts are checked against the config store's caps
  before a blob is read.
- for SSH, the tenant's private key in a 0600 file next to a `known_hosts` file with the tenant's pinned host
  keys. ssh runs with `StrictHostKeyChecking=accept-new` (first seen: pinned; changed: refused,
  `HostKeyChanged`), no ssh config, agent, password or keyboard prompts, and `HostKeyAlias` = the host's name,
  because it connects to the checked IP address (`git_url.resolve`).
- for HTTPS, a token sent as an `Authorization` header that git reads from its environment
  (`GIT_CONFIG_COUNT`/`KEY`/`VALUE`), pinned to the checked address (`http.curloptResolve`), redirects off.

What git runs with is fully controlled: a minimal environment (no proxy, no user or system git config, no
terminal prompts), `GIT_ALLOW_PROTOCOL` limited to https and ssh, and a timeout per command. A secret never
appears in a command line (only the key file's path does), in an exception or in a log line: git's error
output is scrubbed of it before it is used.
"""

import base64
import logging
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from tempa_api.services import git_url
from tempa_api.services.config_store import (
    EXECUTABLE,
    MAX_BUNDLE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    REGULAR,
    Bundle,
    BundleError,
    BundleFile,
    check_path,
)
from tempa_api.services.git_url import GitUrl, Resolver

log = logging.getLogger(__name__)

AuthType = Literal["none", "ssh_key", "https_token"]
DEFAULT_TIMEOUT = 60.0
"""Seconds per git command (a fetch of a config repo takes a second or two)."""
DEFAULT_USERNAME = "x-access-token"
"""The user name an HTTPS token is sent with (Basic auth): GitHub's; GitLab, Bitbucket and Azure DevOps accept
any for their tokens, except a GitLab deploy token (its own user name) and Bitbucket access tokens
(`x-token-auth`)."""
MAX_ERROR = 300


class GitError(Exception):
    """A sync that could not read the repo. The message is safe to show and to log (no secret in it)."""


class HostKeyChanged(GitError):
    """The SSH server presented another host key than the one pinned for the tenant."""


class BranchMissing(GitError):
    """The repository has no branch of that name."""


@dataclass(frozen=True)
class Credentials:
    type: AuthType = "none"
    secret: bytes | None = field(default=None, repr=False)
    """The private key (ssh_key) or the token (https_token), from the tenant's secret store."""
    username: str = DEFAULT_USERNAME

    def scrub(self, text: str) -> str:
        """`text` with the secret (and the header that carries it) replaced, for errors and logs."""
        if not self.secret:
            return text
        value = self.secret.decode(errors="replace")
        for needle in (value, _basic(self.username, self.secret), *value.splitlines()):
            if needle and len(needle) >= 4:
                text = text.replace(needle, "[secret]")
        return text


@dataclass(frozen=True)
class Fetched:
    sha: str
    bundle: Bundle | BundleError


COMMITTER_NAME = "Tempa"
COMMITTER_EMAIL = "tempa@users.noreply.tempa.dev"
"""Who commits what Tempa pushes (TEMPA-090); the author is the person who asked for it."""


@dataclass(frozen=True)
class Commit:
    """A commit Tempa pushes to a new branch."""

    branch: str
    message: str
    author_name: str
    author_email: str


class Runner(Protocol):
    def __call__(
        self, argv: Sequence[str], *, env: Mapping[str, str], cwd: str, stdin: bytes | None, timeout: float
    ) -> subprocess.CompletedProcess[bytes]: ...


MAX_GIT_FILE_BYTES = 4 * MAX_BUNDLE_BYTES
"""The largest file a git command may write (its pack of a shallow fetch, TEMPA-221): RLIMIT_FSIZE, so a huge
repository cannot fill the pod's disk. A bundle is far smaller."""

_LAUNCH = (
    "import os, resource, signal, sys\n"
    "signal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
    "limit = int(sys.argv[1])\n"
    "resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))\n"
    "os.execvp(sys.argv[2], sys.argv[2:])\n"
)
"""Sets the file size limit in a fresh interpreter, then becomes git. (`preexec_fn` would do it in the forked
child of this threaded process, which Python warns can deadlock.)"""


def run(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: str,
    stdin: bytes | None,
    timeout: float,
    file_size_limit: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one git command (no shell), writing no file larger than `file_size_limit` (default
    `MAX_GIT_FILE_BYTES`; a larger write kills it with SIGXFSZ)."""
    limit = MAX_GIT_FILE_BYTES if file_size_limit is None else file_size_limit
    launch = [sys.executable, "-I", "-c", _LAUNCH, str(limit), *argv]
    return subprocess.run(  # noqa: S603 - argv is built here, never from a shell string
        launch, env=dict(env), cwd=cwd, input=stdin, capture_output=True, timeout=timeout, check=False
    )


def _too_large(done: subprocess.CompletedProcess[bytes]) -> bool:
    """git (or a helper it ran, such as index-pack) hit the file size limit."""
    killed = done.returncode in (-signal.SIGXFSZ, 128 + signal.SIGXFSZ)
    return killed or (done.returncode != 0 and f"signal {int(signal.SIGXFSZ)}".encode() in done.stderr)


def _basic(username: str, secret: bytes) -> str:
    return base64.b64encode(username.encode() + b":" + secret).decode()


def _known_hosts_text(lines: Sequence[str]) -> str:
    return "".join(f"{line.strip()}\n" for line in lines if line.strip())


def read_known_hosts(path: Path) -> tuple[str, ...]:
    if not path.exists():
        return ()
    return tuple(line.strip() for line in path.read_text().splitlines() if line.strip())


class GitClient:
    """Builds connections; `runner` and `resolver` are what tests replace."""

    def __init__(
        self,
        *,
        runner: Runner = run,
        resolver: Resolver = socket.getaddrinfo,
        timeout: float = DEFAULT_TIMEOUT,
        git: str = "git",
    ) -> None:
        self.runner = runner
        self.resolver = resolver
        self.timeout = timeout
        self.git = git

    @contextmanager
    def connect(
        self, url: GitUrl, credentials: Credentials, known_hosts: Sequence[str] = ()
    ) -> Iterator["GitConnection"]:
        """A connection to `url` (resolved and checked now). Its scratch folder, with the key file, is
        removed when the block ends, whatever happens."""
        if url.is_ssh and credentials.type != "ssh_key":
            raise GitError("an ssh URL needs auth type ssh_key (a deploy key)")
        if url.scheme == "https" and credentials.type == "ssh_key":
            raise GitError("an https URL takes auth type https_token or none, not ssh_key")
        if credentials.type != "none" and not credentials.secret:
            raise GitError("the config source's secret is not set (or does not decrypt)")
        try:
            address = git_url.resolve(url, self.resolver)
        except git_url.GitUrlError as exc:
            raise GitError(str(exc)) from None
        with tempfile.TemporaryDirectory(prefix="tempa-git-") as tmp:
            yield GitConnection(self, Path(tmp), url, address, credentials, tuple(known_hosts))


class GitConnection:
    def __init__(
        self,
        client: GitClient,
        tmp: Path,
        url: GitUrl,
        address: str,
        credentials: Credentials,
        known_hosts: tuple[str, ...],
    ) -> None:
        self.client = client
        self.tmp = tmp
        self.url = url
        self.address = address
        self.credentials = credentials
        self.known_hosts = known_hosts
        """The tenant's pinned host keys; after an SSH command, including any key seen for the first time."""
        self.home = tmp / "home"
        self.home.mkdir(mode=0o700)
        self.repo = tmp / "repo.git"
        self.known_hosts_file = tmp / "known_hosts"
        self.known_hosts_file.write_text(_known_hosts_text(known_hosts))
        self.key_file: Path | None = None
        if credentials.type == "ssh_key" and credentials.secret:
            self.key_file = tmp / "key"
            fd = os.open(self.key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(credentials.secret.rstrip(b"\n") + b"\n")  # ssh wants the final newline
        self.env = self._env()

    # --- what git runs with ---------------------------------------------------------------------------

    def remote(self) -> str:
        """The URL git is given: for SSH the checked address, for HTTPS the name (pinned by `config`)."""
        if self.url.is_ssh and self.address:
            return self.url.at(self.address)
        return self.url.raw

    def ssh_command(self) -> str:
        assert self.key_file is not None
        args = [
            "ssh",
            "-F",
            os.devnull,
            "-i",
            str(self.key_file),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "IdentityAgent=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "PasswordAuthentication=no",
            "-o",
            "KbdInteractiveAuthentication=no",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            f"UserKnownHostsFile={self.known_hosts_file}",
            "-o",
            f"GlobalKnownHostsFile={os.devnull}",
            "-o",
            f"HostKeyAlias={self.url.host}",
            "-o",
            "HashKnownHosts=no",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "ProxyCommand=none",
            "-o",
            "ProxyJump=none",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=2",
        ]
        return " ".join(shlex.quote(a) for a in args)

    def _env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self.home),
            "LANG": "C",
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "file" if self.url.scheme == "file" else "https:ssh",
            "GIT_HTTP_LOW_SPEED_LIMIT": "1024",
            "GIT_HTTP_LOW_SPEED_TIME": "30",
        }
        if self.url.is_ssh:
            env["GIT_SSH_COMMAND"] = self.ssh_command()
            env["GIT_SSH_VARIANT"] = "ssh"
        if self.credentials.type == "https_token" and self.credentials.secret:
            # Only through the environment: never on the command line (visible in `ps`) or in a file.
            header = f"Authorization: Basic {_basic(self.credentials.username, self.credentials.secret)}"
            env |= {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": header,
            }
        return env

    def config(self) -> list[str]:
        """`-c` options (none secret) for every command."""
        options = [
            "credential.helper=",
            "core.hooksPath=" + os.devnull,
            "core.fsmonitor=false",
            "core.askPass=",
            "http.followRedirects=false",
            "transfer.fsckObjects=true",
            "fetch.recurseSubmodules=false",
            "protocol.version=2",
        ]
        if self.url.scheme == "https" and self.address:
            literal = f"[{self.address}]" if ":" in self.address else self.address
            options.append(f"http.curloptResolve={self.url.host}:{self.url.effective_port}:{literal}")
        return [arg for option in options for arg in ("-c", option)]

    def _git(
        self, *args: str, stdin: bytes | None = None, what: str, env: Mapping[str, str] | None = None
    ) -> bytes:
        argv = [self.client.git, *self.config(), *args]
        try:
            done = self.client.runner(
                argv,
                env={**self.env, **(env or {})},
                cwd=str(self.tmp),
                stdin=stdin,
                timeout=self.client.timeout,
            )
        except subprocess.TimeoutExpired:
            raise GitError(
                f"{what} {self.url.host or 'the repo'}: no answer within {self.client.timeout:.0f}s"
            ) from None
        except OSError as exc:
            raise GitError(f"{what}: git could not run ({exc.strerror or type(exc).__name__})") from None
        finally:
            if self.url.is_ssh:
                self.known_hosts = read_known_hosts(self.known_hosts_file)
        if _too_large(done):
            raise GitError(
                f"{what} {self.url.host or 'the repo'}: the repository is too large "
                f"(more than {MAX_GIT_FILE_BYTES // 2**20} MiB in one file)"
            )
        if done.returncode != 0:
            raise self._failure(what, done.stderr)
        return done.stdout

    def _failure(self, what: str, stderr: bytes) -> GitError:
        text = self.credentials.scrub(stderr.decode(errors="replace"))
        if "REMOTE HOST IDENTIFICATION HAS CHANGED" in text or (
            "Host key verification failed" in text and self.known_hosts
        ):
            return HostKeyChanged(
                f"the SSH host key of {self.url.host} is not the one Tempa pinned when it first connected; "
                "if the server's key really changed, reset the pinned keys (PATCH /v1/tenant/settings "
                '{"git_known_hosts": null}) and sync again'
            )
        lines = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("@@@")]
        detail = " / ".join(lines[-3:])[:MAX_ERROR] or "no error output"
        return GitError(f"{what} failed: {detail}")

    # --- the operations --------------------------------------------------------------------------------

    def head(self, branch: str) -> str:
        """The sha at the tip of `branch` on the server (`git ls-remote`)."""
        ref = f"refs/heads/{branch}"
        out = self._git("ls-remote", "--refs", "--", self.remote(), ref, what="reading the branch head of")
        for line in out.decode(errors="replace").splitlines():
            sha, _, name = line.partition("\t")
            if name.strip() == ref:
                return sha.strip()
        raise BranchMissing(f"branch {branch!r} does not exist on {self.url.host or 'the repo'}")

    def fetch(self, branch: str, path: str = "") -> Fetched:
        """Shallow-fetch `branch` and read the tree under `path` (a folder, '' for the root) as a bundle. A
        tree that cannot be a bundle (too large, a link, no such folder) comes back as a BundleError."""
        self._git("init", "--quiet", "--bare", str(self.repo), what="preparing")
        self._git(
            f"--git-dir={self.repo}",
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            "--no-recurse-submodules",
            "--",
            self.remote(),
            f"+refs/heads/{branch}:refs/tempa/head",
            what="fetching from",
        )
        sha = self._git(
            f"--git-dir={self.repo}", "rev-parse", "--verify", "refs/tempa/head^{commit}", what="reading"
        )
        commit = sha.decode().strip()
        return Fetched(commit, self._bundle(commit, path))

    def _bundle(self, commit: str, path: str) -> Bundle | BundleError:
        folder = path.strip("/")
        if folder:
            try:
                check_path(folder)
            except BundleError as exc:
                return exc
        treeish = f"{commit}:{folder}" if folder else commit
        try:
            listing = self._git(
                f"--git-dir={self.repo}", "ls-tree", "-r", "-l", "-z", treeish, what="listing"
            )
        except GitError:
            return BundleError(f"{folder}: no such folder in the branch at {commit[:12]}")
        entries: list[tuple[str, str, str]] = []
        total = 0
        for record in listing.split(b"\0"):
            if not record:
                continue
            meta, _, name = record.partition(b"\t")
            mode, kind, obj, size = meta.decode().split()
            rel = name.decode(errors="replace")
            if kind != "blob" or mode not in (REGULAR, EXECUTABLE):
                what = "a symbolic link" if mode == "120000" else "a submodule" if kind == "commit" else mode
                return BundleError(f"{rel}: {what}; a config bundle has regular files only")
            if int(size) > MAX_FILE_BYTES:
                return BundleError(f"{rel}: larger than {MAX_FILE_BYTES // 1024 // 1024} MiB")
            total += int(size)
            if len(entries) >= MAX_FILES:
                return BundleError(f"more than {MAX_FILES} files")
            entries.append((rel, mode, obj))
        if total > MAX_BUNDLE_BYTES:
            return BundleError(f"larger than {MAX_BUNDLE_BYTES // 1024 // 1024} MiB in all")
        if not entries:
            return BundleError(f"{folder or 'the branch'}: no files at {commit[:12]}")
        objects = self._git(
            f"--git-dir={self.repo}",
            "cat-file",
            "--batch",
            stdin="".join(f"{obj}\n" for _, _, obj in entries).encode(),
            what="reading",
        )
        files: list[BundleFile] = []
        offset = 0
        for rel, mode, obj in entries:
            end = objects.index(b"\n", offset)
            header = objects[offset:end].decode().split()
            if len(header) != 3 or header[0] != obj or header[1] != "blob":
                raise GitError(f"reading {rel}: unexpected answer from git cat-file")
            length = int(header[2])
            data = objects[end + 1 : end + 1 + length]
            offset = end + 1 + length + 1  # the content is followed by a newline
            files.append(BundleFile(rel, data, mode))
        try:
            return Bundle.of(files)
        except BundleError as exc:
            return exc

    # --- writing a branch (TEMPA-090, TEMPA-089) ------------------------------------------------------------

    def branch_exists(self, branch: str) -> bool:
        try:
            self.head(branch)
        except GitError as exc:
            if "does not exist" in str(exc):
                return False
            raise
        return True

    def default_branch(self) -> str | None:
        """The branch the server's HEAD points at (`ls-remote --symref`), or None when it does not say."""
        out = self._git(
            "ls-remote", "--symref", "--", self.remote(), "HEAD", what="reading the default branch of"
        )
        for line in out.decode(errors="replace").splitlines():
            if line.startswith("ref: ") and line.endswith("\tHEAD"):
                return line[5:].split("\t", 1)[0].removeprefix("refs/heads/")
        return None

    def push_tree(self, base: Fetched, path: str, bundle: Bundle, target: Commit) -> str | None:
        """Commit `bundle` as the folder `path` (the whole tree for '') on top of `base` (what `fetch` read:
        the other files of the repo stay as they are) and push it to the new branch `target.branch`, which
        must not exist (no force, never an existing branch). The new commit's sha, or None when the tree is
        the same as the base's (nothing pushed). Blobs are written by `hash-object` from a scratch folder and
        the tree is built in a private index: nothing is checked out, no hooks or filters run."""
        if self.branch_exists(target.branch):
            raise GitError(f"branch {target.branch!r} exists already on {self.url.host or 'the repo'}")
        folder = path.strip("/")
        work = self.tmp / "work"
        work.mkdir(exist_ok=True)
        blobs = self.tmp / "blobs"
        blobs.mkdir(exist_ok=True)
        index = {"GIT_INDEX_FILE": str(self.tmp / "index")}
        tree = [f"--git-dir={self.repo}", f"--work-tree={work}"]
        if folder:
            self._git(*tree, "read-tree", base.sha, what="reading the tree", env=index)
            self._git(
                *tree,
                "rm",
                "-r",
                "--cached",
                "--quiet",
                "--ignore-unmatch",
                "--",
                folder,
                what="replacing",
                env=index,
            )
        else:
            self._git(*tree, "read-tree", "--empty", what="reading the tree", env=index)
        paths = []
        for i, item in enumerate(bundle.files):
            blob = blobs / str(i)
            blob.write_bytes(item.data)
            paths.append(str(blob))
        shas = self._git(
            f"--git-dir={self.repo}",
            "hash-object",
            "-w",
            "--no-filters",
            "--stdin-paths",
            stdin="".join(f"{p}\n" for p in paths).encode(),
            what="storing the files",
        ).split()
        prefix = f"{folder}/" if folder else ""
        entries = b"".join(
            f"{item.mode} {sha.decode()}\t{prefix}{item.path}".encode() + b"\0"
            for item, sha in zip(bundle.files, shas, strict=True)
        )
        self._git(
            *tree, "update-index", "-z", "--add", "--index-info", stdin=entries, what="indexing", env=index
        )
        new_tree = self._git(*tree, "write-tree", what="writing the tree", env=index).decode().strip()
        old_tree = (
            self._git(f"--git-dir={self.repo}", "rev-parse", f"{base.sha}^{{tree}}", what="reading")
            .decode()
            .strip()
        )
        if new_tree == old_tree:
            return None
        author = {
            "GIT_AUTHOR_NAME": target.author_name,
            "GIT_AUTHOR_EMAIL": target.author_email,
            "GIT_COMMITTER_NAME": COMMITTER_NAME,
            "GIT_COMMITTER_EMAIL": COMMITTER_EMAIL,
        }
        commit = (
            self._git(
                f"--git-dir={self.repo}",
                "commit-tree",
                new_tree,
                "-p",
                base.sha,
                "-F",
                "-",
                stdin=target.message.encode(),
                what="committing",
                env=author,
            )
            .decode()
            .strip()
        )
        self._git(
            f"--git-dir={self.repo}",
            "push",
            "--quiet",
            "--no-verify",
            "--",
            self.remote(),
            f"{commit}:refs/heads/{target.branch}",
            what="pushing to",
        )
        return commit
