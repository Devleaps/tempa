# syntax=docker/dockerfile:1
# tempa-web, the Next.js admin UI. Build from the repo root:
#   docker build -f web/Dockerfile -t tempa-web .
FROM node:22-bookworm-slim AS base
ENV PNPM_HOME=/pnpm
ENV PATH=$PNPM_HOME:$PATH
RUN corepack enable
WORKDIR /app

# --- Install the workspace deps and build the standalone Next server ---
FROM base AS build
ENV NEXT_TELEMETRY_DISABLED=1
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json eslint.config.mjs ./
COPY client/package.json client/
COPY web/package.json web/
RUN --mount=type=cache,id=pnpm,target=/pnpm/store \
    pnpm install --frozen-lockfile
COPY web/ web/
# modules/<id>/web/app (and web/public-app, the public pages) holds the console pages of the modules this image is
# built with (TEMPA-319, TEMPA-324, TEMPA-325): the build (scripts/modules.mjs) lays them over the console.
# TEMPA_MODULES names them as in api/Dockerfile; `all`, the
# default, takes every module in the checkout, and the public core (no modules/ folder: the pattern matches
# nothing, only the marker file is copied) builds the Community console.
ARG TEMPA_MODULES=all
COPY web/package.json module[s] modules/
# Only the public docs (the .dockerignore exceptions, TEMPA-104); the build traces them into the bundle.
COPY docs/ docs/
# The security policy, rendered on /security (TEMPA-107).
COPY SECURITY.md ./
RUN pnpm --filter @tempa/web build

# --- Runtime image: only the standalone server and static assets ---
FROM node:22-bookworm-slim AS runner
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
# Next's standalone server reads HOSTNAME and PORT.
ENV HOSTNAME=0.0.0.0
ENV PORT=3100
RUN groupadd --gid 10001 tempa && useradd --uid 10001 --gid 10001 --create-home tempa
WORKDIR /app
# The bundle is rooted at the repo root (outputFileTracingRoot), so the server is /app/web/server.js. Owned by
# root (TEMPA-174): the server reads its code but cannot rewrite it.
COPY --from=build /app/web/.next/standalone ./
COPY --from=build /app/web/.next/static ./web/.next/static
# Favicons, manifest and social image; standalone output leaves public/ out.
COPY --from=build /app/web/public ./web/public
# The only path the server writes to; mount an emptyDir here with a read-only root filesystem. Then the last
# RUN of the image (TEMPA-174, docs/operations/deploy-hardening.md): no package managers and no shell at run
# time. Only exec-form instructions follow, and the server never spawns a shell.
RUN mkdir -p /app/web/.next/cache && chown 10001:10001 /app/web/.next/cache \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack /opt/yarn-* \
        /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /usr/local/bin/yarn /usr/local/bin/yarnpkg \
    && rm -f /bin/sh /bin/bash /bin/dash /bin/rbash /usr/bin/sh /usr/bin/bash /usr/bin/dash /usr/bin/rbash
USER 10001:10001
EXPOSE 3100
# Exec form: there is no shell to run a shell-form command.
HEALTHCHECK --interval=30s --timeout=3s CMD ["node", "-e", "fetch('http://127.0.0.1:3100/api/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
# The node image's ENTRYPOINT is docker-entrypoint.sh, a shell script, which cannot run without a shell.
ENTRYPOINT ["node"]
CMD ["web/server.js"]
