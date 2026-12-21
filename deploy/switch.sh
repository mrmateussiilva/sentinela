#!/usr/bin/env bash
set -Eeuo pipefail
cd /opt/sentinela
exec 9>/opt/sentinela/.deploy.lock
flock -n 9 || exit 1
image=${1:?Informe a imagem por digest}
[[ $image =~ ^ghcr.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]]
site=/etc/caddy/sentinela.caddy
domain=sentinela.finderbit.com.br
# Derive the active slot from the existing dedicated reverse proxy.
port=$(sed -nE 's/^[[:space:]]*reverse_proxy 127\.0\.0\.1:(8080|18081|18082)[[:space:]]*$/\1/p' "$site")
case "$port" in
  8080) old=$(docker compose ps -q sentinela); slot=blue; next=18081 ;;
  18081) old=sentinela-blue; slot=green; next=18082 ;;
  18082) old=sentinela-green; slot=blue; next=18081 ;;
  *) echo "Proxy ativo desconhecido"; exit 1 ;;
esac
test "$(docker inspect -f '{{.State.Running}}' "$old")" = true
volume=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Name}}{{end}}{{end}}' "$old")
test -n "$volume"
docker volume inspect "$volume" >/dev/null
candidate=sentinela-$slot
docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
if docker inspect "$candidate" >/dev/null 2>&1; then
  test "$(docker inspect -f '{{.State.Running}}' "$candidate")" = false
  docker rm "$candidate"
fi
backup=$(mktemp)
cp "$site" "$backup"
changed=0
activated=0
rollback() {
  docker exec "$candidate" rm -f /app/.active >/dev/null 2>&1 || true
  if (( activated )); then docker stop "$candidate" >/dev/null; fi
  if (( changed )); then
    docker start "$old" >/dev/null || return 1
    cp "$backup" "$site"
    systemctl reload caddy || return 1
  fi
  docker rm -f "$candidate" >/dev/null
}
trap 'rollback' ERR
trap 'rm -f "$backup"' EXIT
docker run -d --name "$candidate" --restart unless-stopped --env-file .env \
  -e SENTINELA_SLOT="$slot" -v "$volume:/app/data" -p "127.0.0.1:$next:8000" "$image"
probe() {
  local expected=$1
  shift
  for attempt in {1..30}; do
    if curl -fsS --max-time 2 "$@" | grep -Fq "$expected"; then return 0; fi
    sleep 1
  done
  return 1
}
probe "\"slot\":\"$slot\"" "http://127.0.0.1:$next/health"
changed=1
sed -i "s/127\.0\.0\.1:$port\b/127.0.0.1:$next/" "$site"
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl reload caddy
probe "\"slot\":\"$slot\"" --resolve "$domain:443:127.0.0.1" "https://$domain/health"
docker stop -t 45 "$old" >/dev/null
activated=1
docker exec "$candidate" touch /app/.active
probe '"scheduler":true' "http://127.0.0.1:$next/health"
trap - ERR
echo "Slot $slot ativo em $next"
