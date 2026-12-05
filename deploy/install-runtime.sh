#!/usr/bin/env bash
set -euo pipefail
if [[ $EUID -ne 0 ]]; then printf '%s\n' '请在目标机以 sudo 执行。'; exit 2; fi
. /etc/os-release
if [[ $ID != ubuntu || $VERSION_ID != 24.04 ]]; then
  printf '%s\n' '本安装脚本只支持 Ubuntu 24.04 LTS。'; exit 2
fi
export DEBIAN_FRONTEND=noninteractive
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  apt-get update
  apt-get install -y docker.io docker-compose-v2
fi
apt-get update
apt-get install -y ca-certificates curl gnupg openssl python3-venv
if ! command -v runsc >/dev/null; then
  install -d -m 0755 /etc/apt/keyrings
  key_temp=$(mktemp)
  trap 'rm -f -- "$key_temp"' EXIT
  curl --fail --silent --show-error --location https://gvisor.dev/archive.key --output "$key_temp"
  gpg --batch --yes --dearmor --output /etc/apt/keyrings/ai-arena-gvisor.gpg "$key_temp"
  chmod 0644 /etc/apt/keyrings/ai-arena-gvisor.gpg
  printf '%s\n' 'deb [signed-by=/etc/apt/keyrings/ai-arena-gvisor.gpg] https://storage.googleapis.com/gvisor/releases release main' \
    > /etc/apt/sources.list.d/ai-arena-gvisor.list
  apt-get update
  apt-get install -y runsc
fi
if ! docker info --format '{{json .Runtimes}}' | grep -q '"runsc"'; then
  if [[ -e /etc/docker/daemon.json ]]; then
    cp -a /etc/docker/daemon.json "/etc/docker/daemon.json.ai-arena.$(date -u +%Y%m%d%H%M%S)"
  fi
  runsc install -- --platform=systrap
  printf '%s\n' '已登记 runsc。请在允许停机时执行 sudo systemctl restart docker，再验收节点。'
else
  printf '%s\n' '当前 Docker 已登记 runsc。'
fi
