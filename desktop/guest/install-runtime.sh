#!/bin/sh
# Used only when building the distribution from trusted release dependencies.
set -eu
export DEBIAN_FRONTEND=noninteractive
# Prevent Debian maintainer scripts from starting daemons during the image build.
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
chmod 755 /usr/sbin/policy-rc.d
apt-get update
apt-get install -y --no-install-recommends ca-certificates python3 python3-venv postgresql-17 \
    docker.io docker-cli tini systemd systemd-sysv passwd /tmp/arena-deps/runsc.deb
rm -f /usr/sbin/policy-rc.d
rm -rf /var/lib/apt/lists/*
getent group docker >/dev/null || groupadd --system docker
useradd --system --no-create-home --user-group arena
useradd --system --no-create-home --user-group arena-worker
install -d /etc/docker /opt/ai-arena/runtime
printf "%s\n" "listen_addresses = ''" >> /etc/postgresql/17/main/postgresql.conf
printf '%s\n' manual > /etc/postgresql/17/main/start.conf
ln -sf /usr/bin/tini /usr/local/bin/docker-init
systemctl --root=/ disable docker.service docker.socket containerd.service postgresql.service
install -m 0644 /opt/ai-arena/desktop/guest/wsl.conf /etc/wsl.conf
install -m 0644 /opt/ai-arena/desktop/guest/daemon.json /etc/docker/daemon.json
python3 -m venv /opt/ai-arena/.venv
/opt/ai-arena/.venv/bin/pip install --require-hashes --no-cache-dir --no-index --find-links /tmp/arena-deps/wheels \
    -r /opt/ai-arena/runtime/requirements.txt
chmod -R a+rX /opt/ai-arena
dpkg-query -W > /opt/ai-arena/runtime/debian-packages.txt
