#!/bin/sh
set -eu
report=${DEPLOY_REPORT:-/reports/deployment.json}
cd "${F1HUB_APP_DIR:-/root/FormulaOneBot}"
compose() {
  if [ -n "${F1HUB_COMPOSE_OVERLAY:-}" ]; then
    docker compose -f docker-compose-build.yml -f "$F1HUB_COMPOSE_OVERLAY" "$@"
    return
  fi
  if [ -f docker-compose.network.yml ]; then
    docker compose -f docker-compose-build.yml -f docker-compose.network.yml "$@"
  else
    docker compose -f docker-compose-build.yml "$@"
  fi
}
previous=$(docker inspect formulaonebot-web-1 --format '{{.Image}}')
previous_bot=$(docker inspect formulaonebot-bot-1 --format '{{.Image}}')
previous_worker=$(docker inspect formulaonebot-worker-1 --format '{{.Image}}' 2>/dev/null || true)
test "$previous" = "$previous_bot"
if [ -n "$previous_worker" ]; then test "$previous" = "$previous_worker"; fi
candidate=$(docker image inspect "$APP_IMAGE" --format '{{.Id}}')
retired=$(docker image inspect formulaonebot-rollback:previous --format '{{.Id}}' 2>/dev/null || true)
if [ "$candidate" = "$previous" ]; then
  printf '{"status":"unchanged"}\n' > "$report"
  exit 0
fi
# Check the candidate with the effective production Compose environment before
# changing tags or restarting services. CI's APP_ENV=test smoke check cannot
# catch missing secrets, HTTP origins or insecure mail settings on the host.
printf '%s\n' 'services:' '  web:' "    image: $candidate" | \
  compose -f - run --rm --no-deps --pull never -T --entrypoint python web -c \
  'from app.security import validate_production_security
validate_production_security()
import os
from datetime import datetime, timezone, timedelta
until = os.getenv("PREDICTION_RACE_DAY_EXCEPTION_UNTIL")
if until and datetime.now(timezone.utc) < datetime.fromisoformat(until.replace("Z", "+00:00")):
 from app.services.prediction_service import get_prediction_window
 end = datetime.fromisoformat(until.replace("Z", "+00:00"))
 spec = os.environ["PREDICTION_RACE_DAY_EXCEPTION"].split(":")
 event = {"round": int(spec[1]), "race_start_utc": end.isoformat(), "practice1_start_utc": (end-timedelta(days=2)).isoformat(), "quali_start_utc": (end-timedelta(days=1)).isoformat()}
 assert get_prediction_window(event)[1] == end, "Candidate would remove the active race-day prediction exception"
print("Production security configuration validated.")'

if [ -f .env ] && grep -qx 'TT_DATABASE=postgres' .env; then
  # Fail closed on pre-PostgreSQL images, including old Jenkins rebuilds.
  test -s secrets/pg-dsn
  printf '%s\n' 'services:' '  web:' "    image: $candidate" | \
    compose -f - run --rm --no-deps --pull never -T --entrypoint python web -c \
    'from app.db import db
from app.postgres import dsn
if not db.postgres or not dsn(): raise SystemExit("PostgreSQL support required")'
  db_probe="ci_restore_$(date +%s)_$$"
  pg_exec() { docker exec -i turbotears-pg17 "$@"; }
  pg_exec createdb -U postgres -O ttapp "$db_probe"
  cleanup_postgres() {
    pg_exec dropdb -U postgres --if-exists "$db_probe" </dev/null
  }
  trap cleanup_postgres EXIT
  umask 077
  mkdir -p data/ci-backups
  archive=data/ci-backups/before-last-deploy.dump
  pg_exec pg_dump -U postgres -Fc --no-owner --no-acl tt_main >"$archive.partial"
  pg_exec pg_restore -U postgres --role ttapp --no-owner --no-acl --exit-on-error \
    -d "$db_probe" <"$archive.partial"
  check_probe='
import asyncio, os, sys
from psycopg.conninfo import make_conninfo
from app.postgres import dsn
url = make_conninfo(dsn(), dbname=sys.argv[1])
os.environ.pop("TT_POSTGRES_DSN_FILE", None)
os.environ["TT_POSTGRES_URL"] = url
from app.db import db
async def check():
 try:
  if sys.argv[2] == "upgrade": await db.init_tables()
  await db.initialize()
 finally: await db.close()
asyncio.run(check())'
  printf '%s\n' 'services:' '  web:' "    image: $candidate" | \
    compose -f - run --rm --no-deps --pull never -T --entrypoint python web \
    -c "$check_probe" "$db_probe" upgrade
  docker exec formulaonebot-web-1 python -c "$check_probe" "$db_probe" check
  mv "$archive.partial" "$archive"
  cleanup_postgres
  trap - EXIT
else
  # A missing production selector must never send a PostgreSQL installation back to SQLite.
  test ! -f postgres/active
