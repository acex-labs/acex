#!/bin/bash
# switch_deps.sh for backend
# Usage:
#   ./switch_deps.sh dev   # för lokal utveckling
#   ./switch_deps.sh prod  # för publicering

set -e



PYPROJECT="$(dirname "$0")/pyproject.toml"

# Välj rätt sed-flagga för macOS (BSD) eller Linux (GNU)
if sed --version >/dev/null 2>&1; then
    SED_INPLACE=(-i)
else
    SED_INPLACE=(-i '')
fi

if [[ "$1" == "dev" ]]; then
    echo "Byter till path-beroenden (lokal utveckling)"
    sed "${SED_INPLACE[@]}" 's|acex-devkit = ".*"|acex-devkit = { path = "../devkit", develop = true }|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-ai = ".*"|acex-ai = { path = "../ai", develop = true }|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-driver-cisco-iosxe-cli = ".*"|acex-driver-cisco-iosxe-cli = { path = "../drivers/cisco-iosxe-cli", develop = true }|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-driver-cisco-ios-cli = ".*"|acex-driver-cisco-ios-cli = { path = "../drivers/cisco-ios-cli", develop = true }|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-driver-juniper-junos-cli = ".*"|acex-driver-juniper-junos-cli = { path = "../drivers/juniper-junos-cli", develop = true }|' "$PYPROJECT"
elif [[ "$1" == "prod" ]]; then
    echo "Byter till versionsberoenden (för publicering)"

    # Läs major-version från varje beroendets egen pyproject.toml
    DEVKIT_MAJOR=$(grep '^version =' "$(dirname "$0")/../devkit/pyproject.toml" | head -1 | sed 's/.*"\(.*\)".*/\1/' | cut -d. -f1)
    # acex-ai is below 1.0, where a minor release may break: pin the minor version.
    AI_MINOR=$(grep '^version =' "$(dirname "$0")/../ai/pyproject.toml" | head -1 | sed 's/.*"\(.*\)".*/\1/' | cut -d. -f1,2)
    CISCO_IOSXE_MAJOR=$(grep '^version =' "$(dirname "$0")/../drivers/cisco-iosxe-cli/pyproject.toml" | head -1 | sed 's/.*"\(.*\)".*/\1/' | cut -d. -f1)
    CISCO_IOS_MAJOR=$(grep '^version =' "$(dirname "$0")/../drivers/cisco-ios-cli/pyproject.toml" | head -1 | sed 's/.*"\(.*\)".*/\1/' | cut -d. -f1)
    JUNIPER_JUNOS_MAJOR=$(grep '^version =' "$(dirname "$0")/../drivers/juniper-junos-cli/pyproject.toml" | head -1 | sed 's/.*"\(.*\)".*/\1/' | cut -d. -f1)

    sed "${SED_INPLACE[@]}" 's|acex-devkit = { path = "../devkit", develop = true }|acex-devkit = "^'$DEVKIT_MAJOR'"|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-ai = { path = "../ai", develop = true }|acex-ai = "^'$AI_MINOR'"|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-driver-cisco-iosxe-cli = { path = "../drivers/cisco-iosxe-cli", develop = true }|acex-driver-cisco-iosxe-cli = "^'$CISCO_IOSXE_MAJOR'"|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-driver-cisco-ios-cli = { path = "../drivers/cisco-ios-cli", develop = true }|acex-driver-cisco-ios-cli = "^'$CISCO_IOS_MAJOR'"|' "$PYPROJECT"
    sed "${SED_INPLACE[@]}" 's|acex-driver-juniper-junos-cli = { path = "../drivers/juniper-junos-cli", develop = true }|acex-driver-juniper-junos-cli = "^'$JUNIPER_JUNOS_MAJOR'"|' "$PYPROJECT"
else
    echo "Använd: $0 dev|prod"
    exit 1
fi
