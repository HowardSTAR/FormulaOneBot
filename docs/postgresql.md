# PostgreSQL для TurboTears

Рабочий кластер PostgreSQL 17 использует том `turbotears-pg17-data`. На VPS он запущен через `docker compose -f deploy/vps/postgres.yml` в отдельном проекте, подключён к сети приложения и не публикует порт. Сервисы `web`, `web-new`, `bot`, `worker` и `migrate` получают `TT_DATABASE=postgres` и `TT_POSTGRES_DSN_FILE=/app/secrets/pg-dsn`. Каталог календарей, служебных файлов и блокировок задаёт `APP_DATA_DIR` (по умолчанию `data/`).

## Проверка после запуска

```sh
docker exec turbotears-pg17 pg_isready -U postgres
docker exec formulaonebot-worker-1 python -m app.worker --check
docker exec formulaonebot-worker-1 python -m app.worker --diagnostics
docker exec -i formulaonebot-web-1 python - < deploy/vps/pg-check.py
systemctl list-timers turbotears-postgres-backup.timer
```

Команда `python -m app.migrate` проверяет подготовленную схему. Новая пустая база не подменит существующую при обычном старте. Исходная схема PostgreSQL хранится в `app/migrations/postgres.sql`. Последующие изменения схемы нужно добавлять отдельными версиями для PostgreSQL и проверять на восстановленной копии до выпуска. Транзакции с прежней семантикой `BEGIN IMMEDIATE` используют транзакционную advisory-блокировку. Это защищает составные операции с балансами, объединением аккаунтов и очередями. Простые записи и чтение на других соединениях могут выполняться параллельно.

## Подключение и первый запуск

Создайте отдельную базу PostgreSQL 17 и пользователя, которому принадлежит её пустая схема. В закрытом файле `.env` укажите `TT_POSTGRES_DSN_FILE` с путём к файлу строки подключения или `TT_POSTGRES_URL` с самой строкой. Задайте только один вариант. Файл имеет приоритет. Например, для локальной базы с аутентификацией через настройки libpq можно использовать `TT_POSTGRES_URL=postgresql://ttlocal@127.0.0.1:55437/ttlocal`. На VPS сохраните `TT_DATABASE=postgres` для проверок совместимости при выпуске.

Для **новой пустой схемы** один раз выполните `python -m app.migrate --init` от имени владельца. Схема версии 13 и начальные данные создаются в одной транзакции. При наличии таблиц команда откажется от записи. На существующей базе `python -m app.migrate` только проверяет схему. Для перехода с версии 12 на 13 остановите старые процессы записи, проверьте резервную копию и выполните `python -m app.migrate --upgrade`. Сервис migrate из `docker-compose-build.yml` запускает эту же команду. Она добавляет таблицы ставок и черновиков из `app/migrations/013_prediction_bets.sql` в одной транзакции. Повторный запуск на версии 13 только проверит схему. При обычном запуске приложение требует готовую схему.

При обновлении сохраните совместимый образ и проверенный дамп. Перед восстановлением сделайте пробный импорт в отдельную базу. Для отката кода выберите образ, поддерживающий действующую схему, и сохраните новые записи пользователей.

## Резервные копии и восстановление

Серверный таймер `turbotears-postgres-backup.timer` запускает `deploy/vps/postgres-backup.py` ежедневно в 03:00 UTC. Скрипт создаёт дамп `pg_dump -Fc`, проверяет восстановление с помощью `pg_restore` в отдельную базу и публикует три последних проверенных архива с контрольными суммами в `/opt/f1hub/data/backups/postgres/`. Worker проверяет свежесть и хеш последнего дампа. Для внеплановой копии выполните `systemctl start turbotears-postgres-backup.service`.

Контрольные суммы исходных снимков перехода хранятся в `/opt/f1hub/postgres/before-cutover/`.

Для пробного восстановления используйте новое имя в том же кластере и отдельное подключение. Не меняйте рабочую базу. В примере переменная `DUMP` указывает на проверенный файл. Сначала сравните SHA-256 с манифестом.

```sh
set -eu
name="restore_drill_$(date +%s)"
docker exec turbotears-pg17 createdb -U postgres -O ttapp "$name"
docker exec -i turbotears-pg17 pg_restore -U postgres --role ttapp --no-owner --no-acl --exit-on-error -d "$name" < "$DUMP"
docker exec turbotears-pg17 psql -U postgres -d "$name" -c 'SELECT max(version) FROM schema_migrations'
```

Проверьте приложение на восстановленной копии через `pg-check.py` с отдельным файлом подключения к этой базе. Резервный экспорт формата 2 включает `f1hub/data/bot.dump`, конфигурацию и секреты. При полном восстановлении на новом хосте создайте роль `ttapp`, новую пустую БД и актуальный файл подключения. Сохраните исходные ключи авторизации. Для восстановления первого выпуска поверх исходников ревизии `987fd8ea` в архиве есть `deploy/vps/postgres-release-987fd8ea.tar.gz` с изменёнными файлами приложения. Следующие релизы должны использовать исходники соответствующей версии.

## Локальная среда

На настроенном Mac контейнер `turbotears-pg17` хранит БД `ttlocal` в постоянном томе. Из Python он доступен через `127.0.0.1:55437`, из Compose через сеть `turbotears-local-db`. Для запуска Docker Desktop должен работать. В `.env` выбраны `TT_DATABASE=postgres`, `TT_POSTGRES_DSN_FILE=<абсолютный путь к secrets/local-db/app.dsn>`, `PGHOST=127.0.0.1`, `PGPORT=55437` и `COMPOSE_FILE=docker-compose.yml:docker-compose.postgres.yml`. В Compose хост и порт переопределены. Данные подключения не входят в репозиторий. Локальная БД и рабочая БД независимы.

```sh
.venv/bin/python -m app.migrate
PYTHONPATH=. .venv/bin/python deploy/vps/pg-check.py
.venv/bin/python deploy/vps/postgres-backup.py --db ttlocal --directory data/backups/postgres
```

Последняя команда создаёт и проверяет локальную копию вручную. Плановый серверный таймер работает только на VPS. Для [автотестов](qa-checklist.md) используется одноразовая PostgreSQL в Docker или отдельное подключение `TT_TEST_URL` к базе с именем `tt_test`. На каждую проверку выделяется своя схема.

## Jenkins

На VPS этапы Python и проверки запуска используют каждый свой временный контейнер PostgreSQL 17. Контейнер приложения разделяет с ним только сетевое пространство с loopback. У тестовой БД нет доступа к рабочему тому, сетям приложения или производственным паролям. Авторизация без пароля разрешена только внутри изолированной тестовой среды. Данные и контейнер удаляются после каждого этапа, включая ошибку. Повторную очистку выполняет Jenkins.

Pytest получает `TT_TEST_URL` для `tt_test` и `TT_REQUIRE_POSTGRES=1`. При отсутствии подключения прогон завершается ошибкой. В проверке запуска применяется `python -m app.migrate --init` на пустой схеме.

При обновлении CI установите проверенный `deploy/jenkins/run-ci.sh` в `/opt/f1hub-ci/run-ci.sh`. Агент выполняет серверную копию скрипта.
