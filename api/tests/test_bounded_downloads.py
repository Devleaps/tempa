"""Downloads and extraction on the sync and pull-request paths are bounded (TEMPA-221, SEC-A9).

Before, the GitHub tarball was read whole into memory and every member extracted before the bundle caps
applied, and `git fetch --depth=1` could write a pack of any size. Fork pull requests are covered in
tests/test_github_app.py.
"""

import io
import os
import signal
import subprocess
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from tempa_api.services import git_client, git_url, github
from tempa_api.services.config_store import BundleError
from tempa_api.services.git_client import Credentials, GitClient, GitError, run
from tests.test_git_source import Recorder, Remote, public_resolver


def tarball(files: dict[str, bytes], top: str = "org-repo-abc") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# --- the tarball's members are checked before anything is written ------------------------------------------


def test_a_member_larger_than_a_file_may_be_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github, "MAX_FILE_BYTES", 100)
    data = tarball({"tenant.yaml": b"id: x\n", "big.md": b"x" * 101})
    with pytest.raises(BundleError, match="big.md: larger than"):
        github.extract_tarball(data, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_too_much_in_all_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "MAX_BUNDLE_BYTES", 250)
    data = tarball({f"f{i}.md": b"x" * 100 for i in range(3)})
    with pytest.raises(BundleError, match="in all"):
        github.extract_tarball(data, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_too_many_entries_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "MAX_MEMBERS", 5)
    data = tarball({f"f{i}.md": b"x" for i in range(6)})
    with pytest.raises(BundleError, match="more than 5 entries"):
        github.extract_tarball(data, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_tarball_within_the_caps_is_extracted(tmp_path: Path) -> None:
    github.extract_tarball(tarball({"tenant.yaml": b"id: x\n", "nodes/a/node.yaml": b"k\n"}), tmp_path)
    assert (tmp_path / "tenant.yaml").read_text() == "id: x\n"


# --- the download is read in chunks and capped -------------------------------------------------------------


def client_answering(body: bytes) -> github.GitHub:
    client = github.GitHub("t")
    client.client = httpx.Client(
        base_url="https://api.github.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body)),
    )
    return client


def test_a_download_larger_than_the_cap_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "MAX_TARBALL_BYTES", 1000)
    with pytest.raises(BundleError, match="archive is larger than"):
        client_answering(os.urandom(5000)).fetch("acme/cfg", "abc", tmp_path)
    assert list(tmp_path.iterdir()) == []
    client_answering(tarball({"tenant.yaml": b"id: x\n"})).fetch("acme/cfg", "abc", tmp_path)
    assert (tmp_path / "tenant.yaml").exists()


# --- git writes no file larger than the cap ----------------------------------------------------------------


def sh(command: str, cwd: Path, limit: int | None = None) -> subprocess.CompletedProcess[bytes]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    return run(["sh", "-c", command], env=env, cwd=str(cwd), stdin=None, timeout=20, file_size_limit=limit)


def test_a_command_that_writes_too_large_a_file_is_killed(tmp_path: Path) -> None:
    done = sh("exec head -c 100000 /dev/zero > big", tmp_path, limit=10_000)
    assert done.returncode == -signal.SIGXFSZ
    assert (tmp_path / "big").stat().st_size <= 10_000
    assert sh("head -c 5000 /dev/zero > small", tmp_path, limit=10_000).returncode == 0


def test_the_default_limit_applies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(git_client, "MAX_GIT_FILE_BYTES", 10_000)
    assert sh("exec head -c 100000 /dev/zero > big", tmp_path).returncode == -signal.SIGXFSZ


def test_a_real_fetch_of_too_large_a_repository_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Remote(tmp_path / "server")
    server.commit({"tenant.yaml": "id: acme\n", "noise.bin": os.urandom(200_000).hex()})
    client = GitClient(runner=Recorder(server.bare), resolver=public_resolver)
    url = git_url.parse("https://gitlab.com/acme/cfg.git")
    with client.connect(url, Credentials()) as conn:
        assert conn.fetch("main").sha  # within the default limit
    monkeypatch.setattr(git_client, "MAX_GIT_FILE_BYTES", 50_000)
    with pytest.raises(GitError, match="too large"), client.connect(url, Credentials()) as conn:
        conn.fetch("main")


def test_a_killed_fetch_is_a_clear_error() -> None:
    def too_large(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(list(argv), -signal.SIGXFSZ, b"", b"")

    client = GitClient(runner=too_large, resolver=public_resolver)
    with (
        pytest.raises(GitError, match="too large"),
        client.connect(git_url.parse("https://gitlab.com/acme/cfg.git"), Credentials()) as conn,
    ):
        conn.fetch("main")
