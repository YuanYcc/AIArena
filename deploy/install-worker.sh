#!/usr/bin/env bash
set -euo pipefail
if [[ $EUID -ne 0 || $# -ne 2 || ! "$1" =~ ^(8v-staging|32v-128gb|64v-256gb)$ || ! -f "$2" ]]; then
  printf '%s\n' '用法：sudo deploy/install-worker.sh {8v-staging|32v-128gb|64v-256gb} 节点凭据环境文件'
  exit 2
fi
credentials=$(realpath "$2")
profile="$1"
cd "$(dirname "$0")/.."
if [[ "$PWD" != /opt/ai-arena ]]; then
  printf '%s\n' '请先将版本解包到 /opt/ai-arena。'
  exit 2
fi
if ! id arena-runner >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin arena-runner
fi
# 只在宿主工作进程使用 Docker 组。沙箱及容器不挂载 socket。
install -d -m 0700 /etc/ai-arena
tmp=$(mktemp -p /etc/ai-arena worker.XXXXXX)
trap 'rm -f -- "$tmp"' EXIT
cat "$credentials" > "$tmp"
printf '\n' >> "$tmp"
cat "deploy/profiles/$profile.env" >> "$tmp"
install -m 0600 "$tmp" /etc/ai-arena/worker.env
python3 -m venv .worker-venv
.worker-venv/bin/pip install --require-hashes -r deploy/requirements.txt
install -m 0644 deploy/arena-worker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now arena-worker