docker exec formulaonebot-web-1 python -c '
import os,sqlite3,pathlib
p=pathlib.Path("/app/data/ci-backups"); p.mkdir(exist_ok=True)
src=sqlite3.connect(os.environ.get("DATABASE_PATH","/app/data/bot.db"),timeout=30)
dst=sqlite3.connect(p/"before-last-deploy.db")
with dst:
 src.backup(dst)
 assert dst.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
dst.close(); src.close()
'
# Rehearse on a disposable snapshot. Never restore an old snapshot over live writes.
probe=/app/data/ci-backups/rollback-probe.db
cleanup_probe() {
  docker exec formulaonebot-web-1 python -c '
import pathlib
for suffix in ("", "-shm", "-wal", "-journal"):
 pathlib.Path("/app/data/ci-backups/rollback-probe.db" + suffix).unlink(missing_ok=True)
pathlib.Path("/app/data/ci-backups/rollback-probe.migrate.lock").unlink(missing_ok=True)' || true
}
trap cleanup_probe EXIT
cleanup_probe
printf '%s\n' 'services:' '  web:' "    image: $candidate" | \
  compose -f - run --rm --no-deps --pull never -T -e DATABASE_PATH="$probe" --entrypoint python web -c '
import asyncio, os, pathlib, shutil
from app.migrate import main
target = pathlib.Path(os.environ["DATABASE_PATH"])
assert target == pathlib.Path("/app/data/ci-backups/rollback-probe.db")
shutil.copyfile(target.with_name("before-last-deploy.db"), target)
asyncio.run(main())'
docker exec formulaonebot-web-1 python -c '
import asyncio, os
os.environ.update(DATABASE_PATH="/app/data/ci-backups/rollback-probe.db", DATABASE_AUTO_MIGRATE="false")
from app.db import db
async def check_rollback_schema():
 try:
  await db.initialize()
  await db.conn.execute("SELECT id FROM users LIMIT 1")
 finally:
  await db.close()
asyncio.run(check_rollback_schema())'
cleanup_probe
trap - EXIT
fi
docker tag "$previous" formulaonebot-rollback:previous
printf '{"status":"deploying"}\n' > "$report"
changed=0
rollback() {
  status=$?
  trap - EXIT INT TERM
  if [ "$changed" = 1 ]; then
    echo 'Deploy failed. Restoring the previous application image.' >&2
    # The original release owned schedules in the bot. Never leave a new worker
    # running alongside it when rolling back the first worker deployment.
    compose stop worker || true
    docker tag "$previous" formulaonebot-app:latest
    restore_runtime() {
      if [ -n "$previous_worker" ]; then
        compose up -d --no-build --no-deps --wait --wait-timeout 120 bot web web-new worker
      else
        compose rm -f worker
        # The first pre-worker image cannot import the new heartbeat probe.
        printf '%s\n' 'services:' '  bot:' '    healthcheck:' \
          '      test: ["CMD", "python", "-c", "import os; os.kill(1, 0)"]' | \
          compose -f - up -d --no-build --no-deps --wait --wait-timeout 120 bot web web-new
      fi
    }
    if restore_runtime && \
      docker exec formulaonebot-nginx-1 nginx -s reload; then
      printf '{"status":"rolled_back"}\n' > "$report"
    else
      printf '{"status":"rollback_failed"}\n' > "$report"
      echo 'ROLLBACK FAILED: administrator intervention required.' >&2
    fi
  fi
  exit "$status"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker tag "$candidate" formulaonebot-app:latest
changed=1
# Stop the old schedule owner before the new one can run. Schema changes in this
# release are additive, allowing the old image to resume if deployment fails.
compose stop bot worker
compose run --rm --no-deps --pull never -T migrate
# Restore web routing as soon as both web processes are ready; bot startup must
# not delay the proxy refresh after the web containers receive new addresses.
compose up -d --no-build --no-deps --wait --wait-timeout 120 web web-new
docker exec formulaonebot-nginx-1 nginx -t
docker exec formulaonebot-nginx-1 nginx -s reload
compose up -d --no-build --no-deps --wait --wait-timeout 120 bot worker
docker exec formulaonebot-web-1 python -c '
import json,urllib.request
for host in ["f1hub.ru","www.f1hub.ru","new.f1hub.ru"]:
 d=json.load(urllib.request.urlopen("https://"+host+"/health",timeout=15))
 assert d["status"]=="ok" and d["database"]=="ready"
'
printf '{"status":"deployed"}\n' > "$report"
trap - EXIT INT TERM
if [ -n "$retired" ] && [ "$retired" != "$previous" ] && [ "$retired" != "$candidate" ]; then
  # Remove only the former rollback image, after the new release is healthy.
  docker image rm "$retired" >/dev/null 2>&1 || true
fi
echo 'Verified image deployed. Previous image remains available for rollback.'
