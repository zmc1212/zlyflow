#!/usr/bin/env bash
set -Eeuo pipefail

readonly SERVICE="zly-ai-video-studio"
readonly HEALTH_URL="http://127.0.0.1:18189/api/health"
readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ $# -gt 0 ]]; then
  ARCHIVE="$1"
elif [[ -f "${SCRIPT_DIR}/packages/zly-ai-video-studio_latest_with_data.tar" ]]; then
  ARCHIVE="${SCRIPT_DIR}/packages/zly-ai-video-studio_latest_with_data.tar"
elif [[ -f "${SCRIPT_DIR}/zly-ai-video-studio_latest_with_data.tar" ]]; then
  ARCHIVE="${SCRIPT_DIR}/zly-ai-video-studio_latest_with_data.tar"
elif [[ -f "${SCRIPT_DIR}/packages/zly-ai-video-studio_latest.tar" ]]; then
  ARCHIVE="${SCRIPT_DIR}/packages/zly-ai-video-studio_latest.tar"
else
  ARCHIVE="${SCRIPT_DIR}/zly-ai-video-studio_latest.tar"
fi
readonly ARCHIVE

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

command -v docker >/dev/null 2>&1 || fail "Docker is not installed or not on PATH."
docker compose version >/dev/null 2>&1 || fail "Docker Compose Plugin is unavailable."
command -v curl >/dev/null 2>&1 || fail "curl is not installed or not on PATH."
[[ -f "${SCRIPT_DIR}/compose.yaml" ]] || fail "compose.yaml was not found next to this script."
[[ -f "${ARCHIVE}" ]] || fail "Image archive was not found: ${ARCHIVE}"

cd "${SCRIPT_DIR}"
services="$(docker compose config --services)"

echo "[1/6] Loading image archive: ${ARCHIVE}"
docker load -i "${ARCHIVE}"

echo "[2/6] Checking MySQL authentication"
if grep -Fxq mysql <<< "${services}"; then
  docker compose up -d --no-build --no-recreate mysql
fi
if ! docker compose run --rm --no-deps -T --entrypoint python "${SERVICE}" - <<'PY'
import os
import sys
from importlib.util import find_spec

if os.getenv("ZLY_AI_VIDEO_STUDIO_DB_BACKEND", "").strip().lower() == "sqlite" or find_spec("backend.app.db") is None:
    sys.exit(0)

from pymysql.err import OperationalError

from backend.app.db import connect_mysql_with_retry, mysql_settings_from_env_or_docs

config = mysql_settings_from_env_or_docs()
try:
    connect_mysql_with_retry(config, database=None, autocommit=True).close()
except OperationalError as error:
    if error.args[:1] != (1045,):
        raise
    sys.exit(
        f"MySQL authentication failed (1045) for {config['user']} at "
        f"{config['host']}:{config['port']}. Check ZLY_MYSQL_* in the server .env "
        "against the existing MySQL account and its allowed connection hosts."
    )
print("MySQL authentication succeeded.")
PY
then
  fail "MySQL check failed. Deployment stopped before recreating ${SERVICE}."
fi

echo "[3/6] Recreating ${SERVICE} without rebuilding"
docker compose up -d --no-build --no-deps --force-recreate "${SERVICE}"

echo "[4/6] Container status"
docker compose ps "${SERVICE}"

echo "[5/6] Waiting for ${HEALTH_URL}"
health_ok=0
for attempt in $(seq 1 15); do
  if health_payload="$(curl --fail --silent --show-error --connect-timeout 3 "${HEALTH_URL}")"; then
    echo "Deployment completed. Health response: ${health_payload}"
    health_ok=1
    break
  fi
  sleep 2
done

if [[ $health_ok -eq 0 ]]; then
  echo "Health check did not succeed within 30 seconds. Recent container logs:" >&2
  docker compose logs --tail 100 "${SERVICE}" >&2 || true
  exit 1
fi

echo "[6/6] Migrating old SQLite data to MySQL (if any)..."
docker compose exec -T zly-ai-video-studio python backend/scripts/migrate_sqlite_to_mysql.py --sqlite /var/lib/zly-ai-video-studio/zly-ai-video-studio.db || echo "No SQLite data found or migration skipped."
exit 0
