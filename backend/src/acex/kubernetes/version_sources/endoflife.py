"""endoflife.date version source."""

from datetime import date

from acex.kubernetes.version_sources import LatestVersion
from acex.kubernetes.version_sources._shared import (
    InvalidVersion,
    get_json,
    parse_date,
)
from acex.kubernetes.version_sources._shared import version as parse_version


class EndOfLife:
    type = "endoflife"

    def latest(self, ref: dict[str, str], include_prereleases: bool, token: str | None = None) -> LatestVersion:
        product = ref.get("product")
        if not product:
            raise ValueError("endoflife sources need source_ref.product")
        cycles = get_json(f"https://endoflife.date/api/{product}.json")
        requested = ref.get("cycle")
        candidates = [cycle for cycle in cycles if not requested or cycle.get("cycle") == requested]
        if not requested:
            today = date.today()
            candidates = [
                cycle
                for cycle in candidates
                if cycle.get("eol") in (False, None)
                or ((eol := parse_date(cycle.get("eol"))) is not None and eol > today)
            ]
        candidates_with_versions = []
        for cycle in candidates:
            latest = cycle.get("latest")
            if not latest:
                continue
            try:
                parsed = parse_version(latest)
            except InvalidVersion:
                continue
            candidates_with_versions.append((parsed, latest, cycle))
        if not candidates_with_versions:
            raise ValueError(f"No eligible endoflife.date releases found for {product}")
        _, selected, cycle = max(candidates_with_versions, key=lambda item: item[0])
        return LatestVersion(
            version=selected,
            released_at=None,
            eol_date=parse_date(cycle.get("eol")),
            source_url=f"https://endoflife.date/{product}",
        )


__all__ = ["EndOfLife"]
