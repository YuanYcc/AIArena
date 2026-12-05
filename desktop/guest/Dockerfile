FROM debian:trixie-slim@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d
ENV PYTHONDONTWRITEBYTECODE=1
COPY arena /opt/ai-arena/arena
COPY sql /opt/ai-arena/sql
COPY desktop /opt/ai-arena/desktop
COPY web/dist /opt/ai-arena/web/dist
COPY deploy/requirements.txt /opt/ai-arena/runtime/requirements.txt
COPY sandbox.tar.gz /opt/ai-arena/runtime/sandbox.tar.gz
RUN --mount=type=bind,source=dependencies,target=/tmp/arena-deps,rw \
    sh /opt/ai-arena/desktop/guest/install-runtime.sh
WORKDIR /opt/ai-arena
