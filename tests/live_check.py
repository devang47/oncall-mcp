"""End-to-end check against the running compose stack: inject errors, then expect explain_incident to find them."""

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
from fastmcp import Client

sys.path.insert(0, str(Path(__file__).parents[1]))
import server  # noqa: E402

DEADLINE = time.time() + 240


async def main():
    while True:
        try:
            httpx.post("http://localhost:8000/chaos", params={"mode": "errors", "seconds": 300}).raise_for_status()
            break
        except httpx.HTTPError:
            assert time.time() < DEADLINE, "demo-app never came up"
            await asyncio.sleep(2)

    async with Client(server.mcp) as client:
        while True:
            result = await client.call_tool("explain_incident", {"service": "demo-app", "minutes": 5}, raise_on_error=False)
            out = result.structured_content or {}
            if (out.get("error_rate") or {}).get("now", 0) > 0.05 and out.get("top_errors") and out.get("p95_latency_seconds"):
                break
            assert time.time() < DEADLINE, f"incident never detected: {result}"
            await asyncio.sleep(5)
        services = (await client.call_tool("list_services", {})).structured_content["result"]
        assert {"service": "demo-app", "instances_up": 1, "instances_down": 0} in services, services
    print(json.dumps(out, indent=2))


asyncio.run(main())
