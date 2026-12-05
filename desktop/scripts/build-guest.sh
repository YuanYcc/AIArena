#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
output="$(realpath -m "${1:-desktop/out}")"
mkdir -p "$output"
stage="$(mktemp -d)"
image="ai-arena-desktop-rootfs:build"
cid=''
cleanup() {
  if [[ -n "$cid" ]]; then
    docker rm "$cid" >/dev/null
  fi
  rm -rf -- "$stage"
}
trap cleanup EXIT

if [[ ! -f web/dist/index.html ]]; then
  npm --prefix web ci
  npm --prefix web run build
fi
if [[ -n "${ARENA_RUNTIME_SANDBOX:-}" ]]; then
  cp "$ARENA_RUNTIME_SANDBOX" "$stage/sandbox.tar.gz"
else
  docker build --platform linux/amd64 -t arena-sandbox:24.04 -f sandbox/Dockerfile .
  docker save arena-sandbox:24.04 | gzip -n -1 > "$stage/sandbox.tar.gz"
fi
mkdir -p "$stage/desktop" "$stage/web" "$stage/deploy"
cp -a sql arena "$stage/"
cp -a web/dist "$stage/web/"
cp desktop/__init__.py "$stage/desktop/"
cp -a desktop/guest "$stage/desktop/"
cp deploy/requirements.txt "$stage/deploy/"
if [[ -n "${ARENA_RUNTIME_DEPS:-}" ]]; then
  cp -a "$ARENA_RUNTIME_DEPS" "$stage/dependencies"
else
  desktop/scripts/fetch-runtime-deps.sh "$stage/dependencies"
fi
find "$stage" -type d -name __pycache__ -prune -exec rm -rf '{}' +
if [[ "${ARENA_BUILD_IN_MEMORY:-0}" == 1 ]]; then
  desktop/scripts/export-guest-in-memory.sh "$stage" | gzip -n -1 > "$output/rootfs.tar.gz.part"
  tar -xOzf "$output/rootfs.tar.gz.part" ./opt/ai-arena/runtime/debian-packages.txt > "$output/debian-packages.txt"
else
  docker build --platform linux/amd64 -t "$image" -f "$stage/desktop/guest/Dockerfile" "$stage"
  cid="$(docker create "$image")"
  docker cp "$cid:/opt/ai-arena/runtime/debian-packages.txt" "$output/debian-packages.txt"
  docker export "$cid" | gzip -n -1 > "$output/rootfs.tar.gz.part"
fi
mv "$output/rootfs.tar.gz.part" "$output/rootfs.tar.gz"
(cd "$output" && sha256sum rootfs.tar.gz > rootfs.tar.gz.sha256)
