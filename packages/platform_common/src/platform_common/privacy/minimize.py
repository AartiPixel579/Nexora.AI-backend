"""Privacy layer 1: keep only the fields that are really needed (B17 - Aarti).

Data we never store cannot leak. Before anything is saved or sent on, drop every field
the tenant (or the form) does not need:

    keep_only({"name": "Ravi", "email": "r@x.in", "aadhaar": "2345..."}, ["name", "email"])
    -> data {"name": "Ravi", "email": "r@x.in"}, dropped ["aadhaar"]

Only the NAMES of dropped fields are reported (safe to log), never their values.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Minimized:
    data: dict[str, Any]
    dropped: list[str]  # field names only


def keep_only(data: Mapping[str, Any], allowed_fields: Iterable[str]) -> Minimized:
    allowed = set(allowed_fields)
    kept = {name: value for name, value in data.items() if name in allowed}
    dropped = sorted(name for name in data if name not in allowed)
    return Minimized(data=kept, dropped=dropped)
