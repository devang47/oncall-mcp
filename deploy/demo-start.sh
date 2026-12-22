#!/bin/bash
# If any process dies, exit so the platform restarts the machine.
: "${PROM_PUSH_URL:?}" "${PROM_PUSH_USER:?}" "${LOKI_PUSH_URL:?}" "${LOKI_PUSH_USER:?}" "${GRAFANA_PUSH_TOKEN:?}"
touch /tmp/demo-app.log
uvicorn main:app --host 127.0.0.1 --port 8000 --no-access-log >>/tmp/demo-app.log &
python - <<'PY' &
import time, urllib.error, urllib.request
while True:
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/orders", timeout=5).read()
    except (urllib.error.URLError, OSError):
        pass
    time.sleep(0.2)
PY
alloy run --storage.path=/tmp/alloy cloud.alloy &
wait -n
exit 1
