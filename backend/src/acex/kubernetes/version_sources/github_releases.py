"""GitHub Releases version source."""

from acex.kubernetes.version_sources import LatestVersion
from acex.kubernetes.version_sources._shared import (
    InvalidVersion,
    get_json,
    parse_datetime,
)
from acex.kubernetes.version_sources._shared import version as parse_version


class GitHubReleases:
    type = "github_releases"

    def latest(self, ref: dict[str, str], include_prereleases: bool, token: str | None = None) -> LatestVersion:
        repository = ref.get("repo")
        if not repository:
            raise ValueError("GitHub release sources need source_ref.repo")
        headers = {"Accept": "application/vnd.github+json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        releases = get_json(f"https://api.github.com/repos/{repository}/releases", headers=headers)
        prefix = ref.get("tag_prefix", "")
        candidates = []
        for release in releases:
            if release.get("draft") or (release.get("prerelease") and not include_prereleases):
                continue
            tag = release.get("tag_name", "")
            candidate = tag[len(prefix) :] if prefix and tag.startswith(prefix) else tag
            try:
                parsed = parse_version(candidate)
            except InvalidVersion:
                continue
            if parsed.is_prerelease and not include_prereleases:
                continue
            candidates.append((parsed, candidate, release))
        if not candidates:
            raise ValueError(f"No eligible GitHub releases found for {repository}")
        _, selected, release = max(candidates, key=lambda item: item[0])
        return LatestVersion(
            version=selected,
            released_at=parse_datetime(release.get("published_at")),
            eol_date=None,
            source_url=release.get("html_url") or f"https://github.com/{repository}/releases",
        )


__all__ = ["GitHubReleases"]
