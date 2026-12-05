#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -x .worker-venv/bin/python ]]; then
  printf '%s\n' '请先安装目标工作节点 Python 环境。'
  exit 2
fi
.worker-venv/bin/python -m arena.verify
