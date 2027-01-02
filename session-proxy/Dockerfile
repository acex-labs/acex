FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# Same layout as the pyproject path dependencies (../client, ../devkit) expect.
COPY devkit/ /deps/devkit/
COPY client/ /deps/client/
COPY session-proxy/pyproject.toml /deps/session-proxy/pyproject.toml
COPY session-proxy/README.md /deps/session-proxy/README.md
COPY session-proxy/src/ /deps/session-proxy/src/

# Pinned versions of the third-party dependencies, written by scripts/lock-images.sh.
COPY session-proxy/constraints.txt /deps/constraints.txt

RUN pip install --no-cache-dir -c /deps/constraints.txt /deps/devkit /deps/client /deps/session-proxy

# The proxy holds the logins of devices for the length of a session: it runs as nobody in particular.
RUN useradd --system --no-create-home --uid 10001 session-proxy
USER 10001

# The broker connects to this port over mutual TLS.
EXPOSE 8022

# ACEX_BASE_URL, ACEX_CLIENT_ID and ACEX_CLIENT_SECRET, and the ACEX_SESSION_PROXY_* settings (certificates, the host
# key, the broker's address), are set by the deployment. `acex-session-proxy host-key` makes the host key.
ENTRYPOINT ["acex-session-proxy"]
