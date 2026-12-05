#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$(realpath -m "${1:-desktop/out}")"
: "${GO:=go}"
: "${MAKENSIS:=makensis}"
test -s LICENSE
(
  cd "$out"
  sha256sum -c rootfs.tar.gz.sha256
  test -s debian-packages.txt
)
(
  cd desktop/launcher
  GOOS=windows GOARCH=amd64 CGO_ENABLED=0 "$GO" build -trimpath -buildvcs=false \
    -ldflags='-s -w -buildid= -H=windowsgui' -o "$out/AI-Arena-Desktop.exe" .
)
"$MAKENSIS" "-DOUT_DIR=$out" desktop/installer/windows.nsi
(cd "$out" && sha256sum AI-Arena-Desktop-Setup-x64.exe > AI-Arena-Desktop-Setup-x64.exe.sha256)
