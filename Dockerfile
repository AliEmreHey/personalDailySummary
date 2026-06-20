# tweetscan container - builds on arm64 (Raspberry Pi 64-bit OS) and amd64.
# Run-to-completion batch image: triggered by cron, not a long-running daemon.
# Secrets (.env) and state (data/) are provided at runtime, never baked in.
FROM python:3.12-slim-bookworm

# tzdata so the digest header timestamp shows local time (set TZ at runtime).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# uv (fast resolver/installer) from the official image.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Install deps first (cached layer), then the package.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev

COPY execute.sh ./
RUN chmod +x execute.sh

# Put the project venv on PATH so `tweetscan` resolves.
ENV PATH="/app/.venv/bin:$PATH"

# Default: full pipeline. Override entrypoint for individual commands, e.g.
#   docker compose run --rm --entrypoint tweetscan pipeline health
ENTRYPOINT ["bash", "/app/execute.sh"]
