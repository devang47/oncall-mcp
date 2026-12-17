"""Thin async clients for the Prometheus and Loki HTTP APIs."""

import os
import time

import httpx
from fastmcp.exceptions import ToolError

PROM_URL = os.environ.get("PROM_URL", "http://localhost:9090")
LOKI_URL = os.environ.get("LOKI_URL", "http://localhost:3100")
TIMEOUT = 10.0  # seconds; also sent to Prometheus so it stops work server-side


async def _get(url: str, params: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.get(url, params=params)
    except httpx.HTTPError as e:
        raise ToolError(f"backend unreachable: {url}: {e}") from e
    try:
        body = r.json()
    except ValueError:
        raise ToolError(f"HTTP {r.status_code} from {url}: {r.text[:300]}")
    if body.get("status") != "success":
        raise ToolError(f"query failed: {body.get('errorType')}: {body.get('error')}")
    return body["data"]


async def prom_instant(query: str) -> list[dict]:
    data = await _get(f"{PROM_URL}/api/v1/query", {"query": query, "timeout": f"{TIMEOUT:.0f}s"})
    return data["result"]


async def prom_range(query: str, minutes: int) -> list[dict]:
    end = time.time()
    step = max(15, minutes * 60 // 120)  # at most ~120 points per series
    params = {"query": query, "start": end - minutes * 60, "end": end, "step": step, "timeout": f"{TIMEOUT:.0f}s"}
    return (await _get(f"{PROM_URL}/api/v1/query_range", params))["result"]


async def loki_range(query: str, minutes: int, limit: int) -> list[dict]:
    end = time.time_ns()
    params = {"query": query, "start": end - minutes * 60 * 10**9, "end": end, "limit": limit, "direction": "backward"}
    return (await _get(f"{LOKI_URL}/loki/api/v1/query_range", params))["result"]
