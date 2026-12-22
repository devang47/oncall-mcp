"""Demo service: Prometheus metrics + JSON logs, with POST /chaos to inject incidents."""

import asyncio
import json
import logging
import random
import sys
import time
from typing import Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"ts": self.formatTime(record), "level": record.levelname.lower(), "msg": record.getMessage()})


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("demo-app")
log.addHandler(handler)
log.setLevel(logging.INFO)
log.propagate = False

REQS = Counter("http_requests_total", "HTTP requests", ["route", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["route"])

ERRORS = ["db connection pool exhausted (max=20)", "upstream payments-api timed out after 2s",
          "KeyError: 'customer_id' in order serializer"]
chaos = {"mode": "off", "until": 0.0}
app = FastAPI()


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    if request.url.path in ("/metrics", "/chaos"):  # an investigator shouldn't see the fault injector in the metrics
        return await call_next(request)
    start = time.perf_counter()
    response = await call_next(request)
    LATENCY.labels(request.url.path).observe(time.perf_counter() - start)
    REQS.labels(request.url.path, str(response.status_code)).inc()
    return response


def current_mode() -> str:
    if time.time() > chaos["until"]:
        chaos["mode"] = "off"
    return chaos["mode"]


@app.get("/api/orders")
async def orders():
    mode = current_mode()
    await asyncio.sleep(random.uniform(0.5, 1.5) if mode == "latency" else random.uniform(0.01, 0.05))
    if mode == "errors" and random.random() < 0.3:
        log.error(random.choices(ERRORS, weights=[6, 3, 1])[0])
        return JSONResponse({"error": "internal"}, status_code=500)
    return {"orders": [{"id": random.randint(1000, 9999), "total": round(random.uniform(5, 200), 2)}]}


@app.post("/chaos")
def set_chaos(mode: Literal["errors", "latency", "off"] = "errors", seconds: int = 300):
    chaos.update(mode=mode, until=time.time() + seconds)
    log.warning("chaos mode=%s for %ss", mode, seconds)
    return chaos


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
