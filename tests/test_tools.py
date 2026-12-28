"""Tool tests over an in-memory MCP client, with Prometheus/Loki faked."""

import asyncio
import json
import time

import httpx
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


@pytest.mark.parametrize("text", [
    "auth Bearer HIDE.me", 'token="HIDE"', "access_token=HIDE&x=1", "client_secret: HIDE", "DB_PASSWORD=HIDE",
    'up{token=~"HIDE"}', 'password="two HIDE words"', r'{\"api_key\": \"HIDE\"}', "Authorization: Basic HIDE",
    "postgres://app:HIDE@db/x", "HIDE@example.com", "ghp_HIDE0123456789abcdef", "eyJHIDE.eyJhIjoxfQ.sig",
    "AKIAHIDE567890123456", "pwd=HIDE", r'"password":"ab\"HIDE"', "glc_HIDE0123456789abcdef", "sk_live_HIDE0123456789abcdef",
    '{"Authorization":["Basic HIDE"]}', "map[Authorization:[Basic HIDE]]", '{"X-Api-Key":["HIDE"]}', "postgres://app:p@HIDE@db/x",
])
def test_redact(text):
    out = server.redact(f"before {text} after")
    assert "HIDE" not in out and out.startswith("before ") and out.endswith("after"), out


def test_redact_cookies_to_the_end_of_the_line():
    assert server.redact("Cookie: a=HIDE; b=HIDE") == "Cookie: [REDACTED]"


def test_redact_leaves_ordinary_errors_alone():
    text = "lodash@4.17.21 KeyError: 'customer_id' at http://db:5432/x, token expired, 20% of basic checks failed"
    assert server.redact(text) == text


