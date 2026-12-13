"""Repo names beyond host/org/name: GitLab subgroups and Azure DevOps (`tempa_config.repos`)."""

import re

import pytest

from tempa_api.profile import normalize_remote
from tempa_config.repos import REPO, repo_key
from tempa_config.tree_edit import EditError, normalise_repo

AZURE = "dev.azure.com/tokresearch/tok-poc-applications/_git/reder"


@pytest.mark.parametrize(
    "remote",
    [
        AZURE,
        f"https://{AZURE}",
        f"https://tokresearch@{AZURE}",
        f"https://{AZURE}.git",
        "git@ssh.dev.azure.com:v3/tokresearch/tok-poc-applications/reder",
        "ssh://git@ssh.dev.azure.com/v3/tokresearch/tok-poc-applications/reder",
        "tokresearch@vs-ssh.visualstudio.com:v3/tokresearch/tok-poc-applications/reder",
        "https://tokresearch.visualstudio.com/tok-poc-applications/_git/reder",
        "https://tokresearch.visualstudio.com/DefaultCollection/tok-poc-applications/_git/reder",
        "https://dev.azure.com/TokResearch/Tok-Poc-Applications/_git/Reder",
    ],
)
def test_azure_devops_remotes_are_one_repo(remote: str) -> None:
    assert normalize_remote(remote) == AZURE


def test_azure_repo_named_like_its_project() -> None:
    assert normalize_remote("https://dev.azure.com/acme/web/_git/web") == "dev.azure.com/acme/web/_git/web"
    assert normalize_remote("https://dev.azure.com/acme/_git/web") == "dev.azure.com/acme/web/_git/web"


def test_azure_project_with_a_space() -> None:
    remote = "https://dev.azure.com/acme/My%20Project/_git/web"
    assert normalize_remote(remote) == "dev.azure.com/acme/my%20project/_git/web"
    assert normalise_repo(remote) == "dev.azure.com/acme/My%20Project/_git/web"


def test_nested_paths_in_bare_form() -> None:
    assert normalize_remote("gitlab.com/Group/Sub/Repo") == "gitlab.com/group/sub/repo"
    assert normalize_remote("github.com/Devleaps/shop") == "github.com/devleaps/shop"


@pytest.mark.parametrize(
    "repo",
    [AZURE, "github.com/Devleaps/shop", "gitlab.com/group/sub/repo", "git.example.com/a/b/c/d"],
)
def test_config_pattern_accepts(repo: str) -> None:
    assert re.fullmatch(REPO, repo)


@pytest.mark.parametrize(
    "repo",
    ["github.com/devleaps", "localhost/a/b", "github.com/a b/c", "github.com//b", "github.com/a/b/../c?x"],
)
def test_config_pattern_refuses(repo: str) -> None:
    assert not re.fullmatch(REPO, repo)


@pytest.mark.parametrize(
    "value",
    [
        AZURE,
        f"https://tokresearch@{AZURE}",
        "git@ssh.dev.azure.com:v3/tokresearch/tok-poc-applications/reder",
    ],
)
def test_tree_editor_takes_azure_repos(value: str) -> None:
    assert normalise_repo(value) == AZURE


def test_tree_editor_still_refuses_a_bare_org() -> None:
    with pytest.raises(EditError):
        normalise_repo("github.com/devleaps")


def test_one_key_for_the_ssh_and_https_spelling() -> None:
    assert repo_key("ssh.dev.azure.com/v3/tokresearch/tok-poc-applications/reder") == repo_key(AZURE)
    assert repo_key("GitHub.com/Devleaps/Shop.git") == "github.com/devleaps/shop"
