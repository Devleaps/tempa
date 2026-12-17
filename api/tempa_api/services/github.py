"""GitHub access for the config repo: read the branch head, download a commit and report a commit status."""

import io
import tarfile
from pathlib import Path
from typing import Literal, Protocol

import httpx

from tempa_api.services.config_store import MAX_BUNDLE_BYTES, MAX_FILE_BYTES, MAX_FILES, BundleError

StatusState = Literal["pending", "success", "failure", "error"]
STATUS_CONTEXT = "tempa/config"
MAX_TARBALL_BYTES = MAX_BUNDLE_BYTES
"""The compressed archive GitHub sends: never larger than what it may unpack to."""
MAX_MEMBERS = 2 * MAX_FILES
"""Files and the folders that hold them."""


class ConfigSource(Protocol):
    def head(self, repo: str, branch: str) -> str:
        """The sha of the commit at the tip of `branch`."""

    def fetch(self, repo: str, sha: str, dest: Path) -> None:
        """Write the repo's tree at `sha` into `dest` (an empty directory)."""

    def set_status(
        self, repo: str, sha: str, state: StatusState, description: str, target_url: str
    ) -> None: ...


class PullRequests(Protocol):
    def open_pull(self, repo: str, head: str, base: str, title: str, body: str) -> tuple[int, str]:
        """Open a pull request from branch `head` into `base`: its number and web URL (TEMPA-089)."""


class GitHub:
    def __init__(self, token: str, api_url: str = "https://api.github.com", timeout: float = 20.0) -> None:
        self.client = httpx.Client(
            base_url=api_url,
            timeout=timeout,
            follow_redirects=True,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def head(self, repo: str, branch: str) -> str:
        response = self.client.get(
            f"/repos/{repo}/commits/{branch}", headers={"Accept": "application/vnd.github.sha"}
        )
        response.raise_for_status()
        return response.text.strip()

    def fetch(self, repo: str, sha: str, dest: Path) -> None:
        extract_tarball(self._download(f"/repos/{repo}/tarball/{sha}"), dest)

    def _download(self, path: str) -> bytes:
        """The response body, read in chunks and refused once it passes `MAX_TARBALL_BYTES` (TEMPA-221)."""
        with self.client.stream("GET", path) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_TARBALL_BYTES:
                    raise BundleError(f"the repo archive is larger than {MAX_TARBALL_BYTES // 2**20} MiB")
        return bytes(data)

    def set_status(self, repo: str, sha: str, state: StatusState, description: str, target_url: str) -> None:
        response = self.client.post(
            f"/repos/{repo}/statuses/{sha}",
            json={
                "state": state,
                "description": description[:140],
                "context": STATUS_CONTEXT,
                "target_url": target_url,
            },
        )
        response.raise_for_status()

    def open_pull(self, repo: str, head: str, base: str, title: str, body: str) -> tuple[int, str]:
        response = self.client.post(
            f"/repos/{repo}/pulls", json={"title": title, "head": head, "base": base, "body": body}
        )
        response.raise_for_status()
        data = response.json()
        return int(data["number"]), str(data["html_url"])


def extract_tarball(data: bytes, dest: Path) -> None:
    """GitHub tarballs have one top-level folder (`org-repo-sha/`); strip it. Only plain files and dirs.

    The bundle's caps are checked on the members' headers before anything is written (TEMPA-221): one file
    at most `MAX_FILE_BYTES`, all of them `MAX_BUNDLE_BYTES`, at most `MAX_MEMBERS` entries. A header is read
    before its data is decompressed, so an archive that claims a huge member stops there."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = []
        total = count = 0
        while (member := tar.next()) is not None:
            count += 1
            if count > MAX_MEMBERS:
                raise BundleError(f"the repository archive has more than {MAX_MEMBERS} entries")
            parts = Path(member.name).parts
            if len(parts) < 2 or not (member.isfile() or member.isdir()):
                continue
            if member.isfile():
                if member.size > MAX_FILE_BYTES:
                    raise BundleError(f"{Path(*parts[1:])}: larger than {MAX_FILE_BYTES // 2**20} MiB")
                total += member.size
                if total > MAX_BUNDLE_BYTES:
                    raise BundleError(f"larger than {MAX_BUNDLE_BYTES // 2**20} MiB in all")
            member.name = str(Path(*parts[1:]))
            members.append(member)
        tar.extractall(dest, members=members, filter="data")
