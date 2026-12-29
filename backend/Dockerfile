FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# git: ConfigMaps can be synced from git repositories (acex.git_sync)
RUN apt-get update && apt-get install -y libpq-dev gcc git && rm -rf /var/lib/apt/lists/*

# Local dependencies
COPY devkit/ /deps/devkit/
COPY ai/ /deps/ai/
COPY client/ /deps/client/
COPY drivers/cisco-iosxe-cli/ /deps/cisco-iosxe-cli/
COPY drivers/cisco-ios-cli/ /deps/cisco-ios-cli/
COPY drivers/juniper-junos-cli/ /deps/juniper-junos-cli/
COPY drivers/fortinet-fortios-cli/ /deps/fortinet-fortios-cli/
COPY drivers/cisco-smb-cli/ /deps/cisco-smb-cli/
COPY drivers/waystream-ibos-cli/ /deps/waystream-ibos-cli/

# Backend source (installed with pip like the other local packages)
COPY backend/pyproject.toml /deps/backend/pyproject.toml
COPY backend/README.md /deps/backend/README.md
COPY backend/src/ /deps/backend/src/

# Release notes of the components that run as their own service. They are not installed
# here, so the backend serves their compiled files from this directory (Settings > What's new).
COPY cli/src/acex_cli/changelog.json /deps/backend/src/acex/changelog_components/acex-cli.json
COPY mcp/src/acex_mcp/changelog.json /deps/backend/src/acex/changelog_components/acex-mcp.json
COPY worker/src/acex_worker/changelog.json /deps/backend/src/acex/changelog_components/acex-worker.json
COPY agents/collection-agent/src/acex_collection_agent/changelog.json /deps/backend/src/acex/changelog_components/acex-collection-agent.json
COPY agents/telemetry-agent/src/acex_telemetry_agent/changelog.json /deps/backend/src/acex/changelog_components/acex-telemetry-agent.json
COPY agents/grafana-sync/src/acex_grafana_sync/changelog.json /deps/backend/src/acex/changelog_components/acex-grafana-sync.json

# Pinned versions of the third-party dependencies, written by scripts/lock-images.sh.
COPY backend/constraints.txt /deps/constraints.txt

# Replace local path dependencies with version requirements
RUN sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/cisco-iosxe-cli/pyproject.toml && \
    sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/cisco-ios-cli/pyproject.toml && \
    sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/juniper-junos-cli/pyproject.toml && \
    sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/fortinet-fortios-cli/pyproject.toml && \
    sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/cisco-smb-cli/pyproject.toml && \
    sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/waystream-ibos-cli/pyproject.toml && \
    sed -i 's|acex-devkit = .*|acex-devkit = ">=2"|' /deps/backend/pyproject.toml && \
    sed -i 's|acex-ai = .*|acex-ai = ">=0"|' /deps/backend/pyproject.toml && \
    pip install --no-cache-dir -c /deps/constraints.txt /deps/devkit /deps/ai /deps/client /deps/cisco-iosxe-cli /deps/cisco-ios-cli /deps/juniper-junos-cli /deps/fortinet-fortios-cli /deps/cisco-smb-cli /deps/waystream-ibos-cli /deps/backend[vault]


ARG BUILD_ID=""
ENV ACEX_BUILD_ID=$BUILD_ID
ARG BUILD_REF=""
ENV ACEX_BUILD_REF=$BUILD_REF


CMD ["python", "-m", "acex_api"]
