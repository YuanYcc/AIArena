#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
dest=${1:-backups}
mkdir -p -- "$dest"
date_id=$(date -u +%Y%m%dT%H%M%S%NZ)
stage=$(mktemp -- "$dest/.arena-$date_id.XXXXXX")
trap 'rm -f -- "$stage"' EXIT
docker compose exec -T db pg_dump --no-owner --no-privileges -Fc -U arena arena > "$stage"
file="$dest/arena-$date_id.dump"
mv -- "$stage" "$file"
(cd "$dest" && sha256sum -- "$(basename -- "$file")" > "$(basename -- "$file").sha256")
printf '%s\n' "$file"
