#!/bin/sh
# One-time provisioning. Abort if any of the paths/databases already exists.
set -eu
cd /opt/f1hub
umask 077
test ! -e secrets/pg-dsn
test ! -e postgres
if docker volume inspect turbotears-pg17-data >/dev/null 2>&1; then exit 1; fi
mkdir -m 700 postgres
openssl rand -hex 32 > postgres/admin
# Entrypoint reads the bind mount as the container postgres user.
chown 999:999 postgres/admin
docker compose -f deploy/vps/postgres.yml up -d --wait --wait-timeout 90
password=$(openssl rand -hex 32)
psql_admin() {
    docker exec -i turbotears-pg17 psql -X -v ON_ERROR_STOP=1 -U postgres "$@"
}
psql_admin <<SQL
CREATE ROLE ttapp LOGIN PASSWORD '$password';
CREATE DATABASE tt_main OWNER ttapp;
CREATE DATABASE tt_rehearsal OWNER ttapp;
REVOKE ALL ON DATABASE tt_main FROM PUBLIC;
REVOKE ALL ON DATABASE tt_rehearsal FROM PUBLIC;
SQL
for name in main rehearsal; do
    printf 'host=tt-postgres dbname=tt_%s user=ttapp password=%s\n' "$name" "$password" > "postgres/$name.dsn"
done
install -m 0600 postgres/main.dsn secrets/pg-dsn
