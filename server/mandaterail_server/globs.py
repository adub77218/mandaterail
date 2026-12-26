"""Venue/model/tool glob matching. Deny wins. Empty allow list means allow-all."""

from __future__ import annotations

import fnmatch
from typing import Iterable


def glob_match(pattern: str, value: str) -> bool:
    return fnmatch.fnmatchcase(value, pattern)


def venue_allowed(venue: str, allow: Iterable[str], deny: Iterable[str]) -> tuple[bool, str]:
    for pattern in deny:
        if glob_match(pattern, venue):
            return False, f"venue_denied:{pattern}"
    allow_list = list(allow)
    if not allow_list:
        return True, "venue_allowed"
    for pattern in allow_list:
        if glob_match(pattern, venue):
            return True, "venue_allowed"
    return False, "venue_not_allowlisted"
