"""Operator retention helpers: age cutoffs for pruning stored data."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_DURATION_RE = re.compile(r"^(\d+)([smhdw])$")
_UNIT_KEYWORDS = {
    "s": "seconds",
    "m": "minutes",
    "h": "hours",
    "d": "days",
    "w": "weeks",
}
DURATION_HELP = "a positive duration such as 90s, 45m, 12h, 30d or 2w"


class RetentionError(ValueError):
    """Raised when an operator-supplied retention duration is not usable."""


def parse_duration(value: str) -> timedelta:
    """Parse a single-unit positive duration (s, m, h, d or w) into a timedelta."""
    match = _DURATION_RE.match(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise RetentionError(f"older than value {value!r} must be {DURATION_HELP}")
    amount = int(match.group(1))
    if amount <= 0:
        raise RetentionError(f"older than value {value!r} must be {DURATION_HELP}")
    return timedelta(**{_UNIT_KEYWORDS[match.group(2)]: amount})


def cutoff_from_now(now: datetime, older_than: str) -> datetime:
    """Return the UTC cutoff such that records strictly older than it are pruned."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(UTC) - parse_duration(older_than)
