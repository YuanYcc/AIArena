#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
case "${1:-32v-128gb}" in
  8v-staging) agent_concurrency=4 ;;
  32v-128gb|64v-256gb) agent_concurrency=15 ;;
  *) printf '%s\n' '用法：deploy/configure.sh [8v-staging|32v-128gb|64v-256gb]'; exit 2 ;;
esac
if [[ -e .env ]]; then
  printf '%s\n' '已有 .env，保留现有配置。'
  exit 0
fi
# 以排他模式创建，避免两次安装生成不同的数据库密码。
set -o noclobber
{
  printf 'ARENA_POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
  printf 'ARENA_SEED_KEY=%s\n' "$(openssl rand -hex 32)"
  cat <<'ENV'
ARENA_PUBLIC_SITE=http://localhost
ARENA_ADMIN_SITE=http://localhost:8090
ARENA_ADMIN_ORIGIN=http://localhost:8090
ARENA_TLS_EMAIL=ops@example.invalid
ARENA_HTTP_BIND=127.0.0.1
ENV
  printf 'ARENA_AGENT_CONCURRENCY=%s\n' "$agent_concurrency"
} > .env
printf '%s\n' '.env 已生成，可以配置域名并启动 Compose。'
