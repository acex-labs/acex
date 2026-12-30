FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# Same layout as the pyproject path dependencies (../client, ../devkit, ../ai) expect.
COPY devkit/ /deps/devkit/
COPY ai/ /deps/ai/
COPY client/ /deps/client/
COPY worker/pyproject.toml /deps/worker/pyproject.toml
COPY worker/README.md /deps/worker/README.md
COPY worker/src/ /deps/worker/src/

# Pinned versions of the third-party dependencies, written by scripts/lock-images.sh.
COPY worker/constraints.txt /deps/constraints.txt

# NEDs are not baked in: the worker downloads them from the API at startup and
# pip-installs them, so it needs a package index for their dependencies.
RUN pip install --no-cache-dir -c /deps/constraints.txt /deps/devkit /deps/ai /deps/client /deps/worker

# ACEX_BASE_URL, ACEX_CLIENT_ID and ACEX_CLIENT_SECRET are set by the deployment.
ENTRYPOINT ["acex-worker"]