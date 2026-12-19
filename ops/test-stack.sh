#!/usr/bin/env bash
# Run only against the isolated CI Compose project.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true || { echo "This script stops a CI replica."; exit 1; }
site=http://127.0.0.1:8000
prom=http://127.0.0.1:9090

docker compose exec -T nginx nginx -t
docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
docker compose exec -T redis redis-cli ping | grep PONG
docker compose ps --status running --services | grep -Fx worker
docker compose exec -T app1 python - <<'PY'
from ops.bucket import client
from os import environ
s3 = client()
bucket = environ["S3_BUCKET"]
s3.put_object(Bucket=bucket, Key="ci.txt", Body=b"private object")
assert s3.get_object(Bucket=bucket, Key="ci.txt")["Body"].read() == b"private object"
PY
curl -fsS "$site/healthz" | jq -e '.status == "ok"'
curl -fsS "$site/" | grep -F 'Мастер и Маргарита' > /dev/null
for i in {1..12}; do
  curl -fsS "$site/livez" | jq -er .node
done > /tmp/replicas.txt
diff -u <(printf 'app1\napp2\n') <(sort -u /tmp/replicas.txt)

docker compose run --rm --no-deps -T locust
curl -fsSG "$prom/api/v1/query" --data-urlencode 'query=sum(up{job="bookshelf"})' |
  jq -e '.data.result[0].value[1] == "2"'
docker compose stop app1
curl --retry 5 --retry-all-errors -fsS "$site/livez" | jq -e '.node == "app2"'
for i in {1..15}; do
  if curl -fsS "$prom/api/v1/alerts" |
      jq -e '.data.alerts[] | select(.labels.alertname=="ReplicaUnavailable" and .state=="firing")'; then
    fired=true
    break
  fi
  sleep 3
done
test "${fired:-false}" = true
docker compose start app1
docker compose up -d --wait --wait-timeout 120
curl -fsS "$site/" > /dev/null
curl -fsS -u admin:bookshelf-demo http://127.0.0.1:3000/api/dashboards/uid/bookshelf |
  jq -e '.dashboard.panels | length >= 8'
