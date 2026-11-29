#!/bin/bash
# EMS Route Manager host installer; requires Docker Engine, Compose v2 and Git.
set -Eeuo pipefail
umask 077
ROOT="${EMS_INSTALL_DIR:-/opt/ems-route-manager}"
REPO=https://github.com/emsebi/MikroTik-Route-Manager.git
PROJECT=ems-route-manager
require_tools() {
  command -v git >/dev/null || { echo 'Install Git first.'; exit 1; }
  docker compose version >/dev/null || { echo 'Install Docker Engine and Compose v2 first.'; exit 1; }
  docker info >/dev/null || { echo 'Docker unavailable; use an authorized Docker account.'; exit 1; }
}
ensure_checkout() {
  if [[ ! -d "$ROOT/.git" ]]; then
    if [[ -e "$ROOT" ]]; then echo "Existing directory is not a Git checkout: $ROOT"; exit 1; fi
    git clone "$REPO" "$ROOT"
  fi
  cd "$ROOT"
  [[ "$(git remote get-url origin)" == "$REPO" ]] || { echo 'Unexpected Git origin'; exit 1; }
}
show_url() {
  local bind port
  bind=$(sed -n 's/^PANEL_BIND=//p' .env | tail -1)
  port=$(sed -n 's/^PANEL_PORT=//p' .env | tail -1)
  echo "Panel: http://${bind:-127.0.0.1}:${port:-8088}/"
  echo 'First opening: set the administrator password. Restrict access until setup is complete.'
}
install_app() {
  ensure_checkout
  if [[ ! -f .env ]]; then
    if docker container inspect mikrotik-route-manager >/dev/null 2>&1; then echo 'Existing Route Manager container found. Do not replace it with a fresh installation.'; exit 1; fi
    read -r -p 'Panel LAN IPv4 (default 127.0.0.1): ' bind
    bind="${bind:-127.0.0.1}"
    read -r -p 'Web port [8088]: ' port
    port="${port:-8088}"
    read -r -p 'MikroTik IP or DNS [192.168.88.1]: ' router
    router="${router:-192.168.88.1}"
    [[ "$bind" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ && "$bind" != 0.0.0.0 ]] || { echo 'Choose a specific LAN IPv4 or loopback.'; exit 1; }
    [[ "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || { echo 'Invalid port'; exit 1; }
    [[ "$router" =~ ^[a-zA-Z0-9.-]{1,253}$ ]] || { echo 'Invalid router host'; exit 1; }
    printf 'PANEL_BIND=%s\nPANEL_PORT=%s\nMIKROTIK_HOST=%s\n' "$bind" "$port" "$router" > .env
  fi
  docker compose -p "$PROJECT" up -d --build
  show_url
}
update_app() {
  [[ -f "$ROOT/.env" ]] || { echo 'Install first.'; exit 1; }
  ensure_checkout
  git pull --ff-only origin main
  docker compose -p "$PROJECT" up -d --build
  show_url
}
reset_app() {
  docker exec -it mikrotik-route-manager ems-list reset
}
require_tools
printf '\nEMS Route Manager\n1. Install\n2. Update\n3. Reset administrator\n4. Show settings\n0. Exit\n'
read -r -p 'Select: ' action
case "$action" in
  1) install_app ;;
  2) update_app ;;
  3) reset_app ;;
  4) docker exec -it mikrotik-route-manager ems-list show ;;
  0) exit 0 ;;
  *) echo 'Invalid choice'; exit 1 ;;
esac
