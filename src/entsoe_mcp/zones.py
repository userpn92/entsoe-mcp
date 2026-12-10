"""Bidding zones the server will query. Anything else is refused."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Zone:
    name: str
    eic: str  # ENTSO-E area code
    tz: str   # local market time


ZONES: dict[str, Zone] = {
    "GR": Zone("Greece", "10YGR-HTSO-----Y", "Europe/Athens"),
    "BG": Zone("Bulgaria", "10YCA-BULGARIA-R", "Europe/Sofia"),
    "DE_LU": Zone("Germany-Luxembourg", "10Y1001A1001A82H", "Europe/Berlin"),
    "FR": Zone("France", "10YFR-RTE------C", "Europe/Paris"),
    "ES": Zone("Spain", "10YES-REE------0", "Europe/Madrid"),
    "NL": Zone("Netherlands", "10YNL----------L", "Europe/Amsterdam"),
    "AT": Zone("Austria", "10YAT-APG------L", "Europe/Vienna"),
}


def resolve(zone: str) -> tuple[str, Zone]:
    key = zone.strip().upper().replace("-", "_")
    if key not in ZONES:
        raise ValueError(f"unknown zone {zone!r}; use one of {', '.join(sorted(ZONES))}")
    return key, ZONES[key]
