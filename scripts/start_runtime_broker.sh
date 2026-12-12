#!/usr/bin/env bash
set -euo pipefail
base=${1:?installation directory}
name=${2:?panel name}-runtime
image=${3:?panel image}
install -d -m 700 "$base/broker"
env_file=${4:-$base/.env}
env_mount=()
if [[ "$env_file" == "$base/.env" ]]; then
  env_mount=(-v "$base/.env:/app/.env")
fi
test -r "$env_file"
if docker inspect "$name" >/dev/null 2>&1; then
  test "$(docker inspect -f '{{index .Config.Labels "3wg.broker"}}' "$name")" = "$base"
  docker rm -f "$name" >/dev/null
fi
docker run -d --name "$name" --label "3wg.broker=$base" --restart unless-stopped \
  --security-opt=no-new-privileges --cap-drop=ALL --memory=256m --pids-limit=96 \
  --log-opt max-size=5m --log-opt max-file=2 --env-file "$env_file" \
  -e PANEL_RUNTIME_BROKER=0 -v "$base/broker:/broker" "${env_mount[@]}" \
  -v /var/run/docker.sock:/var/run/docker.sock "$image" python runtime_broker.py >/dev/null
for attempt in {1..20}; do
  if docker exec "$name" python -c "import socket;s=socket.socket(socket.AF_UNIX);s.connect('/broker/runtime.sock');s.sendall(b'[]\\n');assert s.recv(64)" 2>/dev/null; then
    exit 0
  fi
  sleep 1
done
echo "VPN broker did not start" >&2
exit 1
