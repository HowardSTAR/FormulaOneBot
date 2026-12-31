# Jenkins CI и автоматическое развёртывание F1Hub

Панель: https://jenkins.f1hub.ru/ . Задание: F1Hub-main.

Конфигурация рассчитана на существующий сервер Ubuntu/Docker: production
Compose-проект formulaonebot в /root/FormulaOneBot. Nginx уже занимает 80/443.

## Изоляция сборки и выпуска

1. Контроллер работает без локальных исполнителей. Сеть `f1hub_jenkins_proxy` создаётся конфигурацией `docker-compose-build.yml`. Обновите сетевое подключение Nginx перед пересозданием Jenkins. При внешнем Nginx на хосте удалите подключение proxy либо создайте эту сеть отдельно.
2. Подключите через WebSocket два отдельных агента с эксклюзивными метками. Агент `f1hub-build` работает на отдельной машине с собственным Docker, Buildx builder `f1hub-ci`, Git и одним исполнителем. Передайте ему проверенные `run-ci.sh`, `cleanup-images.sh`, `notify.py`, публичные параметры сборки `build.env` и файл `repository` в `/opt/f1hub-ci`. Последний содержит одно полное имя приватного репозитория образов без тега. Разрешите публикацию только в него.
3. На отдельном агенте `f1hub-release` нужен лишь SSH-клиент. Настройте псевдоним `f1hub-release` с закреплённым ключом хоста и отдельным ключом выпуска. Не передавайте этот ключ агенту сборки. Разрешите запуск на этом узле только установленному доверенному заданию. Контроллеру нужен установленный Jenkinsfile и данные начальной настройки.
4. На сервере приложения установите доверенные `run-ci.sh`, `deploy-verified.sh`, такой же `repository` и доступ к реестру только для чтения. Создайте служебный каталог `/var/lib/f1hub-release` с правами 0700. Нужны Bash, flock, Git и Docker Compose. Для ключа выпуска укажите в authorized_keys принудительную команду без интерактивного доступа. Для VPS используйте следующие опции перед публичным ключом.

```text
restrict,command="/usr/bin/env -i HOME=/root PATH=/usr/local/bin:/usr/bin:/bin WORKSPACE=/var/lib/f1hub-release CI_SCRIPTS=/opt/f1hub-ci F1HUB_APP_DIR=/opt/f1hub F1HUB_COMPOSE_OVERLAY=deploy/vps/compose.yml /bin/bash /opt/f1hub-ci/run-ci.sh receive"
```

Для установки в `/root/FormulaOneBot` исключите обе переменные `F1HUB_*` из команды. Сервер самостоятельно сверяет main, digest, идентификатор и метку версии образа. Агент получает только JSON со статусом. Диагностика последнего запуска хранится на сервере в `release.log`. Настройте срок хранения тегов в реестре. Перед переключением задания проверьте весь путь на тестовом сервере.

## Запуски и проверки

- Только main из HowardSTAR/FormulaOneBot; другие ветки не развёртываются.
- Подписанный GitHub webhook после push; резервный Poll SCM каждые 5 минут.
- Ежедневно в 09:00 и 21:00, Europe/Moscow: сборка и все проверки
  в изолированных контейнерах, без развёртывания и перезапуска приложения.
- После push в main (webhook или резервный Poll SCM): сборка, все проверки,
  затем развёртывание проверенного образа. Poll SCM запускает сборку только
  при изменениях. Ручной запуск выполняет только сборку и проверки.
- Один executor, очередь сборок, последние 10 прогонов и отчётов.
- Checkout → Docker build → lint и frontend/game tests → pytest →
  изолированный health check → Playwright в Chromium и WebKit. Только для запуска после push далее выполняются
  развёртывание и публичный health check.
- Развёртывается тот же образ, который прошёл проверки. Ошибка любой проверки
  пропускает обновление приложения. Устаревший commit не развёртывается.
- Если один прогон объединяет таймер и push, таймер имеет приоритет:
  развёртывание пропускается. Неизвестные причины запуска также не развёртывают образ.
- После каждого прогона результат, число тестов и ссылка приходят в Telegram.
- Сгенерированный bundle front/public/race-game исключён из lint;
  исходники игры проверяются TypeScript-сборкой и тестами.
- Тесты используют отдельную БД и фиктивный Telegram token.
- Серверный набор запускается с `--live`: включены проверки настоящих FastF1
  и OpenF1. Они только читают API и не меняют результаты или рассылки.

