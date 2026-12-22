# Deploy

Two Fly.io apps and one Grafana Cloud stack:

- `oncall-mcp` (`fly.toml`): the public MCP server, behind GitHub sign-in. It stops when idle.
- `oncall-demo` (`deploy/demo.fly.toml`): demo-app, load generator and Alloy. It has no public address and runs all the time.
- Grafana Cloud stores the metrics and logs. The demo pushes with a write-only token; the server queries with a read-only one.

**Cost** (checked December 2026, `iad`): Grafana Cloud's free tier is enough and needs no card.
On Fly the demo is about $3.69/month, the server's volume $0.15, plus the server's running time (another $3.69 if it never idles).
Fly's free plan includes $5 of usage a month once you add a card. Add one: without it, Fly stops every machine after 5 minutes.
Going over $5 moves you to a paid plan and bills the whole month.

GitHub Actions deploys the server. The demo rarely changes, so it is deployed by hand.

Run everything from the repo root. You also need the [GitHub CLI](https://cli.github.com), signed in.

## 1. Pick names

Fly app names are global. Below, `MCP_APP` and `DEMO_APP` stand for yours.

- `fly.toml`: set `app` to `MCP_APP` and `BASE_URL` to `https://MCP_APP.fly.dev`.
- `deploy/demo.fly.toml`: set `app` to `DEMO_APP`.

Commit both changes to `main`, because GitHub deploys what is there.

## 2. Grafana Cloud

1. Sign up at [grafana.com](https://grafana.com) and create a stack in a US East region, close to `iad`.
2. In the Cloud Portal, open the stack and note these from the **Details** page of each card:

   | Card | Note | Looks like |
   |---|---|---|
   | Prometheus | query endpoint | `https://prometheus-prod-NN-….grafana.net/api/prom` |
   | Prometheus | remote write endpoint | the same, ending in `/api/prom/push` |
   | Prometheus | username | a number |
   | Loki | URL | `https://logs-prod-NNN.grafana.net` |
   | Loki | user | a different number |

3. In the stack, go to **Administration > Cloud access policies** and create two policies, each with one token. A token is shown only once.

   | Policy | Scopes | Used by |
   |---|---|---|
   | `oncall-read` | `metrics:read`, `logs:read` | the MCP server |
   | `oncall-write` | `metrics:write`, `logs:write` | the demo |

## 3. Fly

[Install flyctl](https://fly.io/docs/flyctl/install/), then:

```bash
fly auth signup      # or: fly auth login
fly apps create MCP_APP
fly apps create DEMO_APP
```

## 4. Deploy the demo

`fly secrets import` reads from the terminal, which keeps tokens out of your shell history. Paste the lines, press Enter, then Ctrl-D.

```bash
fly secrets import -a DEMO_APP
```
```
PROM_PUSH_URL=https://prometheus-prod-NN-….grafana.net/api/prom/push
PROM_PUSH_USER=<Prometheus username>
LOKI_PUSH_URL=https://logs-prod-NNN.grafana.net/loki/api/v1/push
LOKI_PUSH_USER=<Loki user>
GRAFANA_PUSH_TOKEN=<oncall-write token>
```
```bash
fly deploy . --config deploy/demo.fly.toml --ha=false
```

Keep the `.`: it makes the repo root the build context.
After a minute, check that data arrives. Paste the `oncall-read` token when curl asks for a password:

```bash
curl -u '<Prometheus username>' 'https://prometheus-prod-NN-….grafana.net/api/prom/api/v1/query?query=up'
```

If the result is empty, run `fly logs -a DEMO_APP`. A `401` there means a wrong username or token.

## 5. GitHub OAuth app

GitHub **Settings > Developer settings > OAuth apps > New OAuth app**:

- Homepage URL: `https://MCP_APP.fly.dev`
- Authorization callback URL: `https://MCP_APP.fly.dev/auth/callback`

Register it, then generate a client secret.

## 6. Deploy the server from GitHub

Store the server's secrets in Fly. They never go in GitHub or the repo:

```bash
fly secrets import -a MCP_APP
```
```
GITHUB_CLIENT_ID=<client ID>
GITHUB_CLIENT_SECRET=<client secret>
ALLOWED_GITHUB_USERS=<your GitHub login, comma-separated for more>
PROM_URL=https://prometheus-prod-NN-….grafana.net/api/prom
PROM_AUTH=<Prometheus username>:<oncall-read token>
LOKI_URL=https://logs-prod-NNN.grafana.net
LOKI_AUTH=<Loki user>:<oncall-read token>
```

`PROM_URL` and `LOKI_URL` are base URLs: no `/push`, and no `/loki/api/v1` on the Loki one.

Your names from step 1 must be on `main` by now. Then give GitHub a token for this one app, turn deploys on, and start the first one:

```bash
fly tokens create deploy -a MCP_APP -x 8760h | gh secret set FLY_API_TOKEN   # lasts a year
gh variable set FLY_DEPLOY --body true
gh workflow run CI --ref main        # or on GitHub: Actions > CI > Run workflow
gh run watch
```

From now on, every push to `main` that passes CI deploys the server. The first deploy also creates the 1 GB volume for sign-ins.
To pause deploys, run `gh variable set FLY_DEPLOY --body false`. To deploy by hand instead, run `fly deploy --ha=false`.

Check it:

```bash
curl https://MCP_APP.fly.dev/health           # ok
curl -i -X POST https://MCP_APP.fly.dev/mcp   # 401: sign-in is enforced
fly scale show -a MCP_APP                     # COUNT 1; check DEMO_APP too
```

## 7. Try it

Connect an MCP client to `https://MCP_APP.fly.dev/mcp`, then inject five minutes of errors and ask it what is wrong with `demo-app`:

```bash
fly ssh console -a DEMO_APP -C "python -c 'import urllib.request as u; print(u.urlopen(\"http://127.0.0.1:8000/chaos?mode=errors&seconds=300\", b\"\").read())'"
```

## Remove it

```bash
fly apps destroy MCP_APP
fly apps destroy DEMO_APP
```

Then delete the two access policies and the OAuth app.
