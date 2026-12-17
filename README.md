# oncall-mcp

An [MCP](https://modelcontextprotocol.io) server that lets AI assistants (Claude, Cursor, …) **investigate production incidents**. It queries Prometheus metrics and Loki logs, correlates them, and returns compact evidence the model can reason over.

> Ask *"what's wrong with demo-app?"* → the assistant calls `explain_incident` → it sees the 5xx rate jumped to 33% at 10:42 UTC, led by `db connection pool exhausted` → it checks the runbook and suggests a fix.

```
Claude Code / Claude Desktop
        │  MCP (stdio today, Streamable HTTP + OAuth next)
        ▼
   oncall-mcp ──PromQL──► Prometheus ◄── scrape ── demo-app ── stdout ──► Alloy ──► Loki
              ──LogQL───► Loki                                                       ▲
                                                           Grafana (dashboards) ─────┘
```

## What it exposes

| Primitive | Name | What it does |
|---|---|---|
| Tool | `list_services` | Services Prometheus scrapes and whether they're up |
| Tool | `query_metrics(promql, minutes)` | PromQL range query, summarized per series (start / now / min / max / trend) |
| Tool | `tail_errors(service, minutes, limit)` | Error logs grouped by message, most frequent first, with secrets redacted |
| Tool | `explain_incident(service, minutes)` | Error rate, p95 latency, when errors first crossed 5%, and top error messages |
| Resource | `runbook://{service}` | Markdown runbook for a service |
| Prompt | `incident_report` | Investigates a service and drafts a postmortem |

**Design choice:** `explain_incident` returns *evidence, not a diagnosis*. The server never calls an LLM itself. That keeps it deterministic, testable and free to run, and the host's model does the reasoning.

## Quick start

Requirements: Docker and [uv](https://docs.astral.sh/uv/).

```bash
# 1. Start the demo stack: demo-app, load generator, Prometheus, Loki, Alloy, Grafana
docker compose up -d --build

# 2. Break something (errors for 5 minutes; also: mode=latency, mode=off)
curl -X POST 'localhost:8000/chaos?mode=errors&seconds=300'

# 3. Connect the server to Claude Code
claude mcp add oncall -- uv run --directory "$PWD" python server.py
```

Then ask Claude: *"Something is wrong in production. Investigate."*

Other places to look:
- **Grafana:** http://localhost:3000 → Explore. Prometheus and Loki are already set up.
- **MCP Inspector:** `npx @modelcontextprotocol/inspector uv run python server.py`

Configuration comes from environment variables: `PROM_URL` (default `http://localhost:9090`) and `LOKI_URL` (default `http://localhost:3100`).

## Security

- **Read-only.** Every tool is annotated `readOnlyHint`, and none of them write.
- **Query budgets:** a window of 6h at most, a 10s timeout (also enforced inside Prometheus), at most 20 series, and at most 1000 log lines.
- **Injection-safe service names:** they are validated against `^[A-Za-z0-9_.-]{1,64}$` before being put into PromQL or LogQL.
- **Logs are untrusted input.** Log text can carry prompt injection, so every log-bearing response is labelled as untrusted data, and the server instructions tell the model not to follow it.
- **Secret redaction:** bearer tokens, `password=`/`token=`/`api_key=` values, AWS keys and emails are masked before anything reaches the model.

## Tests

```bash
uv run pytest
```

The tests run every tool through an in-memory MCP client, with Prometheus and Loki faked. They cover grouping, redaction, incident evidence, rejection of injected service names, and the query-window cap.

## Roadmap

- [x] **Phase 0:** demo stack with chaos injection
- [x] **Phase 1:** local MCP server (tools, resource, prompt) and tests
- [ ] **Phase 2:** Streamable HTTP transport, deployed on Fly.io with a Grafana Cloud backend
- [ ] **Phase 3:** OAuth 2.1 (GitHub) with a username allowlist
- [ ] **Phase 4:** CI/CD, demo GIF, write-up

## Troubleshooting

**macOS: containers hang with no logs.** If the repo lives under `~/Documents`, `~/Desktop` or `~/Downloads`, macOS may block Docker or OrbStack from reading the bind-mounted configs. Grant access in *System Settings → Privacy & Security → Files and Folders*, or clone the repo somewhere else, such as `~/code`.

## License

MIT