### Playwright перед публикацией

Оба Jenkinsfile требуют успешного этапа Playwright до `publish`. На VPS этап обязателен и для изменений только в бэкенде. Правки только в `front/e2e/`, `front/playwright.config.mjs` или `scripts/qa_web.py` запускают сборку образа и Playwright без выпуска. Ручной полный прогон на VPS учитывает параметр `DEPLOY`.

Команда `bash "$CI_SCRIPTS/run-ci.sh" playwright` запускает тестовый HTTP-сервер внутри собранного кандидата и использует его `/app/front/dist`. В сеть одноразовой PostgreSQL с `--network none` подключаются кандидат и браузеры. Порты не публикуются. Браузерный контейнер берётся из `mcr.microsoft.com/playwright` по точной версии из `front/package.json`. Если этап frontend пропущен, зависимости ставятся отдельно по lock-файлу до запуска изолированных сервисов. На агенте нужно место под браузерный образ, сборку и артефакты.

Тесты выполняются по одному, без повторных попыток. Ошибка, таймаут, пропуск, пустой отчёт или отсутствие одного из браузеров останавливают выпуск. [Откройте Playwright в Jenkins](https://jenkins.f1hub.ru/job/F1Hub-main/Playwright/), выберите тест и запустите запись в **Videos**.

Плагин HTML Publisher публикует `reports/playwright/index.html` вместе с медиафайлами даже при падении теста. С параметром `keepAll: false` каждый новый отчёт заменяет предыдущий в каталоге задания `htmlreports/Playwright`. Если этап пропущен или браузеры не создали отчёт, предыдущая публикация остаётся доступной. Архив сборки исключает `reports/playwright/**`, но сохраняет `reports/playwright.xml` и историю результатов.

При настройке контроллера установите HTML Publisher. Администратор помещает проверенный [playwright-link.groovy](playwright-link.groovy) в `$JENKINS_HOME/init.groovy.d/f1hub-playwright-link.groovy` вне рабочего каталога сборки. Скрипт сохраняет ссылку HTML Publisher в меню F1Hub-main, если последняя успешная сборка пропустила Playwright. Он выполняется при запуске Jenkins. Для применения без перезапуска администратор может один раз выполнить тот же файл через Script Console.

Nginx задаёт отдельную политику CSP только для `/job/F1Hub-main/Playwright/index.html`. Хеш `report.js` используется в основной политике и в диагностическом заголовке `Content-Security-Policy-Report-Only`. Правило `map` сохраняет адрес для отправки предупреждений в Jenkins. В `style-src` разрешены стили отчёта и пустое правило `body {}`, которое Playwright временно вставляет при создании скриншотов в WebKit.

При обновлении Playwright проверьте файлы рендерера и их хеши после `npm ci`. Обновите хеши в [конфигурации VPS](../vps/nginx.conf) и [конфигурации отдельного Nginx](nginx-jenkins.conf), включая хеш скрипта в `map`. Проверьте `nginx -t` и перезагрузите конфигурацию прокси. Команды для запуска из корня проекта

```bash
for file in front/node_modules/playwright-core/lib/vite/htmlReport/report.{js,css}; do
  printf '%s sha256-' "$file"
  openssl dgst -sha256 -binary "$file" | openssl base64 -A
  echo
done
node --test front/tests/playwright-report.test.mjs
```

## Доступ

Только f1hub-admin имеет права. Регистрация и анонимное чтение отключены.
Порт 8080 доступен только на loopback, публичная панель работает по HTTPS.
Webhook защищён подписью SHA-256.

Пароль: /root/f1hub-ci/login.txt, права 600. С разрешения пользователя создана
локальная копия secrets/jenkins-login.txt, исключённая из Git.
Telegram token и ID находятся в Jenkins Credentials ci-telegram-bot-token,
ci-telegram-admin-id; webhook secret — ci-webhook-secret.

## Развёртывание и откат

До изменения тегов и перезапуска `deploy-verified.sh` проверяет новый образ с
фактическими production-параметрами Compose, включая серверный `.env` и сетевой
override. Проверяется именно кандидат; импорт валидатора не запускает приложение
или миграции БД. Небезопасные настройки останавливают развёртывание на этом этапе.
Изолированный smoke check с `APP_ENV=test` проверяет запуск приложения, но не
заменяет эту проверку production-конфигурации.

На VPS перед сменой образа `deploy-verified.sh` создаёт дамп PostgreSQL и
восстанавливает его во временную базу. Новый образ проверяет миграцию,
а текущий — совместимость схемы для отката. После успешной проверки дамп
сохраняется в `/opt/f1hub/data/ci-backups/before-last-deploy.dump`.
См. [порядок восстановления PostgreSQL](../../docs/postgresql.md).
Предыдущий образ сохраняется как formulaonebot-rollback:previous.
Проверенный образ получает тег formulaonebot-app:latest; bot/web пересоздаются
с --no-build --no-deps --wait, затем Nginx перечитывает адрес web.

Ошибка запуска или публичного health check возвращает предыдущий образ.
Неудачный откат отмечается отдельным сообщением администратору.
База автоматически не откатывается, чтобы не потерять новые записи.
Будущие изменения схемы должны сохранять совместимость с предыдущей версией.

Неизменившийся образ не вызывает перезапуска приложения. После каждого прогона
удаляются временные кандидаты и старые образы приложения: `formulaonebot-ci`,
`formulaonebot-app`, `formulaonebot-rollback`, `formulaonebot-bot`, `formulaonebot-web`.
Новые образы получают label `ru.f1hub.ci.app=true`, позволяющий удалять их и после
потери тегов. Сохраняются текущий образ, `formulaonebot-rollback:previous` и образы,
используемые любыми контейнерами (включая остановленные). Удаление без `--force`.
Старые образы без тегов и без label нельзя уверенно отнести к приложению,
поэтому они автоматически не удаляются. CI cache ограничен.
Volumes Redis и рабочие данные не очищаются.

## Обслуживание

Доверенная установленная конфигурация CI: /opt/f1hub-ci.
Рабочая директория агента сборки должна быть доступна его Docker по тому же абсолютному пути.
Jenkins home: volume f1hub_jenkins_home.
Job использует установленную копию Jenkinsfile: checkout приложения сам по себе
не заменяет конфигурацию CI. Изменения CI-файлов требуют установки администратором.

Для применения этих изменений на сервере дождитесь окончания текущей сборки,
сохраните копию `/opt/f1hub-ci`, затем установите новый `Jenkinsfile` в
`/opt/f1hub-ci/Jenkinsfile`, а `deploy/jenkins/run-ci.sh` и
`deploy/jenkins/cleanup-images.sh` и `deploy/jenkins/notify.py` — в одноимённые файлы `/opt/f1hub-ci`.
Также установите `deploy/jenkins/deploy-verified.sh` как
`/opt/f1hub-ci/deploy-verified.sh`. Скрипты должны быть доступны Jenkins для чтения.
В административной [Script Console](https://jenkins.f1hub.ru/script) выполните
содержимое `deploy/jenkins/update-job.groovy`: оно обновляет определение job и
сразу устанавливает таймер на 09:00/21:00 по Москве, сохраняя webhook и Poll SCM. Bootstrap повторять
не нужно; сборка и перезапуск приложения при обновлении job не запускаются.
Для разовой очистки накопленных образов на Docker-хосте выполните
`bash /opt/f1hub-ci/cleanup-images.sh`; далее очистка работает в конце прогонов.

Ошибка доставки отчёта в Telegram отмечает прогон как `UNSTABLE`, сохраняя
результат развёртывания. Уже проваленные проверки остаются `FAILURE`, ручная
отмена и таймаут не подавляются. Отправка повторяется до трёх раз; в журнале
виден HTTP-код либо категория ошибки без токена и тела ответа Telegram.

Jenkins: LTS/Java 21, лимит 1 CPU/1 ГБ, Java heap 512 МБ.
Тесты также имеют ограничения ресурсов. BuildKit: 1 CPU/1 ГБ RAM,
до 512 МБ swap, один шаг сборки одновременно. На сервере подключены
`/swapfile-ci` на 512 МБ и `/swapfile-ci-extra` на 1 ГБ (всего 1,5 ГБ swap),
оба файла автоматически подключаются после перезагрузки через `/etc/fstab`.
Node heap при Docker-сборке ограничен 512 МБ. Метаданные версии добавляются
после установки зависимостей, чтобы новый commit не заставлял устанавливать их заново.
Кэш CI ограничен 1500 МБ, кэш стандартного builder — 512 МБ;
в настройках BuildKit размеры заданы строками с единицами измерения.

### Нехватка памяти при сборке

`Killed` вместе с `cannot allocate memory` на шаге APT означает нехватку
памяти при сборке. Предупреждения debconf о TERM/TTY сами по себе её не вызывают.
Если этот шаг упал, тесты и развёртывание не выполняются.

Dockerfile устанавливает только системные библиотеки времени выполнения:
без GCC, `python3-dev` (который в Debian trixie тянет отдельный Python 3.13)
и заголовков X11. Архив ресурсов распаковывается встроенным `zipfile`.
Для Python-зависимостей pip предпочитает готовые wheels; пакеты на чистом
Python могут устанавливаться из исходников. При добавлении нативных зависимостей
нужно проверять наличие wheels для Python 3.11 и архитектуры сервера.

Если ошибка повторяется, на Docker-хосте проверьте доступную RAM/swap,
фактические ограничения builder и сообщения ядра за время сбоя:

```bash
free -h
swapon --show
docker inspect buildx_buildkit_f1hub-ci0 --format '{{json .HostConfig}}'
docker exec buildx_buildkit_f1hub-ci0 sh -c 'cat /sys/fs/cgroup/memory.events /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max'
journalctl -k --since '30 minutes ago' --no-pager
```

Счётчики cgroup приведены для cgroup v2. Лог сборки сам по себе не позволяет
определить, исчерпан ли лимит builder или память всего хоста. Лимиты и swap
меняйте после проверки ресурсов сервера. Обновление Dockerfile подхватывается
при checkout main; повторный bootstrap Jenkins для него не требуется.

22.10.2026 сборка №86 упала на `apt-get`: ядро зафиксировало
`CONSTRAINT_MEMCG` и убийство процесса APT в cgroup BuildKit. При диагностике
из общих 512 МБ swap оставалось свободно лишь 26 МБ. Лимит swap контейнера
не резервирует этот объём на хосте — его также используют Jenkins и приложение.
Добавлен отдельный swap-файл на 1 ГБ без изменения лимитов BuildKit и
перезапуска приложения; прежний `/etc/fstab` сохранён в
`/root/f1hub-ci-backups/oom-20261022-063947/fstab`.
При повторном сбое сравнивайте счётчики `memory.events` до и после сборки:
`oom_kill` сохраняет и предыдущие события.
Повторный ручной [прогон №87](https://jenkins.f1hub.ru/job/F1Hub-main/87/)
завершился `SUCCESS`: Docker build, frontend/game tests, 1578 Python-тестов
(1 пропущен), проверки CI-скриптов и изолированный health check.
Новых событий OOM не было; после очистки свободно 3,6 ГБ диска.
Развёртывание было пропущено, рабочие контейнеры приложения не перезапускались.

```bash
docker compose --project-directory /opt/f1hub-ci -f /opt/f1hub-ci/docker-compose.yml ps
docker logs --tail=100 f1hub-jenkins
python3 /opt/f1hub-ci/test_deploy.py
certbot renew --dry-run
```

Проверки `test_deploy.py`, `test_cleanup.py` и `test_notify.py` в Pipeline
выполняются внутри собранного образа приложения: в контейнере Jenkins нет Python.
Контейнер проверок получает каталог `deploy/jenkins` только для чтения и работает
без Docker socket; операции Docker заменяются тестовыми заглушками.
При обновлении серверных скриптов обязательно копируйте `cleanup-images.sh`
вместе с `run-ci.sh` в `/opt/f1hub-ci`.

TLS обслуживает существующий Nginx-контейнер. Certbot использует webroot
/root/FormulaOneBot/ssl/acme. Renewal deploy hook копирует сертификаты в ssl
и проверяет/перечитывает Nginx.

Первичная установка: configure-server.py, bootstrap.groovy, configure-tls.py.
Backup перед изменениями: /root/f1hub-ci-backups. Bootstrap-секреты и временный
setup API token удаляются после проверки. Повторный bootstrap создаёт новый
пароль, поэтому не используйте его при обычном обновлении.

## Документация

- [Jenkins Pipeline](https://www.jenkins.io/doc/book/pipeline/syntax/)
- [Reverse proxy](https://www.jenkins.io/doc/book/system-administration/reverse-proxy-configuration-with-jenkins/)
- [BuildKit limits](https://docs.docker.com/build/builders/drivers/docker-container/)
