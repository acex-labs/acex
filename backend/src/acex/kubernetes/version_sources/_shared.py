"""Helpers shared by remote version sources."""

from datetime import date, datetime

import httpx
from packaging.version import InvalidVersion, Version

TIMEOUT = 15.0


def version(value: str) -> Version:
    value = value.strip()
    if value[:1].lower() == "v":
        value = value[1:]
    return Version(value)


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parse_date(value: str | bool | None) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def get_json(url: str, *, headers: dict[str, str] | None = None):
    response = httpx.get(url, headers=headers, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


__all__ = ["InvalidVersion", "get_json", "parse_date", "parse_datetime", "version"]
