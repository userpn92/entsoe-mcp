"""Where prices come from: the ENTSO-E Transparency Platform or a local CSV file."""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Protocol

import pandas as pd
import requests

from .errors import UpstreamError
from .zones import Zone

API_URL = "https://web-api.tp.entsoe.eu/api"
STEP = {"PT15M": pd.Timedelta(minutes=15), "PT30M": pd.Timedelta(minutes=30),
        "PT60M": pd.Timedelta(hours=1)}


class PriceSource(Protocol):
    def prices(self, key: str, zone: Zone, start: date, end: date) -> pd.Series:
        """Prices in EUR/MWh for the local days start..end inclusive.

        Indexed by timestamp in the zone's local time. Empty if there is no data."""


def local_window(zone: Zone, start: date, end: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    """[start 00:00, end+1 00:00) in the zone's local time."""
    lo = pd.Timestamp(start, tz=zone.tz)
    hi = pd.Timestamp(end + timedelta(days=1), tz=zone.tz)
    return lo, hi


class CsvSource:
    """Prices from a file with columns timestamp_utc and price_eur_mwh, for one zone."""

    def __init__(self, path: str, zone_key: str = "GR"):
        df = pd.read_csv(path)
        idx = pd.to_datetime(df["timestamp_utc"], utc=True)
        self._series = pd.Series(df["price_eur_mwh"].to_numpy(), index=idx).sort_index()
        self._series = self._series[~self._series.index.duplicated()]
        self._zone_key = zone_key

    def prices(self, key: str, zone: Zone, start: date, end: date) -> pd.Series:
        if key != self._zone_key:
            raise ValueError(f"this file only holds zone {self._zone_key}")
        lo, hi = local_window(zone, start, end)
        s = self._series[(self._series.index >= lo) & (self._series.index < hi)]
        return s.tz_convert(zone.tz)


def parse_a44(xml_bytes: bytes) -> pd.Series:
    """Prices indexed by UTC start time at native resolution.

    Points left out of a period (curve type A03) carry the last price forward."""
    root = ET.fromstring(xml_bytes)
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    if root.tag == "Acknowledgement_MarketDocument":
        raise LookupError(root.findtext(".//Reason/text") or "no data")

    values: dict[pd.Timestamp, float] = {}
    for period in root.iter("Period"):
        start = pd.Timestamp(period.findtext("timeInterval/start"))
        end = pd.Timestamp(period.findtext("timeInterval/end"))
        step = STEP[period.findtext("resolution")]
        n = int((end - start) / step)
        points = {int(p.findtext("position")): float(p.findtext("price.amount"))
                  for p in period.iter("Point")}
        last = None
        for pos in range(1, n + 1):
            last = points.get(pos, last)
            if last is not None:
                values.setdefault(start + (pos - 1) * step, last)
    return pd.Series(values, dtype=float).sort_index()


class EntsoeSource:
    """Live day-ahead prices (document type A44). Needs an ENTSO-E API key."""

    def __init__(self, api_key: str, tries: int = 4, pause: float = 2.0):
        self._key = api_key
        self._tries = tries
        self._pause = pause

    def _get(self, params: dict) -> requests.Response:
        last = "no attempt"
        for attempt in range(self._tries):
            try:
                r = requests.get(API_URL, params=params, timeout=30)
            except (requests.ConnectionError, requests.Timeout) as e:
                last = type(e).__name__
            else:
                if r.status_code < 500:
                    if r.status_code >= 400:
                        raise UpstreamError(f"ENTSO-E rejected the request (HTTP {r.status_code})")
                    return r
                last = f"HTTP {r.status_code}"
            if attempt < self._tries - 1:
                time.sleep(self._pause * 2 ** attempt)
        # the error text never carries the request URL, which holds the key
        raise UpstreamError(f"ENTSO-E request failed after {self._tries} tries ({last})")

    def prices(self, key: str, zone: Zone, start: date, end: date) -> pd.Series:
        lo, hi = local_window(zone, start, end)
        params = {"securityToken": self._key, "documentType": "A44",
                  "in_Domain": zone.eic, "out_Domain": zone.eic,
                  "periodStart": lo.tz_convert("UTC").strftime("%Y%m%d%H%M"),
                  "periodEnd": hi.tz_convert("UTC").strftime("%Y%m%d%H%M")}
        try:
            s = parse_a44(self._get(params).content)
        except LookupError:
            return pd.Series(dtype=float)
        if s.empty:
            return s
        s = s[(s.index >= lo) & (s.index < hi)]
        return s.tz_convert(zone.tz)
