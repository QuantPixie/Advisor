FROM node:24-bookworm-slim AS tools
WORKDIR /opt/tools
COPY desktop/ocx/package*.json ./
RUN npm ci --ignore-scripts \
    && case "$(uname -m)" in x86_64) arch=x64 ;; aarch64) arch=aarch64 ;; *) exit 1 ;; esac \
    && install -D "node_modules/@oven/bun-linux-$arch/bin/bun" bin/bun \
    && printf '%s\n' '#!/bin/sh' 'exec /opt/tools/bin/bun /opt/tools/node_modules/@bitkyc08/opencodex/src/cli/index.ts "$@"' > bin/ocx \
    && chmod 755 bin/ocx

FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.7.14 /uv /usr/local/bin/
WORKDIR /opt/app
COPY pyproject.toml uv.lock README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY LICENSES/ LICENSES/
COPY advisor/ advisor/
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=tools /usr/local/bin/node /usr/local/bin/node
RUN useradd --create-home --uid 10001 advisor && install -d -m 700 -o advisor -g advisor /var/lib/advisor
COPY --from=tools /opt/tools /opt/tools
COPY --from=build /opt/app/.venv /opt/app/.venv
ENV PATH="/opt/app/.venv/bin:/opt/tools/bin:$PATH" \
    ADVISOR_DATA_DIR=/var/lib/advisor ADVISOR_HOST=0.0.0.0 ADVISOR_PORT=8600 \
    ADVISOR_PUBLIC_URL=http://127.0.0.1:8600 PYTHON_DOTENV_DISABLED=1
WORKDIR /home/advisor
USER 10001
VOLUME /var/lib/advisor
EXPOSE 8600
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python", "-m", "advisor.health", "/var/lib/advisor"]
ENTRYPOINT ["python", "-m", "advisor.container"]
