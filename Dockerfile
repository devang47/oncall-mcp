FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM python:3.12-slim-bookworm
WORKDIR /app
# OAuth sign-ins are stored (encrypted) here; mount a volume so they survive restarts.
ENV FASTMCP_HOME=/data PATH=/app/.venv/bin:$PATH
COPY --from=build /app/.venv .venv
COPY server.py backends.py remote.py ./
COPY runbooks ./runbooks
# Caches bytecode for every module we load, including the stdlib (the base image ships none). Halves cold start.
RUN python -c "import remote"
EXPOSE 8080
# Starts as root only to take ownership of /data, since volumes are mounted root-owned, then drops to an ordinary user.
CMD ["sh", "-c", "mkdir -p /data && chown -R 1000:1000 /data && exec setpriv --no-new-privs --reuid=1000 --regid=1000 --clear-groups python remote.py"]
