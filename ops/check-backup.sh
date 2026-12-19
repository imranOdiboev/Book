#!/usr/bin/env bash
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true || exit 1
docker compose build backup
docker compose stop nginx app1 app2 worker
snapshot=$(docker compose run --rm -T --no-deps backup save | tail -1)
docker compose run --rm -T --no-deps backup check "$snapshot"
# Restore into fresh, separate volumes. Never reset the source project.
docker compose -p recovered run --build --rm -T backup restore "$snapshot"
docker compose -p recovered exec -T db psql -U bookshelf -tAc \
    "SELECT count(*) FROM pg_tables WHERE schemaname='public'" | grep -E '^[1-9]'
docker compose -p recovered run --rm --no-deps -T --entrypoint python backup - <<'PY'
from ops.bucket import client
from os import environ
assert client().get_object(Bucket=environ["S3_BUCKET"], Key="ci.txt")["Body"].read() == b"private object"
PY
