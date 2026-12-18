"""Version source protocol and registry."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import ClassVar, Protocol


@dataclass(frozen=True)
class LatestVersion:
    version: str
    released_at: datetime | None
    eol_date: date | None
    source_url: str


class VersionSource(Protocol):
    type: ClassVar[str]

    def latest(self, ref: dict[str, str], include_prereleases: bool, token: str | None = None) -> LatestVersion: ...


__all__ = ["LatestVersion", "VersionSource"]
