# demo-app runbook

**What it does:** serves `GET /api/orders`. Dependencies (simulated): a Postgres pool (max 20 connections) and `payments-api`.

**SLO:** error rate < 1%, p95 latency < 300 ms.

## Known failures

| Symptom | Likely cause | Fix |
|---|---|---|
| `db connection pool exhausted` | Traffic spike or slow queries holding connections | Scale replicas; check slow queries; raise pool size only as a last resort |
| `upstream payments-api timed out` | payments-api degraded | Check payments-api status; enable the cached-price fallback |
| `KeyError: 'customer_id'` | Bad deploy changed the order payload | Roll back the last deploy |
| p95 latency > 1s, no errors | Downstream slowness | Check the dependencies above in order |

## Escalation
Page the owning team if the error rate stays above 5% for 10 minutes.

## Demo note
Incidents here are injected with `POST /chaos?mode=errors|latency|off&seconds=N`.
