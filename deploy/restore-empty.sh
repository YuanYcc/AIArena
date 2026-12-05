#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 1 ]]; then printf '%s\n' '用法：deploy/restore-empty.sh 已校验的备份路径'; exit 2; fi
file=$(realpath "$1")
cd "$(dirname "$0")/.."
if [[ ! -f "$file.sha256" ]]; then printf '%s\n' '需要备份旁的 .sha256 文件。'; exit 2; fi
(cd "$(dirname "$file")" && sha256sum -c -- "$(basename "$file").sha256")
if [[ -n "$(docker compose ps --status running --services api scheduler generation)" ]]; then
  printf '%s\n' '请先停止目标机的 API、调度与开发进程。'; exit 2
fi
docker compose up -d --wait db
tables=$(docker compose exec -T db psql -AtX -v ON_ERROR_STOP=1 -U arena -d arena \
  -c "SELECT count(*) FROM pg_tables WHERE schemaname='public';")
if [[ "$tables" != '0' ]]; then
  printf '%s\n' '目标库已有表。请使用 restore-verify.sh 或新的空数据卷。'; exit 2
fi
docker compose exec -T db pg_restore --exit-on-error --single-transaction \
  --no-owner --no-privileges -U arena -d arena < "$file"
docker compose run --rm --no-deps api python -m arena.cli reset-leases
printf '%s\n' '恢复完成。验明制品镜像 ID 后可启动控制面和工作节点。'
