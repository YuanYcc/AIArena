#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$(realpath -m "$1")"
mkdir -p "$out/wheels"
: "${PYTHON:=python3}"
expected='538b496cb9e9d993a3d0a5c76055d8838494ecba0aa6e6dbeab3e6833f683f1c'
curl --fail --silent --show-error --location \
  'https://storage.googleapis.com/gvisor/releases/pool/20261130.0/binary-amd64/runsc.deb' \
  --output "$out/runsc.deb"
(cd "$out" && printf '%s  runsc.deb\n' "$expected" | sha256sum -c -)
"$PYTHON" -m pip download --require-hashes --only-binary=:all: --implementation cp \
  --python-version 3.13 --abi cp313 --platform manylinux_2_34_x86_64 \
  --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
  --dest "$out/wheels" -r deploy/requirements.txt
