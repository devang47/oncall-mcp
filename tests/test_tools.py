"""Tool tests over an in-memory MCP client, with Prometheus/Loki faked."""

import asyncio
import json
import time

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import backends
import server


def call(tool: str, **args):
    async def go():
        async with Client(server.mcp) as client:
            return (await client.call_tool(tool, args)).data
    return asyncio.run(go())


def log_stream(*msgs):
    now = time.time_ns()
    return [{"stream": {}, "values": [[str(now - i), json.dumps({"level": "error", "msg": m})] for i, m in enumerate(msgs)]}]


def test_redact():
    out = server.redact('auth Bearer abc.def token="s3cr3t" from bob@example.com key AKIAABCDEFGHIJKLMNOP')
    assert "abc.def" not in out and "s3cr3t" not in out and "bob@" not in out and "AKIA" not in out


def test_summarize_trend_and_nan():
    s = server.summarize({"metric": {}, "values": [[1, "1"], [2, "NaN"], [3, "5"]]})
    assert (s["start"], s["now"], s["max"], s["trend"]) == (1, 5, 5, "up")
    assert server.summarize({"metric": {}, "values": [[1, "NaN"]]}) is None


def test_tail_errors_groups_and_redacts(monkeypatch):
    async def fake_loki(query, minutes, limit):
        assert 'service="demo-app"' in query
        return log_stream("db pool exhausted", "db pool exhausted", "login failed password=hunter2")
    monkeypatch.setattr(backends, "loki_range", fake_loki)

    out = call("tail_errors", service="demo-app")
    assert out["lines_scanned"] == 3
    assert out["groups"][0] == {**out["groups"][0], "message": "db pool exhausted", "count": 2}
    assert "hunter2" not in json.dumps(out)


def test_explain_incident(monkeypatch):
    now = time.time()
    async def fake_prom(query, minutes):
        values = [[now - 60, "0"], [now, "0.3"]] if "status" in query else [[now - 60, "0.04"], [now, "0.04"]]
        return [{"metric": {}, "values": values}]
    async def fake_loki(query, minutes, limit):
        return log_stream("db pool exhausted")
    monkeypatch.setattr(backends, "prom_range", fake_prom)
    monkeypatch.setattr(backends, "loki_range", fake_loki)

    out = call("explain_incident", service="demo-app", minutes=10)
    assert out["error_rate"]["trend"] == "up" and out["error_rate"]["now"] == 0.3
    assert out["error_rate_first_above_5pct"] is not None
    assert out["p95_latency_seconds"]["trend"] == "flat"
    assert out["top_errors"][0]["message"] == "db pool exhausted"


@pytest.mark.parametrize("bad", ['x"} or {job=~".+', "a b", ""])
def test_rejects_injection_in_service_name(bad):
    with pytest.raises(ToolError):
        call("tail_errors", service=bad)


def test_window_is_capped():
    with pytest.raises(ToolError):
        call("query_metrics", promql="up", minutes=10_000)