def test_redact_is_fast_on_a_long_unbroken_line():
    start = time.perf_counter()
    for unit in ("a", "token", "://a:", "eyJa.", "eyJ-", "a@a.", "cookie=", "authorization", "password= "):
        server.redact(unit * (64_000 // len(unit)))
    assert time.perf_counter() - start < 2


def test_hostile_log_lines_do_not_break_the_tool(monkeypatch):
    lines = [r'{"level":"error","msg":"bad \ud800 input"}', '{"level":"error","x":' + "[" * 100_000, "[1]", "eyJ-" * 60_000]

    async def fake_loki(query, minutes, limit):
        return [{"stream": {}, "values": [["1", line] for line in lines]}]
    monkeypatch.setattr(backends, "loki_range", fake_loki)
    start = time.perf_counter()
    out = call("tail_errors", service="demo-app")
    assert out["distinct_messages"] == 4 and out["groups"][0]["message"] == "bad ? input"
    assert time.perf_counter() - start < 2


def test_summarize_trend_and_nan():
    s = server.summarize({"metric": {}, "values": [[1, "1"], [2, "NaN"], [3, "5"]]})
    assert (s["start"], s["now"], s["max"], s["trend"]) == (1, 5, 5, "up")
    assert server.summarize({"metric": {}, "values": [[1, "NaN"]]}) is None


def test_every_tool_declares_all_four_hints():
    async def go():
        async with Client(server.mcp) as client:
            return await client.list_tools()
    hints = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
    for tool in asyncio.run(go()):
        sent = tool.model_dump(by_alias=True)["annotations"] or {}
        assert {k: sent.get(k) for k in hints} == hints, tool.name


def test_query_metrics_summarizes_each_series(monkeypatch):
    async def fake_prom(query, minutes):
        assert (query, minutes) == ("up", 5)
        return [{"metric": {"job": "a"}, "values": [[1, "1"], [2, "4"], [3, "2"]]},
                {"metric": {"job": "b"}, "values": [[1, "NaN"]]}]
    monkeypatch.setattr(backends, "prom_range", fake_prom)
    out = call("query_metrics", promql="up", minutes=5)
    assert out["window_minutes"] == 5 and out["truncated"] is False
    [series] = out["series"]  # a series with no usable points is dropped
    assert series["labels"] == {"job": "a"}
    assert (series["start"], series["now"], series["min"], series["max"]) == (1, 2, 1, 4)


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
        values = [[now - 15, "0"], [now, "0.3"]] if "status" in query else [[now - 15, "0.04"], [now, "0.04"]]
        return [{"metric": {}, "values": values}]
    async def fake_loki(query, minutes, limit):
        return log_stream("db pool exhausted")
    monkeypatch.setattr(backends, "prom_range", fake_prom)
    monkeypatch.setattr(backends, "loki_range", fake_loki)

    out = call("explain_incident", service="demo-app", minutes=10)
    assert out["error_rate"]["trend"] == "up" and out["error_rate"]["now"] == 0.3
    assert out["error_rate_above_5pct"] == [{"from": server._iso(now), "to": None}]
    assert out["p95_latency_seconds"]["trend"] == "flat"
    assert out["top_errors"][0]["message"] == "db pool exhausted"


def test_explain_incident_survives_one_backend_failing(monkeypatch):
    async def down(*args):
        raise ToolError("Loki unreachable")

    async def fake_prom(query, minutes):
        return [{"metric": {}, "values": [[time.time(), "0.3"]]}]
    monkeypatch.setattr(backends, "prom_range", fake_prom)
    monkeypatch.setattr(backends, "loki_range", down)
    out = call("explain_incident", service="demo-app")
    assert out["error_rate"]["now"] == 0.3 and out["top_errors"] is None and out["unavailable"] == ["Loki unreachable"]
    monkeypatch.setattr(backends, "prom_range", down)
    with pytest.raises(ToolError, match="Loki unreachable"):
        call("explain_incident", service="demo-app")


def breaches(*points, end):
    periods = server._breaches([{"values": [[t, str(v)] for t, v in points]}], 0.05, max_gap=2, end=end)
    return [(p["from"], p["to"]) for p in periods]


def test_breaches():
    iso = server._iso
    # recovery and relapse stay apart
    assert breaches((0, 0), (1, .3), (2, .3), (3, 0), (4, .4), end=4) == [(iso(1), iso(3)), (iso(4), None)]
    # data that stops, or has a hole in it, is not an ongoing incident
    assert breaches((0, .3), (1, .3), end=60) == [(iso(0), iso(1))]
    assert breaches((0, .3), (30, .3), (31, .3), end=31) == [(iso(0), iso(0)), (iso(30), None)]
    assert server._breaches([], 0.05, 2, 0) == []


def test_unknown_error_rate_is_not_reported_as_zero_failures(monkeypatch):
    async def down(*args):
        raise ToolError("Prometheus unreachable")

    async def fake_loki(query, minutes, limit):
        return log_stream("db pool exhausted")
    monkeypatch.setattr(backends, "prom_range", down)
    monkeypatch.setattr(backends, "loki_range", fake_loki)
    out = call("explain_incident", service="demo-app")
    assert out["error_rate_above_5pct"] is None and out["error_rate_above_5pct_count"] is None
    assert out["top_errors"] and out["unavailable"] == ["Prometheus unreachable"]


def test_list_services_shows_partial_outage(monkeypatch):
    async def fake(query):
        return [{"metric": {"job": "a", "up": "1"}, "value": [0, "2"]}, {"metric": {"job": "a", "up": "0"}, "value": [0, "1"]}]
    monkeypatch.setattr(backends, "prom_instant", fake)
    assert call("list_services") == [{"service": "a", "instances_up": 2, "instances_down": 1}]


def test_large_numbers_keep_their_digits():
    assert server._num(1798000123.4) == 1798000123 and server._num(0.123456) == 0.1235


def test_runbook_tool():
    assert "db connection pool exhausted" in call("get_runbook", service="demo-app")
    assert "No runbook" in call("get_runbook", service="../README")


@pytest.mark.parametrize("bad", ['x"} or {job=~".+', "a b", ""])
def test_rejects_injection_in_service_name(bad):
    with pytest.raises(ToolError, match="should match pattern"):
        call("tail_errors", service=bad)


def test_one_http_client_per_server_run(monkeypatch):
    opened = []

    class Upstream(httpx.AsyncClient):
        def __init__(self, **kwargs):
            reply = {"status": "success", "data": {"result": [{"metric": {}, "values": [[1, "1"]]}] * 21}}
            super().__init__(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply)), **kwargs)
            opened.append(self)
    monkeypatch.setattr(httpx, "AsyncClient", Upstream)

    async def go():
        async with Client(server.mcp) as client:
            return [(await client.call_tool("query_metrics", {"promql": "up"})).data for _ in range(3)]
    for run in (1, 2):  # each asyncio.run has its own event loop, so it needs its own client
        out = asyncio.run(go())[-1]
        assert out["truncated"] and len(out["series"]) == 20
        assert len(opened) == run and opened[-1].is_closed


def test_oversized_response_is_refused(monkeypatch):
    monkeypatch.setattr(backends, "MAX_BYTES", 10)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "success"})), **kw))
    with pytest.raises(ToolError, match="too large"):
        call("query_metrics", promql="up")


def reply_with(monkeypatch, stream):
    """Prometheus answers with this body."""
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=stream)), **kw))


def test_timeout_covers_the_whole_response(monkeypatch):
    async def trickle():  # each chunk arrives quickly, so a per-read timeout never fires
        for _ in range(100):
            yield b" "
            await asyncio.sleep(0.05)
    reply_with(monkeypatch, trickle())
    monkeypatch.setattr(backends, "TIMEOUT", 0.2)
    with pytest.raises(ToolError, match="Prometheus timed out"):
        call("list_services")


@pytest.mark.parametrize("body", [[1], {"status": "success"}, {"status": "success", "data": {"result": None}}])
def test_malformed_backend_replies_are_explained(monkeypatch, body):
    reply_with(monkeypatch, json.dumps(body).encode())
    with pytest.raises(ToolError, match="Prometheus returned"):
        call("list_services")


def test_window_is_capped():
    with pytest.raises(ToolError, match="less than or equal"):
        call("query_metrics", promql="up", minutes=10_000)
