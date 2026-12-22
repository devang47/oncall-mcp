# demo-app, its load generator and Alloy in one private machine that feeds Grafana Cloud.
FROM grafana/alloy:v1.10.0 AS alloy

FROM python:3.12-slim
WORKDIR /app
COPY demo_app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=alloy /bin/alloy /usr/local/bin/alloy
COPY demo_app/main.py deploy/cloud.alloy deploy/demo-start.sh ./
CMD ["bash", "demo-start.sh"]
