# syntax=docker/dockerfile:1
# tempa-api. Build from the repo root:
#   docker build -f api/Dockerfile -t tempa-api .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY api/pyproject.toml api/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY api/ ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
# The modules this image runs (TEMPA-324, docs/modules.md): each modules/<id> with a pyproject.toml is installed
# next to tempa-api, which finds it through its entry point. TEMPA_MODULES names them (ids separated by spaces or
# commas); `all`, the default, takes every module in the checkout, so the release images dev runs have them all and
# the public core (no modules/ folder: the pattern matches nothing) builds as Community. A named module that is not
# there stops the build. Their dependencies are tempa-api's (--no-deps).
ARG TEMPA_MODULES=all
COPY api/pyproject.toml module[s] /modules/
RUN --mount=type=cache,target=/root/.cache/uv set -eu; \
    ids="$TEMPA_MODULES"; \
    if [ "$ids" = all ]; then ids=$(find /modules -mindepth 1 -maxdepth 1 -type d -exec basename {} \; | sort); fi; \
    for id in $(echo "$ids" | tr ',' ' '); do \
        [ -d "/modules/$id" ] || { echo "TEMPA_MODULES names $id, which is not in modules/" >&2; exit 1; }; \
        if [ -f "/modules/$id/pyproject.toml" ]; then \
            uv pip install --python /app/.venv/bin/python --no-deps "/modules/$id"; \
        fi; \
    done; \
    rm -rf /modules

FROM python:3.12-slim AS runner
# regopy's native library needs libatomic. git and openssh-client read config sources from any Git URL
# (TEMPA-079, docs/config.md "Git sources"); ca-certificates for git over HTTPS.
# Hardening (TEMPA-174, docs/operations/deploy-hardening.md): no pip at run time (the app has its own
# virtual environment), a numeric user. The shell stays: git runs GIT_SSH_COMMAND through it.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 git openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3.12/site-packages/pip /usr/local/lib/python3.12/site-packages/pip-* \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
    && groupadd --gid 10001 tempa && useradd --create-home --uid 10001 --gid 10001 tempa
WORKDIR /app
# Owned by root: the app reads its code but cannot rewrite it, even on a writable root filesystem.
COPY --from=build /app /app
# opa builds each config version's policy bundles to WebAssembly for local evaluation in the CLI (TEMPA-123,
# docs/policies.md). Keep the version in step with CI (setup-opa) and the validate-config Action.
COPY --from=openpolicyagent/opa:1.22.0-static@sha256:906bfc9904b2693733e7959d71773dd073e6c135cf06f26d955abe94603e82b3 \
    /opa /usr/local/bin/opa
# The release version (vX.Y.Z), reported as server_version in discovery.
ARG TEMPA_VERSION=dev
# Bytecode is compiled at build time (UV_COMPILE_BYTECODE); the read-only code needs no __pycache__ writes.
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TEMPA_VERSION=$TEMPA_VERSION
USER 10001:10001
EXPOSE 8000
# Migrations run as a separate step (init container or `docker compose run api alembic upgrade head`).
CMD ["uvicorn", "tempa_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
