"""Helm repository index version source."""


import httpx
import yaml
from acex.kubernetes.version_sources import LatestVersion
from acex.kubernetes.version_sources._shared import (
    TIMEOUT,
    InvalidVersion,
    parse_datetime,
)
from acex.kubernetes.version_sources._shared import version as parse_version


class HelmIndex:
    type = "helm_index"

    def latest(self, ref: dict[str, str], include_prereleases: bool, token: str | None = None) -> LatestVersion:
        repository_url = ref.get("repo_url")
        chart = ref.get("chart")
        if not repository_url or not chart:
            raise ValueError("Helm sources need source_ref.repo_url and source_ref.chart")
        response = httpx.get(f"{repository_url.rstrip('/')}/index.yaml", timeout=TIMEOUT)
        response.raise_for_status()
        index = yaml.safe_load(response.text) or {}
        entries = index.get("entries", {}).get(chart, [])
        candidates = []
        for entry in entries:
            value = entry.get("version")
            if not value:
                continue
            try:
                parsed = parse_version(value)
            except InvalidVersion:
                continue
            if parsed.is_prerelease and not include_prereleases:
                continue
            candidates.append((parsed, value, entry))
        if not candidates:
            raise ValueError(f"No eligible Helm chart releases found for {chart}")
        _, selected, entry = max(candidates, key=lambda item: item[0])
        return LatestVersion(
            version=selected,
            released_at=parse_datetime(entry.get("created")),
            eol_date=None,
            source_url=f"{repository_url.rstrip('/')}/index.yaml",
        )


__all__ = ["HelmIndex"]
