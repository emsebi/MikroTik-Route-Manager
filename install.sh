#!/bin/bash
# EMS Route Manager host installer; supports Docker Engine and Compose v2 on Debian/Ubuntu.
set -Eeuo pipefail
umask 077
ROOT="${EMS_INSTALL_DIR:-/opt/ems-route-manager}"
REPO=https://github.com/emsebi/MikroTik-Route-Manager.git
PROJECT=ems-route-manager
as_root(){ if [[ $(id -u) == 0 ]]; then "$@"; else command -v sudo >/dev/null || { echo 'Run as root or install sudo.' >&2; exit 1; }; sudo "$@"; fi; }
ensure_docker(){
  if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! command -v git >/dev/null; then
    command -v apt-get >/dev/null || { echo 'Automatic prerequisite installation supports Debian/Ubuntu; install Git, Docker and Compose v2 first.' >&2; exit 1; }
    as_root apt-get update
    if ! command -v git >/dev/null; then as_root apt-get install -y git; fi
    if ! command -v docker >/dev/null; then as_root apt-get install -y docker.io; fi
    if ! docker compose version >/dev/null 2>&1; then
      for package in docker-compose-v2 docker-compose-plugin docker-compose; do
        if apt-cache show "$package" 2>/dev/null | grep -Eq '^Version: (2:)?2\.'; then
          as_root apt-get install -y "$package"
          break
        fi
      done
    fi
  fi
  docker compose version >/dev/null 2>&1 || { echo 'Compose v2 is required. Install it from the official Docker instructions and rerun.' >&2; exit 1; }
  if ! docker info >/dev/null 2>&1 && command -v systemctl >/dev/null; then as_root systemctl enable --now docker || true; fi
  docker info >/dev/null 2>&1 || { echo 'Docker unavailable; run with sudo or use an authorized Docker account.' >&2; exit 1; }
}
require_tools() { ensure_docker; }
ensure_checkout() {
  if [[ ! -d "$ROOT/.git" ]]; then
    if [[ -e "$ROOT" ]]; then echo "Existing directory is not a Git checkout: $ROOT"; exit 1; fi
    git clone "$REPO" "$ROOT"
  fi
  cd "$ROOT"
  [[ "$(git remote get-url origin)" == "$REPO" ]] || { echo 'Unexpected Git origin'; exit 1; }
  if docker container inspect mikrotik-route-manager >/dev/null 2>&1; then
    local actual_dir actual_project
    actual_dir="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' mikrotik-route-manager)"
    actual_project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' mikrotik-route-manager)"
    [[ -n "$actual_project" && "$actual_dir" == "$PWD" ]] || { echo "Existing container belongs to a different checkout/project. Use its original install directory; refusing to replace its data." >&2; exit 1; }
    PROJECT="$actual_project"
  fi
}
show_url() {
  local bind port
  bind=$(sed -n 's/^PANEL_BIND=//p' .env | tail -1)
  port=$(sed -n 's/^PANEL_PORT=//p' .env | tail -1)
  bind="${bind:-0.0.0.0}"
  port="${port:-8088}"
  if [[ "$bind" == 0.0.0.0 ]]; then
    echo "User panel: http://SERVER_IP:${port}/ (all IPv4 interfaces)"
    echo "Administration: http://SERVER_IP:${port}/admin"
    if command -v hostname >/dev/null; then
      for ip in $(hostname -I 2>/dev/null || true); do
        if [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
          echo "  User panel: http://${ip}:${port}/"
          echo "  Administration: http://${ip}:${port}/admin"
        fi
      done
    fi
  else
    echo "User panel: http://${bind}:${port}/"
    echo "Administration: http://${bind}:${port}/admin"
  fi
  echo 'Users: connect to VPN or HotSpot and open the User panel; no additional login.'
  echo 'First install: open Administration and create your admin password once.'
  echo 'Existing install: administration requires your saved account; users do not sign in again.'
  echo 'If using PANEL_PUBLIC_URL or a reverse proxy, update its upstream after a port change.'
}
port_busy() {
  local port="$1"
  if command -v ss >/dev/null && ss -H -ltn | awk -v p=":$port" '$4 ~ p"$" {f=1} END{exit !f}'; then return 0; fi
  docker ps --format '{{.Ports}}' | grep -Eq ":$port->"
}
choose_port() {
  local default="$1" current="${2:-}" value
  while true; do
    read -r -p "Web port [$default]: " value || return 1
    value="${value:-$default}"
    if [[ ! "$value" =~ ^[0-9]{1,5}$ ]] || ((10#$value < 1 || 10#$value > 65535)); then echo 'Invalid port' >&2; continue; fi
    value="$((10#$value))"
    if [[ "$value" != "$current" ]] && port_busy "$value"; then echo 'Port already in use; choose another.' >&2; continue; fi
    printf '%s\n' "$value"
    return
  done
}
change_port() {
  [[ -f "$ROOT/.env" ]] || { echo 'Install first.'; exit 1; }
  ensure_checkout
  local current port backup tmp
  current="$(sed -n 's/^PANEL_PORT=//p' .env | tail -1)"
  current="${current:-8088}"
  port="$(choose_port "$current" "$current")"
  [[ "$port" != "$current" ]] || { show_url; return; }
  backup="$(mktemp .env-backup.XXXXXX)"
  tmp="$(mktemp .env-port.XXXXXX)"
  cp .env "$backup"
  awk '!/^PANEL_PORT=/' .env >"$tmp"
  printf 'PANEL_PORT=%s\n' "$port" >>"$tmp"
  mv "$tmp" .env
  if ! PANEL_PORT="$port" docker compose -p "$PROJECT" up -d --no-deps route-manager; then
    mv "$backup" .env
    PANEL_PORT="$current" docker compose -p "$PROJECT" up -d --no-deps route-manager || true
    echo 'Port change failed; restored previous configuration.' >&2
    exit 1
  fi
  rm -f "$backup"
  show_url
}
build_app() {
  local log
  log="$(mktemp)"
  if docker compose -p "$PROJECT" build route-manager 2>&1 | tee "$log"; then
    rm -f "$log"
    return 0
  fi
  if grep -Eqi '403|429|denied|failed to resolve source metadata|failed to fetch|registry-1\.docker\.io|connection reset|unexpected EOF|TLS handshake timeout|i/o timeout|network is unreachable' "$log"; then
    echo 'Primary registry unavailable; trying Docker Official Images on Amazon ECR.'
    rm -f "$log"
    docker compose -p "$PROJECT" build --build-arg PYTHON_BASE=public.ecr.aws/docker/library/python:3.12-alpine route-manager
    return
  fi
  rm -f "$log"
  return 1
}
wait_panel() {
  local i
  for i in $(seq 1 30); do
    if docker compose -p "$PROJECT" exec -T route-manager python -c 'import urllib.request; r=urllib.request.urlopen("http://127.0.0.1:8080/healthz",timeout=2); assert r.status==200' >/dev/null 2>&1; then
      echo 'Panel health check: OK'
      return 0
    fi
    sleep 2
  done
  echo 'Panel did not become ready. Configuration and data were retained.' >&2
  docker compose -p "$PROJECT" ps >&2
  docker compose -p "$PROJECT" logs --tail 25 route-manager >&2
  return 1
}
install_app() {
  ensure_checkout
  if [[ -f .env ]]; then
    echo 'Existing configuration detected; using the update path without resetting data.'
    update_app
    return
  fi
  if [[ ! -f .env ]]; then
    if docker container inspect mikrotik-route-manager >/dev/null 2>&1; then echo 'Existing Route Manager container found. Do not replace it with a fresh installation.'; exit 1; fi
    local port
    port="$(choose_port 8088)"
    printf 'PANEL_BIND=0.0.0.0\nPANEL_PORT=%s\n' "$port" > .env
    echo 'Fresh installation: create the administrator password in the web panel.'
    echo 'Restrict the published port to trusted clients before starting the service.'
  fi
  build_app
  echo 'Open /login for administrator access. Existing accounts are preserved.'
  docker compose -p "$PROJECT" up -d --no-build
  wait_panel
  show_url
}
update_app() {
  [[ -f "$ROOT/.env" ]] || { echo 'Install first.'; exit 1; }
  ensure_checkout
  if ! git pull --ff-only origin main; then
    echo 'Git update failed. Existing data and local changes were preserved.' >&2
    git status --short >&2
    echo 'Review local tracked changes or branch divergence before retrying Update.' >&2
    return 1
  fi
  build_app
  docker compose -p "$PROJECT" up -d --no-build
  wait_panel
  show_url
}
reset_app() {
  docker exec -it mikrotik-route-manager ems-list reset
}
require_tools
printf '\nEMS Route Manager\n1. Install\n2. Update\n3. Reset administrator\n4. Show settings\n5. Change web port\n0. Exit\n'
read -r -p 'Select: ' action
case "$action" in
  1) install_app ;;
  2) update_app ;;
  3) reset_app ;;
  4) docker exec -it mikrotik-route-manager ems-list show ;;
  5) change_port ;;
  0) exit 0 ;;
  *) echo 'Invalid choice'; exit 1 ;;
esac
