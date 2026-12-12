#!/usr/bin/env bash
set -euo pipefail

BASE="/srv/3wg-panel"
APP="$BASE/app/app.py"
FRONT="$BASE/frontend"
IMAGE="3wg-panel:local"
CONTAINER="3wg-panel"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
apt_run() { DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get "$@"; }
node_major() { node -p "Number(process.versions.node.split('.')[0])" 2>/dev/null || printf '0'; }
node_minor() { node -p "Number(process.versions.node.split('.')[1])" 2>/dev/null || printf '0'; }
node_version_ok() {
  local major minor
  major="$(node_major)"
  minor="$(node_minor)"
  { [ "$major" -eq 20 ] && [ "$minor" -ge 19 ]; } || { [ "$major" -eq 22 ] && [ "$minor" -ge 12 ]; } || [ "$major" -gt 22 ]
}
install_node_runtime() {
  command -v apt-get >/dev/null 2>&1 || fail "Node.js $(node --version 2>/dev/null || echo 'не найден') не подходит. Автоустановка доступна только на Debian/Ubuntu с apt-get."
  command -v curl >/dev/null 2>&1 || fail "Не найдено: curl. Установите curl и запустите deploy снова."
  printf '\n===== Installing Node.js 22.x =====\n'
  local setup_script
  setup_script="$(mktemp)"
  curl -fsSL https://deb.nodesource.com/setup_22.x -o "$setup_script"
  bash "$setup_script"
  rm -f "$setup_script"
  apt_run install -y nodejs
  hash -r
}
ensure_node_runtime() {
  if command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 && node_version_ok; then
    return 0
  fi
  printf 'Node.js %s не подходит. Нужен Node.js >=20.19.0 или >=22.12.0.\n' "$(node --version 2>/dev/null || echo 'не найден')" >&2
  install_node_runtime
  command -v node >/dev/null 2>&1 || fail "Node.js не установлен после bootstrap."
  command -v npm >/dev/null 2>&1 || fail "npm не установлен после bootstrap."
  node_version_ok || fail "После установки найден $(node --version), но нужна версия >=20.19.0 или >=22.12.0."
}
install_frontend_deps() {
  if [ -f package-lock.json ]; then
    npm ci
  else
    npm install
  fi
}
verify_frontend_deps() {
  local i
  for i in 1 2 3 4 5; do
    if node -e "require.resolve('react'); require.resolve('react-dom/client'); require.resolve('vite')" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  fail "Frontend dependencies are not ready after npm install"
}
build_frontend() {
  local i
  for i in 1 2 3; do
    if npm run build; then
      return 0
    fi
    printf 'Frontend build failed, retrying (%s/3)...\n' "$i" >&2
    verify_frontend_deps
    sleep 2
  done
  fail "Frontend build failed after retries"
}
remove_existing_container() {
  local i ids old_name
  docker update --restart=no "$CONTAINER" >/dev/null 2>&1 || true
  for i in 1 2 3 4 5 6 7 8 9 10; do
    ids="$(docker ps -aq --filter "name=^/${CONTAINER}$")"
    if [ -z "$ids" ]; then
      return 0
    fi
    docker update --restart=no $ids >/dev/null 2>&1 || true
    docker rm -f $ids >/dev/null 2>&1 || true
    sleep 1
  done
  ids="$(docker ps -aq --filter "name=^/${CONTAINER}$")"
  if [ -n "$ids" ]; then
    old_name="${CONTAINER}-old-$(date +%s)"
    docker rename "$CONTAINER" "$old_name" >/dev/null 2>&1 || true
    docker rm -f "$old_name" >/dev/null 2>&1 || true
  fi
  if docker ps -a --format '{{.Names}}' | grep -Fxq "$CONTAINER"; then
    fail "Container name is still busy: $CONTAINER"
  fi
}
check_python_sources() {
  python3 -m py_compile "$APP" "$BASE/app/api_keys_store.py" "$BASE/scripts/apply_api_patch.py" "$BASE/scripts/apply_dashboard_model_patch.py" "$BASE/scripts/update_runner.py"
}

printf '\n======================================================\n'
printf ' 3WG CORE DEV DEPLOY - REACT FRONTEND\n'
printf '======================================================\n'

cd "$BASE"
ensure_node_runtime

printf '\n===== Backend/API patches =====\n'
python3 "$BASE/scripts/apply_api_patch.py"
python3 "$BASE/scripts/apply_dashboard_model_patch.py"

printf '\n===== Backend syntax check =====\n'
check_python_sources

printf '\n===== Frontend build =====\n'
cd "$FRONT"
install_frontend_deps
verify_frontend_deps
build_frontend
cd "$BASE"

printf '\n===== Backup current source =====\n'
mkdir -p "$BASE/backups/source"
tar --exclude=frontend/node_modules -czf "$BASE/backups/source/3wg-panel-app.$(date +%F_%H-%M-%S).tgz" -C "$BASE" app scripts frontend docs monitoring docker-compose.yml VERSION

printf '\n===== Update runner =====\n'
if command -v systemctl >/dev/null 2>&1; then
  BASE="$BASE" bash "$BASE/scripts/install_update_runner.sh"
  BASE="$BASE" bash "$BASE/scripts/install_migration_push_runner.sh"
else
  printf 'systemctl not found, skipping update runner service\n'
fi

printf '\n===== Build Docker image =====\n'
docker build -f "$BASE/app/Dockerfile" -t "$IMAGE" "$BASE"

printf '\n===== Recreate 3WG Core container =====\n'
mkdir -p "$BASE/run"
bash "$BASE/scripts/start_runtime_broker.sh" "$BASE" "$CONTAINER" "$IMAGE"
remove_existing_container
docker run -d \
  --name "$CONTAINER" \
  --restart unless-stopped \
  --env-file "$BASE/.env" \
  -v "$BASE/.env:/app/.env:ro" \
  -p 127.0.0.1:18080:18080 \
  -e PANEL_RUNTIME_BROKER=1 -v "$BASE/broker:/broker:ro" \
  -v "$BASE/data:/app/data" \
  -v "$BASE/clients:/app/clients" \
  -v "$BASE/backups:/app/backups" \
  -v "$BASE/run:/app/run" \
  "$IMAGE"

printf '\n===== Health check =====\n'
for i in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS http://127.0.0.1:18080/health; then
    printf '\n'
    break
  fi
  if [ "$i" = 10 ]; then
    printf 'Health check failed after %s attempts\n' "$i" >&2
    docker logs --tail 80 "$CONTAINER" >&2 || true
    exit 1
  fi
  sleep 2
done

printf '\n===== React asset check =====\n'
curl -fsSI http://127.0.0.1:18080/logogrin.png | sed -n '1,8p'
curl -fsS http://127.0.0.1:18080/ | grep -q '<div id="root"></div>'
printf 'React index OK\n'

printf '\n===== Status =====\n'
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' | sed -n '1,5p'

printf '\nDONE\n'
