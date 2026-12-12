#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

for command_name in docker; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "Ошибка: команда '$command_name' не найдена." >&2
        exit 1
    fi
done

if ! docker compose version >/dev/null 2>&1; then
    echo "Ошибка: установите Docker Compose plugin." >&2
    exit 1
fi

if [[ ! -f .env ]]; then
    cp .env.example .env
fi

docker compose config --quiet
docker compose build --pull
docker compose up --detach
docker compose ps

echo
echo "Jenkins запущен только на http://127.0.0.1:8080."
echo "Настройте Nginx и HTTPS по инструкции README.md."
echo "Первичный пароль:"
docker compose exec --no-TTY jenkins \
    cat /var/jenkins_home/secrets/initialAdminPassword
