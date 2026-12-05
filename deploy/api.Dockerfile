FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY deploy/requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=arena_build_ca \
    if [ -s /run/secrets/arena_build_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/arena_build_ca > /tmp/build-ca.pem; \
        export PIP_CERT=/tmp/build-ca.pem; \
    fi; \
    pip install --disable-pip-version-check --no-cache-dir --require-hashes -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt /tmp/build-ca.pem
COPY --chown=10001:10001 arena arena
COPY --chown=10001:10001 sql sql
USER 10001:10001
CMD ["python","-m","uvicorn","arena.api:app","--host","0.0.0.0","--port","8080","--no-proxy-headers"]
