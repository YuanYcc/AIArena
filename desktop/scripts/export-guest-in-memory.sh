#!/usr/bin/env bash
# Alternative builder for Linux hosts whose Docker graph has limited disk space.
set -euo pipefail
context="$1"
image='debian:trixie-slim@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d'
tar -C "$context" -cf - . |
  docker run --rm -i --platform linux/amd64 --tmpfs /build:rw,exec,size=3g \
    --mount type=bind,source=/dev,target=/build/root/dev,readonly \
    --entrypoint /bin/sh "$image" -euc '
      mkdir -p /build/root /build/input
      tar -C /build/input -xf -
      tar --one-file-system --exclude=./build --exclude=./dev --exclude=./.dockerenv -C / -cf - . | tar -C /build/root -xf -
      cp /etc/resolv.conf /build/root/etc/resolv.conf
      install -d /build/root/opt/ai-arena/runtime /build/root/opt/ai-arena/web /build/root/tmp/arena-deps
      cp -a /build/input/arena /build/input/sql /build/input/desktop /build/root/opt/ai-arena/
      cp -a /build/input/web/dist /build/root/opt/ai-arena/web/
      cp /build/input/sandbox.tar.gz /build/root/opt/ai-arena/runtime/sandbox.tar.gz
      cp /build/input/deploy/requirements.txt /build/root/opt/ai-arena/runtime/requirements.txt
      cp -a /build/input/dependencies/. /build/root/tmp/arena-deps/
      chroot /build/root sh /opt/ai-arena/desktop/guest/install-runtime.sh >&2
      rm -rf /build/root/tmp/arena-deps
      truncate -s 0 /build/root/etc/machine-id /build/root/etc/resolv.conf
      tar --one-file-system --numeric-owner --exclude="./dev/*" -C /build/root -cf - .
    '
