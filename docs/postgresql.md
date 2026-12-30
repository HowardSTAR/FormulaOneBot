# PostgreSQL для TurboTears

Рабочий кластер PostgreSQL 17 использует том `turbotears-pg17-data`. На VPS он запущен через `docker compose -f deploy/vps/postgres.yml` в отдельном проекте, подключён к сети приложения и не публикует порт. Сервисы `web`, `web-new`, `bot`, `worker` и `migrate` получают `TT_DATABASE=postgres` и `TT_POSTGRES_DSN_FILE=/app/secrets/pg-dsn`. Переменная `DATABASE_PATH` по-прежнему задаёт каталог календарей, служебных файлов и блокировок. Архивный файл SQLite следует хранить отдельно от новых данных.

## Проверка после запуска

```sh
docker exec turbotears-pg17 pg_isready -U postgres
docker exec formulaonebot-worker-1 python -m app.worker --check
docker exec formulaonebot-worker-1 python -m app.worker --diagnostics
docker exec -i formulaonebot-web-1 python - < deploy/vps/pg-check.py
systemctl list-timers turbotears-postgres-backup.timer
```

Команда `python -m app.migrate` в режиме PostgreSQL проверяет подготовленную схему. Новая пустая база не подменит существующую при обычном старте. Исходная схема PostgreSQL хранится в `app/migrations/postgres.sql`. Последующие изменения схемы нужно добавлять отдельными версиями для PostgreSQL и проверять на восстановленной копии до выпуска. Транзакции с прежней семантикой `BEGIN IMMEDIATE` используют транзакционную advisory-блокировку. Это защищает составные операции с балансами, объединением аккаунтов и очередями. Простые записи и чтение на других соединениях могут выполняться параллельно.

## Перенос

1. Сохраните исходный образ, конфигурацию, ключи и секреты, включая `AUTH_PEPPER`. Подготовьте пустую целевую базу. На новом VPS скрипт `deploy/vps/prepare-postgres.sh` создаёт роли, базы и файлы подключения один раз.
2. Запустите пробный импорт с отдельным файлом подключения. Команда `python -m app.pg_transfer --source /app/data/bot.db --snapshot /app/data/pg-migration/rehearsal.db` читает SQLite через online backup API. Переменную `TT_POSTGRES_DSN_FILE` нужно передать в окружении команды. Импортёр не загружает локальный `.env` для выбора цели.
3. Проверьте копию через `pg-check.py` и выполните пробное восстановление. Остановите все процессы записи, сделайте новый снимок с другим именем и повторите перенос в пустую рабочую базу. Скрипт `deploy/vps/cutover-postgres.sh` привязан к исходной установке и тегам этой миграции. Не повторяйте его на уже переключённом сервере.
4. Импортёр проверяет целостность SQLite, внешние ключи, полный набор таблиц и столбцов, хеш каждого значения в составе строки с учётом типа, числа повторов и последовательности идентификаторов. Проверки проходят внутри транзакции. Для старой схемы обновляется отдельная копия, сверяются исходные поля. На актуальном снимке до открытия записи доступна повторная сверка через `--verify-only`.
5. До открытия трафика возможен возврат к сохранённому образу и исходному файлу. После начала записи в PostgreSQL сохраняйте PostgreSQL как источник данных. Для отката приложения используйте совместимый образ. При необходимости восстановления остановите запись и отдельно сохраните все новые изменения. Нельзя просто включить старый файл SQLite.

## Резервные копии и восстановление

Серверный таймер `turbotears-postgres-backup.timer` запускает `deploy/vps/postgres-backup.py` ежедневно в 03:00 UTC. Скрипт создаёт дамп `pg_dump -Fc`, проверяет восстановление с помощью `pg_restore` в отдельную базу и публикует три последних проверенных архива с контрольными суммами в `/opt/f1hub/data/backups/postgres/`. Worker проверяет свежесть и хеш последнего дампа. Для внеплановой копии выполните `systemctl start turbotears-postgres-backup.service`.

В каталоге `/opt/f1hub/data/pg-migration/` сохранены финальная SQLite `final.db` и первая проверенная копия PostgreSQL `first.dump`. Их SHA-256 находятся в `/opt/f1hub/postgres/before-cutover/`. Отчёты сверки хранятся в `/opt/f1hub/postgres/final.json` и `restore-check.json`. Они содержат количества строк без пользовательских полей. Данные, записанные после переключения, нужно восстанавливать из более свежих копий. Одни ежедневные дампы не обеспечивают восстановление на произвольную секунду.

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

Последняя команда создаёт и проверяет локальную копию вручную. Плановый серверный таймер работает только на VPS. Тесты по умолчанию используют временные файлы SQLite. Для проверки PostgreSQL передайте `TT_TEST_URL` с подключением к отдельной базе `tt_test` и запустите `python -m pytest -q`. Для каждого теста создаётся собственная схема. Сценарии старых миграций, WAL и архивов SQLite остаются на SQLite.
