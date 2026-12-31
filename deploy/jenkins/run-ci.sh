#!/usr/bin/env bash
set -Eeuo pipefail
cd "$WORKSPACE"
F1HUB_APP_DIR=${F1HUB_APP_DIR:-/root/FormulaOneBot}
export F1HUB_APP_DIR
ci_user="$(id -u):$(id -g)"
if [[ "${F1HUB_ROOTLESS:-0}" == 1 ]]; then
  # In a rootless daemon, UID 0 maps to the unprivileged workspace owner.
  docker info --format '{{json .SecurityOptions}}' | grep -q '"name=rootless"' || exit 1
  ci_user=0:0
fi
# Optional, root-managed DNS overrides for routes unavailable from this host.
# Keep hostnames intact so HTTPS certificate validation still applies.
network_args=()
if [[ -f "$CI_SCRIPTS/network.env" ]]; then
  while IFS='=' read -r host address; do
    case "$host" in deb.debian.org|api.telegram.org) ;; *) continue ;; esac
    if [[ ! "$address" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
      echo 'Invalid CI network override address.' >&2
      exit 1
    fi
    network_args+=(--add-host "$host=$address")
  done < "$CI_SCRIPTS/network.env"
fi
# Share loopback only with this stage's disposable database. No published
# ports, production volumes, credentials or application networks.
start_test_postgres() {
  local network=$1
  pg_name="f1hub-ci-pg-$BUILD_NUMBER"
  test_url='postgresql://tt_test@127.0.0.1:5432/tt_test'
  docker run -d --rm --name "$pg_name" --network "$network" --memory=384m --cpus=1 \
    -e POSTGRES_HOST_AUTH_METHOD=trust postgres:17-bookworm \
    -c listen_addresses=127.0.0.1 -c shared_buffers=32MB -c max_connections=32 \
    -c timezone=UTC -c max_wal_size=128MB -c min_wal_size=32MB >/dev/null
  trap cleanup_test_postgres EXIT
  for attempt in $(seq 1 60); do
    # The temporary server used by initdb never accepts TCP connections.
    if docker exec "$pg_name" pg_isready -q -h 127.0.0.1 -U postgres; then
      docker exec "$pg_name" psql -X -v ON_ERROR_STOP=1 -U postgres \
        -c 'CREATE ROLE tt_test LOGIN' -c 'CREATE DATABASE tt_test OWNER tt_test' \
        -c 'SHOW server_version'
      return 0
    fi
    sleep 1
  done
  echo 'PostgreSQL test cluster failed to start' >&2
  return 1
}

cleanup_test_postgres() {
  docker rm -f --volumes "$pg_name" >/dev/null 2>&1 || true
}

case "${1:?stage required}" in
  contracts)
    # This image has Git and Bash, but no app dependencies. Do not mount the
    # Docker socket, credentials, the main checkout or the agent's state file.
    checks=f1hub-checks:python311-v1
    if ! docker image inspect "$checks" >/dev/null 2>&1; then
      docker build --pull=false -t "$checks" - <<'DOCKER'
FROM python:3.11-alpine
RUN apk add --no-cache bash git
ENV PYTHONDONTWRITEBYTECODE=1
DOCKER
    fi
    docker run --rm --name "f1hub-ci-contracts-$BUILD_NUMBER" --memory=192m --cpus=1 \
      --network none --user "$ci_user" -e HOME=/tmp \
      -v "$WORKSPACE/deploy:/deploy:ro" -v "$WORKSPACE/reports:/reports" \
      -w /deploy/jenkins "$checks" sh -ec '
        for script in *.sh; do bash -n "$script"; done
        python contract_suite.py /reports/contracts.xml
      '
    ;;
  build)
    test -f app-assets.zip
    test -f Dockerfile
    docker buildx prune --builder default --all --force --max-used-space 512MB --reserved-space 0B
    docker buildx prune --builder f1hub-ci --all --force --max-used-space 1500MB --reserved-space 256MB
    available_kb=$(df -Pk "$WORKSPACE" | awk 'NR==2 {print $4}')
    if (( available_kb < 2500000 )); then
      echo 'Less than 2.5 GB free. Build stopped before production is changed.' >&2
      exit 1
    fi
    args=()
    if [[ -f "$CI_SCRIPTS/build.env" ]]; then
      while IFS='=' read -r key value; do
        [[ "$key" == VITE_* ]] && args+=(--build-arg "$key=$value")
      done < "$CI_SCRIPTS/build.env"
    fi
    docker buildx build --builder f1hub-ci --load --provenance=false --progress plain \
      ${network_args[@]+"${network_args[@]}"} \
      --build-arg "APP_VERSION=$(git rev-parse --short=12 HEAD)" \
      --label ru.f1hub.ci.app=true \
      ${args[@]+"${args[@]}"} --tag "$APP_IMAGE" .
    ;;
  frontend)
    # The source checkout contains the asset archive only.
    extractor="$APP_IMAGE"
    if [[ "${CI_SCOPE:-}" == web-tests ]]; then extractor=python:3.11-alpine; fi
    docker run --rm --network none --user "$ci_user" \
      -v "$WORKSPACE:/workspace" -w /workspace "$extractor" \
      python scripts/pack_assets.py --extract
    npm_cache=()
    if [[ "${F1HUB_ROOTLESS:-0}" == 1 ]]; then
      # One disposable download cache for both lockfiles. Never share node_modules.
      npm_cache=(-v f1hub-ci-npm:/tmp/npm-cache)
    fi
    docker run --rm --name "f1hub-ci-front-$BUILD_NUMBER" --memory=768m --cpus=1 \
      ${npm_cache[@]+"${npm_cache[@]}"} \
      --user "$ci_user" -e HOME=/tmp -e npm_config_cache=/tmp/npm-cache \
      -e NODE_OPTIONS=--max-old-space-size=512 \
      -v "$WORKSPACE:/workspace" -w /workspace node:22-alpine sh -ec '
        cd front
        npm ci --prefer-offline --no-audit --no-fund
        npm run lint -- --ignore-pattern "public/race-game/**"
        node --experimental-strip-types --test \
          --test-reporter=spec --test-reporter-destination=stdout \
          --test-reporter=junit --test-reporter-destination=/workspace/reports/frontend.xml \
          tests/*.test.mjs tests/*.test.ts ../tests/navigation.test.mjs
        cd ../race-game
        npm ci --prefer-offline --no-audit --no-fund
        node --test --test-reporter=spec --test-reporter-destination=stdout \
          --test-reporter=junit --test-reporter-destination=/workspace/reports/game.xml tests/*.test.mjs
        cd ../front
        npm run test:mutations
      '
    ;;
  python)
    test_network=none
    live_args=()
    if [[ "${CI_LIVE_TESTS:-1}" == 1 ]]; then live_args=(--live); test_network=bridge; fi
    start_test_postgres "$test_network"
    scratch=()
    if [[ "${F1HUB_ROOTLESS:-0}" == 1 ]]; then
      # Keep temporary fixtures off the host disk.
      scratch=(--tmpfs /ci-tmp:rw,mode=1777,size=192m)
      live_args+=(--basetemp=/ci-tmp/pytest -o tmp_path_retention_policy=failed)
    fi
    mkdir -p .ci-logs .ci-fastf1-cache .ci-f1bot-cache
    docker run --rm --name "f1hub-ci-python-$BUILD_NUMBER" --memory=768m --cpus=1 \
      ${scratch[@]+"${scratch[@]}"} \
      --user "$ci_user" -e HOME=/tmp -e BOT_TOKEN=123456:TEST \
      -e ADMIN_IDS=100000001 -e ADMIN_TELEGRAM_ID=100000001 -e ADMIN_EMAIL=ci-admin@example.com \
      --network "container:$pg_name" -e TT_TEST_URL="$test_url" -e TT_REQUIRE_POSTGRES=1 \
      -e REDIS_URL= -e APP_ENV=test \
      -e COVERAGE_FILE=/app/reports/.coverage \
      -v "$WORKSPACE/tests:/app/tests:ro" -v "$WORKSPACE/pytest.ini:/app/pytest.ini:ro" \
      -v "$WORKSPACE/.coveragerc:/app/.coveragerc:ro" \
      -v "$WORKSPACE/app-assets.zip:/app/app-assets.zip:ro" \
      -v "$WORKSPACE/legacy:/app/legacy:ro" \
      -v "$WORKSPACE/docker-compose-build.yml:/app/docker-compose-build.yml:ro" \
      -v "$WORKSPACE/scripts:/app/scripts:ro" \
      -v "$WORKSPACE/reports:/app/reports" -v "$WORKSPACE/.ci-data:/app/data" \
      -v "$WORKSPACE/.ci-logs:/app/logs" \
      -v "$WORKSPACE/.ci-fastf1-cache:/app/fastf1_cache" \
      -v "$WORKSPACE/.ci-f1bot-cache:/app/f1bot_cache" \
      -w /app "$APP_IMAGE" pytest ${live_args[@]+"${live_args[@]}"} --test-order-seed=20261005 --cov=app --cov-branch \
        --cov-report=xml:/app/reports/coverage.xml --junitxml=/app/reports/pytest.xml
    # Older, non-VPS jobs still run their contracts as part of this stage.
    if [[ -n "${CI_SCOPE:-}" ]]; then exit 0; fi
    # No Docker socket is mounted: deployment and cleanup use fake CLI fixtures.
    docker run --rm --name "f1hub-ci-contracts-$BUILD_NUMBER" --memory=128m --cpus=0.5 \
      --user "$ci_user" -e HOME=/tmp \
      -v "$WORKSPACE/deploy/jenkins:/ci:ro" -w /ci "$APP_IMAGE" sh -ec '
        python test_network.py
        python test_deploy.py
        python test_runtime_deploy.py
        python test_cleanup.py
        python test_notify.py
      '
    ;;
  playwright)
    # A backend-only change also ships the frontend. Test the exact bundle from
    # APP_IMAGE, even when the separate frontend unit-test stage was skipped.
    pw_version=$(sed -nE 's/^[[:space:]]*"@playwright\/test":[[:space:]]*"([0-9]+\.[0-9]+\.[0-9]+)",?$/\1/p' front/package.json)
    [[ "$pw_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
    browser_image="mcr.microsoft.com/playwright:v$pw_version-noble"
    test -f scripts/qa_web.py
    test -f front/playwright.config.mjs
    test ! -e reports/playwright.xml
    mkdir -p reports
    runner="$WORKSPACE/front"
    if [[ ! -f "$runner/node_modules/@playwright/test/cli.js" ]]; then
      runner="$WORKSPACE/.tmp/ci-playwright"
      mkdir -p "$runner"
      cp front/package{,-lock}.json front/playwright.config.mjs "$runner/"
      cp -R front/e2e "$runner/"
      docker run --rm --name "f1hub-ci-pw-deps-$BUILD_NUMBER" --memory=512m --cpus=1 \
        --user "$ci_user" -e HOME=/tmp -v "$runner:/work" -w /work "$browser_image" \
        npm ci --ignore-scripts --no-audit --no-fund
    fi
    start_test_postgres none
    server="f1hub-ci-pw-api-$BUILD_NUMBER"
    browser="f1hub-ci-pw-browser-$BUILD_NUMBER"
    cleanup_playwright() {
      docker rm -f "$browser" "$server" >/dev/null 2>&1 || true
      cleanup_test_postgres
    }
    trap cleanup_playwright EXIT
    docker run -d --name "$server" --network "container:$pg_name" --memory=512m --cpus=1 \
      --user "$ci_user" -e HOME=/tmp \
      --tmpfs /app/f1bot_cache:rw,mode=1777,size=16m --tmpfs /app/fastf1_cache:rw,mode=1777,size=16m \
      -v "$WORKSPACE/scripts/qa_web.py:/app/scripts/qa_web.py:ro" \
      -v "$WORKSPACE/reports:/reports:ro" \
      "$APP_IMAGE" python /app/scripts/qa_web.py --candidate >/dev/null
    ready=no
    for attempt in $(seq 1 45); do
      if docker exec "$server" python -c \
        'import json,urllib.request; assert json.load(urllib.request.urlopen("http://127.0.0.1:4189/health",timeout=3))["database"]=="ready"' \
        >/dev/null 2>&1; then ready=yes; break; fi
      [[ "$(docker inspect -f '{{.State.Running}}' "$server")" == true ]] || break
      sleep 2
    done
    if [[ "$ready" != yes ]]; then docker logs --tail=80 "$server"; exit 1; fi
    docker run --rm --init --name "$browser" --network "container:$pg_name" \
      --memory=1024m --cpus=1 --shm-size=256m --user "$ci_user" \
      -e HOME=/tmp -e CI=1 -e PLAYWRIGHT_JENKINS=1 \
      -v "$runner:/work:ro" -v "$WORKSPACE/reports:/reports" -w /work \
      "$browser_image" node node_modules/@playwright/test/cli.js test --project=chromium --project=webkit
    test -s reports/playwright/index.html
    test -s reports/playwright.xml
    docker exec "$server" python -c '
from xml.etree import ElementTree as ET
cases = list(ET.parse("/reports/playwright.xml").iter("testcase"))
if not cases or any(c.find(tag) is not None for c in cases for tag in ("skipped", "failure", "error")):
    raise SystemExit("Playwright requires a nonempty report without skipped or failed tests")
for project in ("chromium", "webkit"):
    if not any(c.get("name", "").startswith("[" + project + "]") for c in cases):
        raise SystemExit("Missing Playwright project: " + project)'
    ;;
  smoke)
    name="f1hub-ci-smoke-$BUILD_NUMBER"
    start_test_postgres none
    trap 'docker rm -f "$name" >/dev/null 2>&1 || true; cleanup_test_postgres' EXIT
    smoke_env=(--network "container:$pg_name" -e BOT_TOKEN=123456:TEST -e REDIS_URL=
      -e APP_ENV=test -e TT_DATABASE=postgres -e TT_POSTGRES_URL="$test_url"
      -e DATABASE_AUTO_MIGRATE=false)
    # Bootstrap a fresh schema from the candidate's migrations and seed data.
    docker run --rm --name "f1hub-ci-schema-$BUILD_NUMBER" --memory=384m --cpus=1 \
      "${smoke_env[@]}" "$APP_IMAGE" python -m app.migrate --init
    docker run -d --name "$name" --memory=512m --cpus=1 \
      "${smoke_env[@]}" "$APP_IMAGE" >/dev/null
    for attempt in $(seq 1 45); do
      if docker exec "$name" python -c \
        'import json,urllib.request; d=json.load(urllib.request.urlopen("http://127.0.0.1:8000/health",timeout=3)); assert d["status"]=="ok" and d["database"]=="ready"' \
        >/dev/null 2>&1; then exit 0; fi
      sleep 2
    done
    docker logs --tail=100 "$name"
    exit 1
    ;;
  publish)
    # Stdout carries only immutable metadata to the separate release node.
    revision=$(git rev-parse HEAD)
    current=$(git ls-remote origin refs/heads/main | cut -f1)
    [[ -n "$current" ]] || exit 1
    if [[ "$current" != "$revision" ]]; then echo superseded; exit 0; fi
    repository=$(cat "$CI_SCRIPTS/repository")
    if [[ "$repository" == 127.0.0.1:5108/f1hub ]]; then
      [[ "${F1HUB_ROOTLESS:-0}" == 1 ]] || exit 1
      # Single VPS. Keep registry data only until this build's release finishes.
      docker run -d --rm --name "f1hub-ci-registry-$BUILD_NUMBER" \
        -p 127.0.0.1:5108:5000 --memory=128m --cpus=0.25 \
        registry@sha256:66d78699d82f4e3d727920a71d4eea2fca96629a9179a92e3e5374c93283fdf5 >&2
      for try in {1..15}; do
        if curl -fs --max-time 2 http://127.0.0.1:5108/v2/ >/dev/null; then break; fi
        sleep 1
      done
    fi
    image_id=$(docker image inspect "$APP_IMAGE" --format '{{.Id}}')
    ref="$repository:$revision"
    docker tag "$image_id" "$ref"
    trap 'docker image rm "$ref" >/dev/null 2>&1 || true' EXIT
    docker push "$ref" >&2
    digest=$(docker image inspect "$ref" --format '{{range .RepoDigests}}{{println .}}{{end}}' |
      awk -F@ -v repo="$repository" '$1 == repo {print $2; exit}')
    [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || exit 1
    printf '%s %s %s\n' "$revision" "$digest" "$image_id"
    ;;
  receive)
    # Forced SSH command or local socket. Never accept a command or repository URL.
    read -r revision digest image_id
    [[ "$revision" =~ ^[0-9a-f]{40}$ && "$digest" =~ ^sha256:[0-9a-f]{64}$ && "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
    exec 9>"$WORKSPACE/release.lock"
    flock -n 9
    mkdir -p reports
    export DEPLOY_REPORT="$WORKSPACE/reports/deployment.json"
    umask 077
    printf '{"status":"failed"}\n' > "$DEPLOY_REPORT"
    exec 3>&1
    exec >"$WORKSPACE/release.log" 2>&1
    trap 'cat "$DEPLOY_REPORT" >&3' EXIT
    # Keep a bare history for runtime comparisons, never check out repository code.
    git init --bare -q "$WORKSPACE/history.git"
    export GIT_DIR="$WORKSPACE/history.git"
    git fetch --quiet --filter=blob:none --no-tags https://github.com/HowardSTAR/FormulaOneBot.git refs/heads/main
    if [[ "$(git rev-parse FETCH_HEAD)" != "$revision" ]]; then
      printf '{"status":"superseded"}\n' > "$DEPLOY_REPORT"
      exit 0
    fi
    export RELEASE_COMMIT="$revision"
    repository=$(cat "$CI_SCRIPTS/repository")
    export APP_IMAGE="$repository@$digest"
    docker pull "$APP_IMAGE"
    [[ "$(docker image inspect "$APP_IMAGE" --format '{{.Id}}')" == "$image_id" ]] || exit 1
    [[ "$(docker image inspect "$APP_IMAGE" --format '{{index .Config.Labels "version"}}')" == "${revision:0:12}" ]] || exit 1
    latest=$(git ls-remote https://github.com/HowardSTAR/FormulaOneBot.git refs/heads/main | cut -f1)
    [[ -n "$latest" ]] || exit 1
    if [[ "$latest" != "$revision" ]]; then
      printf '{"status":"superseded"}\n' > "$DEPLOY_REPORT"
      exit 0
    fi
    bash "$CI_SCRIPTS/run-ci.sh" deploy
    ;;
  deploy)
    # Proxy/docs/CI-only commits do not require replacing healthy app processes.
    # Unknown versions always fall through to the full verified deployment.
    current_version=$(docker inspect formulaonebot-web-1 --format '{{index .Config.Labels "version"}}' 2>/dev/null || true)
    runtime_health=$(docker inspect formulaonebot-web-1 formulaonebot-web-new-1 formulaonebot-bot-1 formulaonebot-worker-1 --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>/dev/null || true)
    if [[ "$runtime_health" == $'healthy\nhealthy\nhealthy\nhealthy' ]] &&
       [[ "$current_version" =~ ^[0-9a-f]{12}$ ]] &&
       git cat-file -e "$current_version^{commit}" 2>/dev/null &&
       git diff --quiet "$current_version" "${RELEASE_COMMIT:-HEAD}" -- \
         Dockerfile .dockerignore requirements.txt app app-assets.zip front race-game legacy \
         run_web.py entrypoint_web.sh scripts/pack_assets.py scripts/check-front-budget.mjs \
         scripts/install_prediction_deadline_ui.py deploy/vps/jenkins/broadcast_worker.py \
         THIRD_PARTY_NOTICES.md ASSET_LICENSES.md docker-compose-build.yml docker-compose.yml; then
      docker exec formulaonebot-nginx-1 nginx -t
      docker exec formulaonebot-nginx-1 nginx -s reload
      echo 'Runtime files are unchanged; keeping healthy application containers.'
      # The release daemon pulled this CI-only candidate to verify its digest.
      # It will never be promoted. Leave protected or unverifiable images alone.
      if [[ "${APP_IMAGE:-}" =~ ^127\.0\.0\.1:5108/f1hub@sha256:[0-9a-f]{64}$ ]] &&
         unused=$(docker image inspect "$APP_IMAGE" --format '{{.Id}}') &&
         current=$(docker image inspect formulaonebot-app:latest --format '{{.Id}}') &&
         rollback=$(docker image inspect formulaonebot-rollback:previous --format '{{.Id}}') &&
         [[ -n "$unused" && -n "$current" && -n "$rollback" && "$unused" != "$current" && "$unused" != "$rollback" ]]; then
        docker image rm "$APP_IMAGE" || echo 'Unused candidate retained for later cleanup.' >&2
      fi
      printf '{"status":"unchanged"}\n' > reports/deployment.json
      exit 0
    fi
    DEPLOY_REPORT="$WORKSPACE/reports/deployment.json" sh "$CI_SCRIPTS/deploy-verified.sh"
    ;;
  notify)
    docker run --rm --memory=128m --cpus=0.25 \
      ${network_args[@]+"${network_args[@]}"} \
      -e TELEGRAM_BOT_TOKEN -e TELEGRAM_CHAT_ID -e CI_RESULT -e CI_DURATION \
      -e BUILD_NUMBER -e BUILD_URL \
      -v "$CI_SCRIPTS/notify.py:/notify.py:ro" \
      -v "$WORKSPACE/reports:/reports:ro" python:3.11-alpine python /notify.py
    ;;
  cleanup)
    for part in front python contracts smoke schema pw-deps pw-api pw-browser; do
      docker rm -f "f1hub-ci-$part-$BUILD_NUMBER" >/dev/null 2>&1 || true
    done
    docker rm -f --volumes "f1hub-ci-pg-$BUILD_NUMBER" >/dev/null 2>&1 || true
    # Explicit removal must include the registry's anonymous /var/lib/registry
    # volume. Limit this to the disposable registry for the current build.
    docker rm -f --volumes "f1hub-ci-registry-$BUILD_NUMBER" >/dev/null 2>&1 || true
    if [[ "${CI_SCOPE:-}" == ci || "${CI_SCOPE:-}" == web-tests ]]; then exit 0; fi
    docker image rm "$APP_IMAGE" >/dev/null 2>&1 || true
    bash "$CI_SCRIPTS/cleanup-images.sh"
    docker buildx prune --builder f1hub-ci --all --force --max-used-space 1500MB --reserved-space 256MB >/dev/null 2>&1 || true
    ;;
  *) echo 'Unknown CI stage' >&2; exit 2 ;;
esac
