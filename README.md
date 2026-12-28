# oncall-mcp

[![CI](https://github.com/devang47/oncall-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/devang47/oncall-mcp/actions/workflows/ci.yml)
[![M8ven Score](https://m8ven.ai/badge/mcp/devang47-oncall-mcp-uwpafn?v=b4e904d441ee2a3b90be5275a211496a)](https://m8ven.ai/mcp/devang47-oncall-mcp-uwpafn?s=readme)

An [MCP](https://modelcontextprotocol.io) server that lets AI assistants **investigate production incidents**. It queries Prometheus metrics and Loki logs, correlates them, and returns compact evidence the model can reason over. Run it locally over stdio, or host it behind GitHub sign-in.

![Claude investigating an injected incident](docs/demo.gif)

*A real Claude Code session, with the waits sped up. The incident is injected into the demo app; Claude isn't told that.*

```
 Claude, Cursor, …
      │  stdio, or Streamable HTTP + OAuth
      ▼
  oncall-mcp ──PromQL──► Prometheus ◄── metrics ── demo-app
             ──LogQL───► Loki ◄── Alloy ◄── logs ─────┘
```

## What it exposes

| Primitive | Name | What it does |
|---|---|---|
| Tool | `list_services` | Services Prometheus scrapes, with instances up and down |
| Tool | `explain_incident(service, minutes)` | Error rate, p95 latency, each period above 5% errors, and the top error messages |
| Tool | `tail_errors(service, minutes, limit)` | Error logs grouped by message, most frequent first |
| Tool | `query_metrics(promql, minutes)` | Any PromQL range query, summarized per series |
| Tool | `get_runbook(service)` | The team's runbook: known failures and their fixes |
| Resource | `runbook://{service}` | The same runbook, for clients that attach resources |
| Prompt | `incident_report` | Investigates a service and drafts a postmortem |

`explain_incident` returns *evidence, not a diagnosis*. The server never calls an LLM, which keeps it deterministic, testable and free to run. The [design notes](docs/design.md) explain this and the other decisions.

## Quick start

You need Docker and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/devang47/oncall-mcp && cd oncall-mcp

# 1. Start the demo stack: demo-app, load generator, Prometheus, Loki, Alloy, Grafana
docker compose up -d --build

# 2. Connect the server to Claude Code
claude mcp add oncall -- uv run --directory "$PWD" python server.py

# 3. After a few minutes of healthy traffic, break something (also: mode=latency, mode=off)
curl -X POST 'localhost:8000/chaos?mode=errors&seconds=300'
```

Then ask: *"Something is wrong in production. Investigate."*

The same incident in Grafana, at http://localhost:3000/d/demo-app:

![Grafana dashboard showing the error spike](docs/dashboard.png)

To use your own Prometheus and Loki, set `PROM_URL` and `LOKI_URL`, plus `PROM_AUTH` and `LOKI_AUTH` as `user:token` if they need a login. `explain_incident` expects the metric names listed at the top of [server.py](server.py), scraped every 30 seconds or faster, and logs as JSON with `level` and `msg` fields and a `service` label.

## Host it

[remote.py](remote.py) serves the same tools at `/mcp` over Streamable HTTP. [deploy/README.md](deploy/README.md) covers Fly.io and Grafana Cloud step by step.

| Variable | Value |
|---|---|
| `BASE_URL` | Public URL of the server, for example `https://oncall-mcp.fly.dev` |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | From a GitHub OAuth app whose callback is `<BASE_URL>/auth/callback` |
| `ALLOWED_GITHUB_USERS` | Comma-separated GitHub logins that may use the server |

It refuses to start if any of these is missing.

## Security

- **Read-only.** No tool can change anything.
- **Signing in isn't enough.** GitHub proves who you are, and an allowlist decides whether you get in. It is checked on every request, so a removed user's existing token stops working once the server restarts with the new list.
- **Sign-in codes only go to known clients.** Callbacks are limited to localhost, Claude and Cursor.
- **Bounded queries.** Windows of up to 6 hours, a 10-second timeout, and at most 20 series, 1,000 log lines and 5 MB per response, plus a rate limit per user.
- **Logs are untrusted input.** Log text can carry prompt injection, so it is labelled as data, and the server's instructions tell the model not to follow it. That lowers the risk but can't remove it, which is one more reason the tools are read-only.
- **Secrets are masked** in log messages and in the audit log: tokens, passwords, credentials in URLs, AWS keys and emails. This is pattern matching, so treat it as a safety net.
- **Audit log.** One JSON line per tool call: who, what, how long, and whether it worked.

## Tests

```bash
uv run pytest                      # tools, plus the full OAuth flow with GitHub faked
uv run python tests/live_check.py  # against the running stack: inject errors, expect them to be found
```

CI runs both, and builds the images.

## Limits

- `explain_incident` assumes one naming convention for metrics, not one per service.
- The rate limit is kept in memory, so it applies per machine.
- The allowlist matches GitHub logins, which GitHub can reassign after a rename.

## Troubleshooting

- **macOS: containers hang with no logs.** If the repo is under `~/Documents`, `~/Desktop` or `~/Downloads`, macOS may block Docker or OrbStack from reading the config files. Allow it in *System Settings → Privacy & Security → Files and Folders*.
- **Port 3000 is taken.** Use `GRAFANA_PORT=3001 docker compose up -d`.

## License

MIT
