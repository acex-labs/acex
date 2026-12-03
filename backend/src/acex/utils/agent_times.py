"""When an agent polled and acknowledged. The rows hold these times as text, in UTC, and they are sent with a Z."""

import re
from datetime import UTC, datetime

_ZONE = re.compile(r"(Z|[+-]\d{2}:?\d{2})$", re.IGNORECASE)


def now_text() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def with_zone(value: str | None) -> str | None:
    """A stored time as it is sent. A row written before the zone was stored holds UTC without saying so."""
    if not value or _ZONE.search(value):
        return value
    return f"{value}Z"
