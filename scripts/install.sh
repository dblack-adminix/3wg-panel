#!/usr/bin/env bash
set -euo pipefail

REPO_URL_DEFAULT="https://github.com/dblack-adminix/3wg-panel.git"
BRANCH_DEFAULT="dev"
INSTALL_DIR_DEFAULT="/opt/3wg-panel"
IMAGE_DEFAULT="3wg-panel:local"
CONTAINER_DEFAULT="3wg-panel"
PANEL_EDITION="${PANEL_EDITION:-core}"
case "$PANEL_EDITION" in
  core) ;;
  easy)
    INSTALL_DIR_DEFAULT="/opt/3wg-easy-core"
    IMAGE_DEFAULT="3wg-easy-core:local"
    CONTAINER_DEFAULT="3wg-easy-core"
    ;;
  *) printf 'Unknown PANEL_EDITION\n' >&2; exit 1 ;;
esac
export VITE_PANEL_EDITION="$PANEL_EDITION"
BIND_HOST_DEFAULT="127.0.0.1"
BIND_PORT_DEFAULT="18080"

say() { printf '\n\033[1;32m%s\033[0m\n' "$*"; }
warn() { printf '\n\033[1;33m%s\033[0m\n' "$*"; }
fail() { printf '\n\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "Не найдено: $1. Установите $1 и запустите скрипт снова."; }
apt_run() { DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get "$@"; }
run_timeout() {
  local seconds="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$seconds" "$@"
  else
    "$@"
  fi
}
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
  say "Installing Node.js 22.x"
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
  warn "Node.js $(node --version 2>/dev/null || echo 'не найден') не подходит. Нужен Node.js >=20.19.0 или >=22.12.0."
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
  python3 -m py_compile app/app.py app/api_keys_store.py app/client_routes.py app/bypass_sources.py scripts/apply_api_patch.py scripts/apply_dashboard_model_patch.py scripts/update_runner.py scripts/host_network.py scripts/reload_update_runner.py
}
prepare_existing_worktree() {
  local app_status tracked_status app_backup
  app_status="$(git status --porcelain -- app/app.py || true)"
  if [ -n "$app_status" ]; then
    mkdir -p backups/install
    app_backup="backups/install/app.py.local.$(date +%F_%H-%M-%S).backup"
    warn "app/app.py содержит локальные generated-изменения. Сохраняю копию и возвращаю tracked-версию перед git pull."
    cp app/app.py "$app_backup"
    git restore app/app.py
    printf 'Source backup: %s\n' "$INSTALL_DIR/$app_backup"
  fi
  tracked_status="$(git status --porcelain --untracked-files=no)"
  if [ -n "$tracked_status" ]; then
    printf '%s\n' "$tracked_status" >&2
    fail "Есть локальные изменения в tracked-файлах. Installer не будет их перетирать автоматически."
  fi
}
ask() {
  local prompt="$1" default="${2:-}" value
  if [ -n "$default" ]; then
    read -r -p "$prompt [$default]: " value
    printf '%s' "${value:-$default}"
  else
    read -r -p "$prompt: " value
    printf '%s' "$value"
  fi
}
is_bad_public_host() {
  local host="${1:-}"
  case "$host" in
    ""|localhost|localhost.*|debian|debian.*|*.local|*.localdomain|127.*|0.0.0.0|::1)
      return 0
      ;;
    *"://"*|*/*|*" "*|*$'\t'*)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}
detect_public_host_default() {
  local host
  host="$(hostname -f 2>/dev/null || hostname 2>/dev/null || true)"
  host="${host%%[[:space:]]*}"
  if is_bad_public_host "$host"; then
    printf ''
  else
    printf '%s' "$host"
  fi
}
ask_public_host() {
  local prompt="$1" default="${2:-}" value
  while true; do
    value="$(ask "$prompt" "$default")"
    if ! is_bad_public_host "$value"; then
      printf '%s' "$value"
      return 0
    fi
    warn "Введите реальный публичный домен или IP без https:// и без пути. Не используйте localhost/debian.debian."
    default=""
  done
}
ask_secret() {
  local prompt="$1" default="${2:-}" value
  if [ -n "$default" ]; then
    read -r -s -p "$prompt [auto]: " value
    printf '\n' >&2
    printf '%s' "${value:-$default}"
  else
    read -r -s -p "$prompt: " value
    printf '\n' >&2
    printf '%s' "$value"
  fi
}
configured_or_ask() {
  local variable="$1" prompt="$2" default="${3:-}" value
  value="${!variable:-}"
  if [ -n "$value" ] || [ "${INSTALL_PRESET_MODE:-0}" = "1" ]; then
    printf '%s' "${value:-$default}"
  else
    ask "$prompt" "$default"
  fi
}
configured_secret_or_ask() {
  local variable="$1" prompt="$2" default="${3:-}" value
  value="${!variable:-}"
  if [ -n "$value" ] || [ "${INSTALL_PRESET_MODE:-0}" = "1" ]; then
    printf '%s' "${value:-$default}"
  else
    ask_secret "$prompt" "$default"
  fi
}
gen_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    python3 -c 'import secrets; print(secrets.token_hex(32))'
  fi
}
is_local_host() {
  case "${1:-}" in
    ""|localhost|127.*|0.0.0.0|::1)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}
docker_container_exists() {
  docker container inspect "$1" >/dev/null 2>&1
}
docker_udp_port() {
  docker port "$1" 2>/dev/null | awk '$1 ~ /\/udp$/ { port=$3; sub(/^.*:/, "", port); print port; exit }'
}
find_protocol_config_path() {
  local container="$1" protocol="$2"
  case "$protocol" in
    wireguard)
      docker exec "$container" sh -c 'for f in /opt/amnezia/wireguard/*.conf /etc/wireguard/*.conf /config/*.conf; do [ -f "$f" ] && printf "%s\n" "$f" && exit 0; done; exit 1' 2>/dev/null || true
      ;;
    amneziawg)
      docker exec "$container" sh -c 'for f in /opt/amnezia/awg/*.conf /opt/amnezia/amneziawg/*.conf /etc/wireguard/*.conf /config/*.conf; do [ -f "$f" ] && printf "%s\n" "$f" && exit 0; done; exit 1' 2>/dev/null || true
      ;;
  esac
}
config_interface_name() {
  local path="$1" name
  name="${path##*/}"
  printf '%s' "${name%.conf}"
}
config_listen_port() {
  local container="$1" path="$2"
  [ -n "$path" ] || return 0
  docker exec "$container" sh -c 'awk -F= "tolower(\$1) ~ /^[[:space:]]*listenport[[:space:]]*$/ { gsub(/[[:space:]]/, \"\", \$2); print \$2; exit }" "$1"' sh "$path" 2>/dev/null || true
}
config_network_cidr() {
  local container="$1" path="$2" address
  [ -n "$path" ] || return 0
  address="$(docker exec "$container" sh -c 'awk -F= "tolower(\$1) ~ /^[[:space:]]*address[[:space:]]*$/ { gsub(/[[:space:]]/, \"\", \$2); split(\$2, a, \",\"); print a[1]; exit }" "$1"' sh "$path" 2>/dev/null || true)"
  [ -n "$address" ] || return 0
  python3 - "$address" <<'PY' 2>/dev/null || true
import ipaddress
import sys

print(ipaddress.ip_interface(sys.argv[1]).network)
PY
}
detect_or_ask() {
  local label="$1" detected="$2" fallback="$3"
  if [ -n "$detected" ]; then
    printf 'Detected %s: %s\n' "$label" "$detected" >&2
    printf '%s' "$detected"
  else
    if [ "${INSTALL_PRESET_MODE:-0}" = "1" ]; then
      fail "Не удалось определить $label. Запустите обычный installer или проверьте VPN-контейнер."
    fi
    ask "$label" "$fallback"
  fi
}
detect_protocol_settings() {
  local title="$1" protocol="$2" container="$3" default_interface="$4" default_port="$5" default_config_path="$6" default_network="$7"
  local config_path interface port network

  docker_container_exists "$container" || fail "$title container '$container' не найден. Проверьте имя контейнера через docker ps."

  config_path="$(find_protocol_config_path "$container" "$protocol" | head -n 1)"
  interface=""
  [ -n "$config_path" ] && interface="$(config_interface_name "$config_path")"
  port="$(docker_udp_port "$container")"
  [ -n "$port" ] || port="$(config_listen_port "$container" "$config_path")"
  network="$(config_network_cidr "$container" "$config_path")"

  printf '\n%s detected settings\n' "$title" >&2
  DETECTED_INTERFACE="$(detect_or_ask "$title interface" "$interface" "$default_interface")"
  DETECTED_PORT="$(detect_or_ask "$title UDP port" "$port" "$default_port")"
  DETECTED_CONFIG_PATH="$(detect_or_ask "$title config path inside container" "$config_path" "$default_config_path")"
  DETECTED_NETWORK="$(detect_or_ask "$title network CIDR" "$network" "$default_network")"
}
setup_caddy_proxy() {
  local domain="$1" upstream_host="$2" upstream_port="$3"
  local caddyfile="/etc/caddy/Caddyfile"

  if is_local_host "$domain"; then
    warn "Caddy не настроен: публичный домен не задан."
    return 0
  fi

  if ! command -v caddy >/dev/null 2>&1; then
    if command -v apt-get >/dev/null 2>&1; then
      say "Installing Caddy"
      apt_run update
      apt_run install -y caddy
    else
      warn "Caddy не найден, а apt-get недоступен. Настройте reverse proxy вручную."
      return 0
    fi
  fi

  mkdir -p /etc/caddy
  touch "$caddyfile"
  cp "$caddyfile" "$caddyfile.3wg-backup.$(date +%F_%H-%M-%S)"

  python3 - "$caddyfile" "$domain" "$upstream_host:$upstream_port" <<'PY'
from pathlib import Path
import sys

caddyfile = Path(sys.argv[1])
domain = sys.argv[2]
upstream = sys.argv[3]
global_start = "# 3wg-panel:global:start"
global_end = "# 3wg-panel:global:end"
global_block = f"{global_start}\n{{\n    servers {{\n        protocols h1 h2\n    }}\n}}\n{global_end}\n"
start = f"# 3wg-panel:{domain}:start"
end = f"# 3wg-panel:{domain}:end"
block = f"{start}\n{domain} {{\n    reverse_proxy {upstream}\n}}\n{end}\n"
text = caddyfile.read_text(encoding="utf-8")

if global_start in text and global_end in text:
    before, rest = text.split(global_start, 1)
    _, after = rest.split(global_end, 1)
    text = before.rstrip() + "\n\n" + global_block + after.lstrip("\n")
elif not text.lstrip().startswith("{"):
    text = global_block + ("\n" + text.lstrip("\n") if text.strip() else "")

if start in text and end in text:
    before, rest = text.split(start, 1)
    _, after = rest.split(end, 1)
    text = before.rstrip() + "\n\n" + block + after.lstrip("\n")
else:
    if text and not text.endswith("\n"):
        text += "\n"
    text = text.rstrip() + "\n\n" + block

caddyfile.write_text(text, encoding="utf-8")
PY

  caddy fmt --overwrite "$caddyfile" >/dev/null 2>&1 || true
  if ! run_timeout 15s caddy validate --config "$caddyfile" >/dev/null; then
    warn "Caddyfile не прошел проверку. Конфиг сохранен: $caddyfile"
    return 0
  fi
  if command -v systemctl >/dev/null 2>&1; then
    if ! run_timeout 25s systemctl enable --now caddy; then
      warn "systemctl enable/start caddy не завершился за 25 секунд. Проверьте: systemctl status caddy"
      return 0
    fi
    if ! run_timeout 25s systemctl reload caddy; then
      warn "systemctl reload caddy не завершился успешно. Пробую restart."
      if ! run_timeout 25s systemctl restart caddy; then
        warn "Caddy не удалось перезапустить автоматически. Проверьте: systemctl status caddy && journalctl -u caddy -n 80"
        return 0
      fi
    fi
  else
    run_timeout 25s caddy reload --config "$caddyfile" || warn "Caddyfile обновлен, но Caddy не удалось перезагрузить автоматически."
  fi
}

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  fail "Запустите installer от root: sudo bash scripts/install.sh"
fi

need_cmd git
need_cmd docker
need_cmd curl
need_cmd python3
ensure_node_runtime

say "3WG installer ($PANEL_EDITION)"
REPO_URL="$(configured_or_ask INSTALL_REPO_URL 'Git repository' "$REPO_URL_DEFAULT")"
BRANCH="$(configured_or_ask INSTALL_BRANCH 'Git branch/tag' "$BRANCH_DEFAULT")"
INSTALL_DIR="$(configured_or_ask INSTALL_TARGET_DIR 'Install directory' "$INSTALL_DIR_DEFAULT")"
IMAGE="$(configured_or_ask INSTALL_IMAGE 'Docker image name' "$IMAGE_DEFAULT")"
CONTAINER="$(configured_or_ask INSTALL_CONTAINER 'Docker container name' "$CONTAINER_DEFAULT")"
BIND_HOST="$(configured_or_ask INSTALL_BIND_HOST 'Bind host' "$BIND_HOST_DEFAULT")"
BIND_PORT="$(configured_or_ask INSTALL_BIND_PORT 'Bind port' "$BIND_PORT_DEFAULT")"

PUBLIC_HOST_DEFAULT="$(detect_public_host_default)"
PANEL_HOST="$(configured_or_ask INSTALL_PANEL_HOST 'Panel public host / domain' "$PUBLIC_HOST_DEFAULT")"
VPN_ENDPOINT_HOST="$(configured_or_ask INSTALL_VPN_ENDPOINT_HOST 'VPN endpoint host / domain' "$PANEL_HOST")"
is_bad_public_host "$PANEL_HOST" && fail "Некорректный Panel public host: $PANEL_HOST"
is_bad_public_host "$VPN_ENDPOINT_HOST" && fail "Некорректный VPN endpoint host: $VPN_ENDPOINT_HOST"
ENDPOINT_HOST="$VPN_ENDPOINT_HOST"
VPN_EGRESS_IP="$(configured_or_ask INSTALL_VPN_EGRESS_IP 'VPN egress/source IP, empty = system default' '')"
CADDY_DEFAULT="0"
if [ "$BIND_HOST" = "127.0.0.1" ] && ! is_local_host "$PANEL_HOST"; then
  CADDY_DEFAULT="1"
fi
SETUP_CADDY="$(configured_or_ask INSTALL_SETUP_CADDY 'Configure Caddy reverse proxy for this domain? 1=yes, 0=no' "$CADDY_DEFAULT")"
PANEL_USER="$(configured_or_ask INSTALL_PANEL_USER 'Panel admin username' 'admin')"
PANEL_PASSWORD="$(configured_secret_or_ask INSTALL_PANEL_PASSWORD 'Panel admin password, empty = auto-generate' "$(gen_secret | head -c 18)")"
SESSION_SECRET="$(gen_secret)"

PROVISION_PROTOCOLS="$(configured_or_ask INSTALL_PROVISION_PROTOCOLS 'Protocol containers: 1=auto create, 0=already installed' '0')"
if [ "$PROVISION_PROTOCOLS" = "1" ]; then
  WG_CONTAINER="$(configured_or_ask INSTALL_WG_CONTAINER 'WireGuard container name' 'wireguard-wg')"
  WG_PORT="$(configured_or_ask INSTALL_WG_PORT 'WireGuard UDP port' '51820')"
  WG_NETWORK="$(configured_or_ask INSTALL_WG_NETWORK 'WireGuard network CIDR' '10.49.0.0/24')"
  AWG_CONTAINER="$(configured_or_ask INSTALL_AWG_CONTAINER 'AmneziaWG container name' 'amnezia-awg2')"
  AWG_PORT="$(configured_or_ask INSTALL_AWG_PORT 'AmneziaWG UDP port' '443')"
  AWG_NETWORK="$(configured_or_ask INSTALL_AWG_NETWORK 'AmneziaWG network CIDR' '10.50.0.0/24')"
else
  WG_CONTAINER="$(configured_or_ask INSTALL_WG_CONTAINER 'WireGuard container name' 'amnezia-wireguard')"
  WG_PORT="51820"
  WG_NETWORK="10.8.1.0/24"
  AWG_CONTAINER="$(configured_or_ask INSTALL_AWG_CONTAINER 'AmneziaWG container name' 'amnezia-awg2')"
  AWG_PORT="42300"
  AWG_NETWORK="10.8.1.0/24"
fi
DNS_SERVERS="$(configured_or_ask INSTALL_DNS_SERVERS 'Client DNS servers' '1.1.1.1, 1.0.0.1')"
HIDE_EXISTING_PEERS="$(configured_or_ask INSTALL_HIDE_EXISTING_PEERS 'Hide peers not created by panel? 1=yes, 0=no' '1')"
METRICS_ENABLED="$(configured_or_ask INSTALL_METRICS_ENABLED 'Enable Prometheus /metrics? 1=yes, 0=no' '0')"
METRICS_REQUIRE_TOKEN="1"
METRICS_TOKEN=""
if [ "$METRICS_ENABLED" = "1" ]; then
  METRICS_TOKEN="$(configured_secret_or_ask INSTALL_METRICS_TOKEN 'Prometheus metrics token, empty = auto-generate' "$(gen_secret)")"
fi

say "Preparing source"
mkdir -p "$(dirname "$INSTALL_DIR")"
if [ -d "$INSTALL_DIR/.git" ]; then
  cd "$INSTALL_DIR"
  prepare_existing_worktree
  git -C "$INSTALL_DIR" fetch --all --tags
  git -C "$INSTALL_DIR" checkout "$BRANCH"
  git -C "$INSTALL_DIR" pull --ff-only
elif [ -e "$INSTALL_DIR" ]; then
  fail "$INSTALL_DIR уже существует, но это не git repository"
else
  git clone --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
mkdir -p data clients backups/source

if [ "$PROVISION_PROTOCOLS" = "1" ]; then
  say "Provisioning protocol containers"
  WG_CONTAINER="$WG_CONTAINER" \
  WG_PORT="$WG_PORT" \
  WG_NETWORK="$WG_NETWORK" \
  AWG_CONTAINER="$AWG_CONTAINER" \
  AWG_PORT="$AWG_PORT" \
  AWG_NETWORK="$AWG_NETWORK" \
  bash scripts/provision_protocols.sh
fi

say "Detecting protocol settings"
detect_protocol_settings "WireGuard" "wireguard" "$WG_CONTAINER" "wg0" "$WG_PORT" "/opt/amnezia/wireguard/wg0.conf" "$WG_NETWORK"
WG_INTERFACE="$DETECTED_INTERFACE"
WG_PORT="$DETECTED_PORT"
WG_CONFIG_PATH="$DETECTED_CONFIG_PATH"
WG_NETWORK="$DETECTED_NETWORK"

detect_protocol_settings "AmneziaWG" "amneziawg" "$AWG_CONTAINER" "awg0" "$AWG_PORT" "/opt/amnezia/awg/awg0.conf" "$AWG_NETWORK"
AWG_INTERFACE="$DETECTED_INTERFACE"
AWG_PORT="$DETECTED_PORT"
AWG_CONFIG_PATH="$DETECTED_CONFIG_PATH"
AWG_NETWORK="$DETECTED_NETWORK"

if [ -f .env ]; then
  cp .env "backups/source/.env.$(date +%F_%H-%M-%S).backup"
fi

cat > .env <<ENV
PANEL_EDITION=$PANEL_EDITION
PANEL_USER=$PANEL_USER
PANEL_PASSWORD=$PANEL_PASSWORD
PANEL_CONTAINER=$CONTAINER

PANEL_HOST=$PANEL_HOST
ENDPOINT_HOST=$ENDPOINT_HOST
VPN_ENDPOINT_HOST=$VPN_ENDPOINT_HOST
VPN_EGRESS_IP=$VPN_EGRESS_IP

WG_CONTAINER=$WG_CONTAINER
WG_INTERFACE=$WG_INTERFACE
WG_PORT=$WG_PORT
WG_CONFIG_PATH=$WG_CONFIG_PATH
WG_NETWORK=$WG_NETWORK

AWG_CONTAINER=$AWG_CONTAINER
AWG_INTERFACE=$AWG_INTERFACE
AWG_PORT=$AWG_PORT
AWG_CONFIG_PATH=$AWG_CONFIG_PATH
AWG_NETWORK=$AWG_NETWORK

DNS_SERVERS=$DNS_SERVERS
SESSION_SECRET=$SESSION_SECRET
HIDE_EXISTING_PEERS=$HIDE_EXISTING_PEERS

METRICS_ENABLED=$METRICS_ENABLED
METRICS_REQUIRE_TOKEN=$METRICS_REQUIRE_TOKEN
METRICS_TOKEN=$METRICS_TOKEN
ENV
chmod 600 .env

say "Applying backend API patches"
python3 scripts/apply_api_patch.py
python3 scripts/apply_dashboard_model_patch.py
check_python_sources

say "Building React frontend"
cd frontend
install_frontend_deps
verify_frontend_deps
build_frontend
cd "$INSTALL_DIR"

say "Building Docker image"
docker build -f app/Dockerfile -t "$IMAGE" .

say "Installing update runner"
if command -v systemctl >/dev/null 2>&1; then
  BASE="$INSTALL_DIR" bash scripts/install_update_runner.sh
  BASE="$INSTALL_DIR" bash scripts/install_migration_push_runner.sh
else
  warn "systemctl не найден, update/migration runners не установлены"
fi

say "Recreating container"
mkdir -p "$INSTALL_DIR/run"
bash "$INSTALL_DIR/scripts/start_runtime_broker.sh" "$INSTALL_DIR" "$CONTAINER" "$IMAGE"
remove_existing_container
mkdir -p "$INSTALL_DIR"/{data,clients,backups}
chmod 700 "$INSTALL_DIR"/{data,clients,backups}
docker run -d \
  --security-opt=no-new-privileges \
  --log-opt max-size=10m --log-opt max-file=3 \
  --memory=512m --memory-swap=768m --pids-limit=256 \
  --name "$CONTAINER" \
  --restart unless-stopped \
  --env-file "$INSTALL_DIR/.env" \
  -v "$INSTALL_DIR/.env:/app/.env:ro" \
  -p "$BIND_HOST:$BIND_PORT:18080" \
  -e PANEL_RUNTIME_BROKER=1 -v "$INSTALL_DIR/broker:/broker:ro" \
  -v "$INSTALL_DIR/data:/app/data" \
  -v "$INSTALL_DIR/clients:/app/clients" \
  -v "$INSTALL_DIR/backups:/app/backups" \
  -v "$INSTALL_DIR/run:/app/run" \
  "$IMAGE" >/dev/null

say "Health check"
for i in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS "http://$BIND_HOST:$BIND_PORT/health"; then
    printf '\n'
    break
  fi
  if [ "$i" = 10 ]; then
    docker logs --tail 80 "$CONTAINER" >&2 || true
    fail "Health check failed"
  fi
  sleep 2
done

PANEL_URL="http://$BIND_HOST:$BIND_PORT/"
if [ "$SETUP_CADDY" = "1" ]; then
  say "Configuring Caddy reverse proxy"
  setup_caddy_proxy "$PANEL_HOST" "$BIND_HOST" "$BIND_PORT"
  PANEL_URL="https://$PANEL_HOST/"
fi

cat <<DONE

3WG Core installed.
URL:      $PANEL_URL
Local:    http://$BIND_HOST:$BIND_PORT/
Panel host: $PANEL_HOST
VPN endpoint: $VPN_ENDPOINT_HOST
User:     $PANEL_USER
Password: $PANEL_PASSWORD
Path:     $INSTALL_DIR

Если домен не открывается, проверьте DNS A-запись на IP сервера и доступность портов 80/443.
DONE
