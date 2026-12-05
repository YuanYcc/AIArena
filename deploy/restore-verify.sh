#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 1 ]]; then printf '%s\n' '用法：deploy/restore-verify.sh 备份路径'; exit 2; fi
file=$(realpath "$1")
cd "$(dirname "$0")/.."
if [[ -f "$file.sha256" ]]; then
  (cd "$(dirname "$file")" && sha256sum -c -- "$(basename "$file").sha256")
fi
# 恢复到独立演练库。生产切换时从部署手册执行。
database="arena_verify_$(date -u +%Y%m%d%H%M%S)_$$"
docker compose exec -T db createdb -U arena "$database"
docker compose exec -T db pg_restore --exit-on-error --no-owner --no-privileges -U arena -d "$database" < "$file"
docker compose exec -T db psql -U arena -d "$database" -v ON_ERROR_STOP=1 -c 'SELECT (SELECT count(*) FROM result) AS results,(SELECT count(*) FROM score) AS ledger,(SELECT count(*) FROM audit) AS audit;'
printf '%s\n' "演练库 $database"
