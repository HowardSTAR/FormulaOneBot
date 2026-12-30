#!/bin/bash
# Single-host, one-time cutover. Run from a root-owned staged release.
set -euo pipefail
umask 077
stage=$(cd "$(dirname "$0")/../.." && pwd)
cd /opt/f1hub
export APP_VERSION=latest
candidate=$(docker image inspect formulaonebot-pg:candidate --format '{{.Id}}')
previous=$(docker image inspect formulaonebot-pg:sqlite-original --format '{{.Id}}')
nginx=deploy/vps/nginx.conf
backup=/opt/f1hub/postgres/before-cutover
work=data/pg-migration
compose() { docker compose -f docker-compose-build.yml -f deploy/vps/compose.yml "$@"; }
proxy() {
    cat "$1" > "$nginx"
    docker exec formulaonebot-nginx-1 nginx -t
    docker exec formulaonebot-nginx-1 nginx -s reload
}
event() { echo "$(date -u +%T) $*"; }
code() { curl --connect-timeout 3 --max-time 8 -sS -o /dev/null -w '%{http_code}' --resolve "$1:443:127.0.0.1" "https://$1/health"; }
wait_for() {
    for attempt in {1..20}; do
        if [ "$(code f1hub.ru)" = "$1" ] && [ "$(code new.f1hub.ru)" = "$1" ]; then return 0; fi
        sleep 1
    done
    return 1
}
# Refuse to operate on an unexpected or already switched installation.
test ! -e postgres/active
test ! -e "$backup"
test ! -e "$work/final.db"
test -s postgres/stage-verify.json
test -s secrets/pg-dsn
test -s "$stage/deploy/vps/pg-check.py"
! grep -q '^TT_\(DATABASE\|POSTGRES\)' .env || exit 1
for service in web web-new bot worker; do
    test "$(docker inspect "formulaonebot-$service-1" --format '{{.Image}}')" = "$previous"
done
test "$(docker exec turbotears-pg17 psql -U postgres -d tt_main -XAtc "select count(*) from pg_tables where schemaname='public'")" = 0
test "$(df -Pm . | awk 'NR==2 {print $4}')" -gt 5500
wait_for 200
mkdir "$backup"
cp -p .env "$backup/env"
cp -p "$nginx" "$backup/nginx.conf"
cp -p /opt/f1hub-ci/deploy-verified.sh "$backup/deploy-verified.sh"
cp -p /usr/local/sbin/turbotears-export-backup "$backup/export"
printf '%s\n' "$previous" "$candidate" > "$backup/images"
# Keep the Jenkins and certificate virtual hosts up during maintenance.
sed -E '/^[[:space:]]*server_name (f1hub\.ru www\.f1hub\.ru|new\.f1hub\.ru);$/a\    return 503;' \
    "$nginx" > "$backup/maintenance.conf"
test "$(grep -c 'return 503;' "$backup/maintenance.conf")" = 2
install -m 700 "$stage/deploy/vps/postgres-backup.py" deploy/vps/postgres-backup.py
install -m 600 "$stage/deploy/vps/pg-check.py" deploy/vps/pg-check.py
install -m 644 "$stage"/deploy/vps/turbotears-postgres-backup.* /etc/systemd/system/
systemctl daemon-reload
systemd-analyze verify turbotears-postgres-backup.timer turbotears-postgres-backup.service
systemctl is-active --quiet f1hub-release.socket
stopped=0
opened=0
finish() {
    rc=$?
    trap - EXIT INT TERM
    set +e
    if [ "$rc" != 0 ] && [ "$opened" = 0 ]; then
        event "pre-open failure, resuming original SQLite services"
        if [ "$stopped" = 1 ]; then
            compose stop web web-new bot worker
            install -m 600 "$backup/env" .env
            docker tag "$previous" formulaonebot-app:latest
            compose up -d --no-build --no-deps --wait --wait-timeout 120 web web-new bot worker
        fi
        if [ -e postgres/active ]; then mv postgres/active postgres/not-opened; fi
        proxy "$backup/nginx.conf"
        wait_for 200 && event "original web restored"
    elif [ "$rc" != 0 ]; then
        event "PostgreSQL may have new writes. Keep it authoritative and repair forward."
    fi
    systemctl start f1hub-release.socket
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
systemctl stop f1hub-release.socket
if systemctl list-units 'f1hub-release@*.service' --state=running --no-legend | grep -q .; then exit 1; fi
install -m 750 "$stage/deploy/jenkins/deploy-verified.sh" /opt/f1hub-ci/deploy-verified.sh
install -m 700 "$stage/deploy/vps/export-recovery-backup.py" /usr/local/sbin/turbotears-export-backup
event "stopping scheduled writes"
stopped=1
compose stop -t 45 bot worker
proxy "$backup/maintenance.conf"
wait_for 503
event "maintenance confirmed"
compose stop -t 35 web web-new
for service in web web-new bot worker; do
    test "$(docker inspect "formulaonebot-$service-1" --format '{{.State.Running}}')" = false
done
# No networked source credentials or bot token in the transfer container.
docker run --rm --network formulaonebot_default \
    -v /opt/f1hub/secrets/pg-dsn:/run/pg-dsn:ro -e TT_POSTGRES_DSN_FILE=/run/pg-dsn \
    -v /opt/f1hub/data:/app/data -e APP_ENV=test -e BOT_TOKEN=123456:TEST \
    "$candidate" python -m app.pg_transfer --source /app/data/bot.db \
    --snapshot /app/data/pg-migration/final.db > postgres/final.json
sha256sum "$work/final.db" > "$backup/snapshot.sha256"
tail -c120 postgres/final.json
event "full row comparison passed"
systemctl start --no-block turbotears-postgres-backup.service
printf '\nTT_DATABASE=postgres\nTT_POSTGRES_DSN_FILE=/app/secrets/pg-dsn\n' >> .env
docker tag "$candidate" formulaonebot-app:latest
compose up -d --no-build --no-deps --wait --wait-timeout 120 web web-new
for service in web web-new; do
    test "$(docker inspect "formulaonebot-$service-1" --format '{{.Image}}')" = "$candidate"
    docker exec "formulaonebot-$service-1" python -c '
import psycopg
from app.postgres import dsn
with psycopg.connect(dsn()) as c:
 assert c.execute("select current_database()").fetchone()[0]=="tt_main"
 assert c.execute("select max(version) from schema_migrations").fetchone()[0]==12'
done
docker exec -i formulaonebot-web-1 python - < deploy/vps/pg-check.py
for attempt in {1..120}; do
    if compgen -G 'data/backups/postgres/backup_*.json' >/dev/null; then break; fi
    if systemctl is-failed --quiet turbotears-postgres-backup.service; then exit 1; fi
    sleep 1
done
docker exec formulaonebot-web-1 python -c 'from app.utils.backup import create_backup; assert create_backup()["database"]=="tt_main"'
systemctl enable --now turbotears-postgres-backup.timer
date -u > postgres/active
# From here on PG may receive traffic. Never silently discard new writes.
opened=1
proxy "$backup/nginx.conf"
wait_for 200
event "web checks passed, resuming bot and worker"
compose up -d --no-build --no-deps --wait --wait-timeout 150 bot worker
docker exec formulaonebot-worker-1 python -m app.worker --check
event "cutover complete"
