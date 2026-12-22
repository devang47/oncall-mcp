"""Thin async clients for the Prometheus and Loki HTTP APIs."""

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastmcp.exceptions import ToolError

PROM_URL = os.environ.get("PROM_URL", "http://localhost:9090")
LOKI_URL = os.environ.get("LOKI_URL", "http://localhost:3100")
# "user:token" for hosted backends such as Grafana Cloud; leave unset for the local stack
PROM_AUTH = os.environ.get("PROM_AUTH")
LOKI_AUTH = os.environ.get("LOKI_AUTH")
MAX_SERIES = 20  # most series a range query hands to the model
MAX_BYTES = 5_000_000  # parsed JSON takes ~7x this in memory, and one huge response must not kill a small machine
TIMEOUT = 10.0  # seconds, for the whole request; httpx alone would only limit the wait for each chunk
PROM_TIMEOUT = "8s"  # Prometheus stops work itself, early enough for its own error to reach us
KEEPALIVE = 60  # seconds; httpx's default of 5 drops connections while the model thinks between calls


@asynccontextmanager
async def lifespan(_server):
    """Share one HTTP client while the server runs. Opened per run because a client is tied to its event loop."""
    global _client
    async with httpx.AsyncClient(timeout=TIMEOUT, limits=httpx.Limits(keepalive_expiry=KEEPALIVE)) as _client:
        yield


async def _get(name: str, base: str, auth: str | None, path: str, params: dict) -> list[dict]:
    # Errors name the backend but never its URL: remote callers don't need our internal addresses.
    raw = bytearray()
    try:
        async with asyncio.timeout(TIMEOUT), _client.stream(
                "GET", base.rstrip("/") + path, params=params, auth=tuple(auth.split(":", 1)) if auth else None) as r:
            async for chunk in r.aiter_bytes():
                raw += chunk
                if len(raw) > MAX_BYTES:
                    raise ToolError(f"{name} response is too large; aggregate, or use a shorter window or lower limit")
    except (TimeoutError, httpx.TimeoutException) as e:
        raise ToolError(f"{name} timed out after {TIMEOUT:g}s; try a shorter window or a simpler query") from e
    except httpx.HTTPError as e:
        raise ToolError(f"{name} unreachable ({type(e).__name__})") from e
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise ToolError(f"{name} returned HTTP {r.status_code}: {raw[:300].decode(errors='replace')}")
    if r.is_error or body.get("status") != "success":
        raise ToolError(f"{name} query failed (HTTP {r.status_code}): {body.get('error') or body.get('message')}")
    result = (body.get("data") or {}).get("result")
    if not isinstance(result, list):
        raise ToolError(f"{name} returned no result list")
    return result


async def _prom(path: str, params: dict) -> list[dict]:
    return await _get("Prometheus", PROM_URL, PROM_AUTH, path, {**params, "timeout": PROM_TIMEOUT})


async def prom_instant(query: str) -> list[dict]:
    return await _prom("/api/v1/query", {"query": query})


def step(minutes: int) -> int:
    return max(15, minutes * 60 // 120)  # seconds; at most ~120 points per series


async def prom_range(query: str, minutes: int) -> list[dict]:
    end = time.time()
    params = {"query": query, "start": end - minutes * 60, "end": end, "step": step(minutes)}
    params["limit"] = MAX_SERIES + 1  # one extra shows the result was cut; Grafana Mimir ignores this parameter
    return await _prom("/api/v1/query_range", params)


async def loki_range(query: str, minutes: int, limit: int) -> list[dict]:
    end = time.time_ns()
    params = {"query": query, "start": end - minutes * 60 * 10**9, "end": end, "limit": limit, "direction": "backward"}
    return await _get("Loki", LOKI_URL, LOKI_AUTH, "/loki/api/v1/query_range", params)
