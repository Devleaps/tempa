"""The images' hardening (TEMPA-174, docs/operations/deploy-hardening.md "Images").

Both run as uid and gid 10001 by number, so Kubernetes' `runAsNonRoot` can verify it, with their code owned
by root (read-only to the app) and no package manager at run time; tempa-web has no shell either. tempa-api
keeps `sh`: git runs `GIT_SSH_COMMAND` through it.
"""

from pathlib import Path

ROOT = Path(__file__).parents[2]


def runtime_stage(dockerfile: str) -> list[str]:
    """The lines of the last stage, continuation lines joined."""
    text = (ROOT / dockerfile).read_text().replace("\\\n", " ")
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    last = max(i for i, line in enumerate(lines) if line.upper().startswith("FROM "))
    return lines[last:]


def test_both_run_as_a_numeric_non_root_user() -> None:
    for dockerfile in ("api/Dockerfile", "web/Dockerfile"):
        users = [line for line in runtime_stage(dockerfile) if line.startswith("USER ")]
        assert users == ["USER 10001:10001"], dockerfile


def test_the_app_cannot_rewrite_its_own_code() -> None:
    for dockerfile in ("api/Dockerfile", "web/Dockerfile"):
        copies = [line for line in runtime_stage(dockerfile) if line.startswith("COPY --from=build")]
        assert copies, dockerfile
        for copy in copies:
            assert "--chown" not in copy, (dockerfile, copy)


def test_no_package_manager_at_run_time() -> None:
    api = " ".join(runtime_stage("api/Dockerfile"))
    assert "site-packages/pip" in api and "/usr/local/bin/pip" in api
    web = " ".join(runtime_stage("web/Dockerfile"))
    for tool in ("npm", "npx", "corepack", "yarn"):
        assert f"/usr/local/bin/{tool}" in web, tool


def test_tempa_web_has_no_shell_and_tempa_api_keeps_one_for_git() -> None:
    web = runtime_stage("web/Dockerfile")
    last_run = [line for line in web if line.startswith("RUN ")][-1]
    for shell in ("/bin/sh", "/bin/bash", "/bin/dash"):
        assert shell in last_run, shell
    # Nothing after the shell is gone may need one: only exec-form instructions follow.
    after = web[web.index(last_run) + 1 :]
    assert not any(line.startswith("RUN ") for line in after)
    for line in after:
        if line.startswith(("CMD ", "ENTRYPOINT ", "HEALTHCHECK ")):
            assert "[" in line, line
    # The node image's own ENTRYPOINT is docker-entrypoint.sh, a shell script: tempa-web sets its own.
    assert 'ENTRYPOINT ["node"]' in after
    api = " ".join(runtime_stage("api/Dockerfile"))
    assert "/bin/sh" not in api  # tempa-api's shell stays: git runs GIT_SSH_COMMAND through it
