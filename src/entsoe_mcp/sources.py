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
MAX_RESPONSE_BYTES = 20_000_000
MAX_RETRY_AFTER = 60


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
    """Prices indexed by UTC start time, each point at the resolution of its own period.

    Only a series declared as curve type A03 (variable block) carries the last price forward over
    positions it leaves out. In any other series a missing position stays missing, so a gap in
    the data shows up as a gap and is never filled in silently."""
    root = ET.fromstring(xml_bytes)
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    if root.tag == "Acknowledgement_MarketDocument":
        raise LookupError(root.findtext(".//Reason/text") or "no data")

    values: dict[pd.Timestamp, float] = {}
    for series in root.iter("TimeSeries"):
        carry = series.findtext("curveType") == "A03"
        for period in series.iter("Period"):
            code = period.findtext("resolution")
            if code not in STEP:
                raise UpstreamError(f"ENTSO-E sent an unsupported resolution ({code})")
            start = pd.Timestamp(period.findtext("timeInterval/start"))
            end = pd.Timestamp(period.findtext("timeInterval/end"))
            step = STEP[code]
            n = int((end - start) / step)
            points = {int(p.findtext("position")): float(p.findtext("price.amount"))
                      for p in period.iter("Point")}
            last = None
            for pos in range(1, n + 1):
                if pos in points:
                    last = points[pos]
                    values.setdefault(start + (pos - 1) * step, last)
                elif carry and last is not None:
                    values.setdefault(start + (pos - 1) * step, last)
    return pd.Series(values, dtype=float).sort_index()


class EntsoeSource:
    """Live day-ahead prices (document type A44). Needs an ENTSO-E API key."""

    def __init__(self, api_key: str, tries: int = 4, pause: float = 2.0):
        self._key = api_key
        self._tries = tries
        self._pause = pause

    def _get(self, params: dict) -> bytes:
        last = "no attempt"
        for attempt in range(self._tries):
            wait = self._pause * 2 ** attempt
            try:
                r = requests.get(API_URL, params=params, timeout=30, stream=True)
            except requests.RequestException as e:
                last = type(e).__name__          # the exception text can hold the URL and key
            else:
                try:
                    if r.status_code == 429 or r.status_code >= 500:
                        last = f"HTTP {r.status_code}"
                        retry_after = (getattr(r, "headers", None) or {}).get("Retry-After", "")
                        if retry_after.isdigit():
                            wait = min(int(retry_after), MAX_RETRY_AFTER)
                    elif r.status_code >= 400:
                        raise UpstreamError(f"ENTSO-E rejected the request (HTTP {r.status_code})")
                    else:
                        return self._read(r)
                finally:
                    r.close()
            if attempt < self._tries - 1:
                time.sleep(wait)
        # the error text never carries the request URL, which holds the key
        raise UpstreamError(f"ENTSO-E request failed after {self._tries} tries ({last})")

    @staticmethod
    def _read(r) -> bytes:
        body = bytearray()
        for chunk in r.iter_content(65536):
            body += chunk
            if len(body) > MAX_RESPONSE_BYTES:
                raise UpstreamError("ENTSO-E response is larger than the allowed size")
        return bytes(body)

    def prices(self, key: str, zone: Zone, start: date, end: date) -> pd.Series:
        lo, hi = local_window(zone, start, end)
        params = {"securityToken": self._key, "documentType": "A44",
                  "in_Domain": zone.eic, "out_Domain": zone.eic,
                  "periodStart": lo.tz_convert("UTC").strftime("%Y%m%d%H%M"),
                  "periodEnd": hi.tz_convert("UTC").strftime("%Y%m%d%H%M")}
        try:
            s = parse_a44(self._get(params))
        except LookupError:
            return pd.Series(dtype=float)
        except (ET.ParseError, ValueError, TypeError, AttributeError) as e:
            raise UpstreamError(f"ENTSO-E sent a response that could not be read "
                                f"({type(e).__name__})") from None
        if s.empty:
            return s
        s = s[(s.index >= lo) & (s.index < hi)]
        return s.tz_convert(zone.tz)
