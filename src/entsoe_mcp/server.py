"""MCP server exposing European day-ahead electricity prices as read-only tools.

Run with `entsoe-mcp` (stdio). Set ENTSOE_API_KEY for live data, or ENTSOE_MCP_CSV to
serve a local file for zone GR (columns timestamp_utc, price_eur_mwh).
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Callable

import pandas as pd
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .guard import RateLimiter, default_audit_path, guarded
from .sources import CsvSource, EntsoeSource, PriceSource, local_window
from .zones import ZONES, Zone, resolve

MAX_DAYS = 62
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)

INSTRUCTIONS = (
    "Read-only access to day-ahead electricity prices in EUR/MWh. Days are local market "
    "days of the zone. Prices are hourly before and quarter-hourly after 1 October 2025 "
    "in Greece; each response states its resolution. Ranges are limited to "
    f"{MAX_DAYS} days."
)


def parse_day(value: str, name: str = "date") -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an ISO date like 2026-01-31, got {value!r}") from None


def check_range(start: date, end: date, zone: Zone, today: date) -> None:
    if end < start:
        raise ValueError("end_date is before start_date")
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError(f"range is longer than {MAX_DAYS} days")
    if end > today + timedelta(days=1):
        raise ValueError(f"end_date is after tomorrow in {zone.tz}; day-ahead prices "
                         "are not published further ahead")


def step_minutes(s: pd.Series) -> pd.Series:
    """The length in minutes of each point: the gap to the next one, the last repeats."""
    gaps = s.index.to_series().diff().shift(-1)
    gaps.iloc[-1] = gaps.iloc[-2] if len(s) > 1 else pd.Timedelta(minutes=60)
    return gaps.dt.total_seconds() / 60


def resolution_minutes(s: pd.Series) -> int:
    """The most common step. See `mixed_resolution` when a range spans a change."""
    return int(step_minutes(s).mode().iloc[0])


def mixed_resolution(s: pd.Series) -> bool:
    return step_minutes(s).nunique() > 1


def records(s: pd.Series) -> list[dict]:
    return [{"start": ts.isoformat(), "eur_per_mwh": round(float(v), 3)}
            for ts, v in s.items()]


def summarise(s: pd.Series) -> dict:
    """Time-weighted mean and hours at or below zero, so a range that mixes hourly and
    quarter-hourly data is not skewed toward the finer part."""
    hours = step_minutes(s) / 60
    out = {"resolution_minutes": resolution_minutes(s), "mixed_resolution": mixed_resolution(s),
           "points": int(len(s)),
           "mean": round(float((s * hours).sum() / hours.sum()), 2),
           "median_of_points": round(float(s.median()), 2),
           "min": round(float(s.min()), 2), "max": round(float(s.max()), 2),
           "hours_at_or_below_zero": round(float(hours[s <= 0].sum()), 2)}
    return out


def default_source() -> PriceSource:
    key = os.getenv("ENTSOE_API_KEY")
    if key:
        return EntsoeSource(key)
    path = os.getenv("ENTSOE_MCP_CSV")
    if path:
        return CsvSource(path)
    raise RuntimeError("no price source configured: set ENTSOE_API_KEY or ENTSOE_MCP_CSV")


def build_server(source: PriceSource | None = None, *, limiter: RateLimiter | None = None,
                 audit_path: Callable | None = None,
                 today: Callable[[str], date] | None = None) -> MCPServer:
    limiter = limiter or RateLimiter(int(os.getenv("ENTSOE_MCP_RATE_LIMIT", "60")))
    audit = audit_path or default_audit_path
    today = today or (lambda tz: pd.Timestamp.now(tz=tz).date())
    cache: dict[str, PriceSource] = {}

    def src() -> PriceSource:
        if source is not None:
            return source
        if "s" not in cache:
            cache["s"] = default_source()
        return cache["s"]

    def load(zone: str, start_date: str, end_date: str) -> tuple[str, Zone, pd.Series]:
        key, z = resolve(zone)
        start, end = parse_day(start_date, "start_date"), parse_day(end_date, "end_date")
        check_range(start, end, z, today(z.tz))
        s = src().prices(key, z, start, end)
        if s.empty:
            raise ValueError("no prices for that period: not published yet or not available")
        return key, z, s

    mcp = MCPServer("entsoe-mcp", instructions=INSTRUCTIONS)

    @mcp.tool(annotations=READ_ONLY)
    @guarded("list_zones", limiter, audit)
    def list_zones() -> list[dict]:
        """List the bidding zones this server can query."""
        return [{"zone": k, "name": z.name, "timezone": z.tz} for k, z in ZONES.items()]

    @mcp.tool(annotations=READ_ONLY)
    @guarded("day_ahead_prices", limiter, audit)
    def day_ahead_prices(zone: str, date: str) -> dict:
        """Day-ahead prices in EUR/MWh for one local day, at the market's native resolution.

        zone: a zone code from list_zones, for example GR.
        date: the local day, ISO format such as 2026-01-15.
        """
        key, z, s = load(zone, date, date)
        lo, hi = local_window(z, parse_day(date), parse_day(date))
        expected = int((hi - lo) / pd.Timedelta(minutes=resolution_minutes(s)))
        return {"zone": key, "date": date, "resolution_minutes": resolution_minutes(s),
                "mixed_resolution": mixed_resolution(s), "expected_points": expected,
                "complete": len(s) == expected and not mixed_resolution(s),
                "prices": records(s)}

    @mcp.tool(annotations=READ_ONLY)
    @guarded("price_summary", limiter, audit)
    def price_summary(zone: str, start_date: str, end_date: str) -> dict:
        """Mean, median, minimum, maximum and hours at or below zero over a date range.

        Both dates are inclusive local days. The range may not exceed 62 days.
        """
        key, z, s = load(zone, start_date, end_date)
        return {"zone": key, "start_date": start_date, "end_date": end_date, **summarise(s)}

    @mcp.tool(annotations=READ_ONLY)
    @guarded("daily_spread", limiter, audit)
    def daily_spread(zone: str, start_date: str, end_date: str) -> dict:
        """Highest minus lowest price of each local day, plus the mean spread of the range.

        The spread is a first indicator of what a battery can earn from arbitrage.
        Both dates are inclusive local days. The range may not exceed 62 days.
        """
        key, z, s = load(zone, start_date, end_date)
        by_day = s.groupby(s.index.date)
        days = [{"date": d.isoformat(), "min": round(float(g.min()), 2),
                 "max": round(float(g.max()), 2),
                 "spread": round(float(g.max() - g.min()), 2)} for d, g in by_day]
        mean_spread = round(sum(d["spread"] for d in days) / len(days), 2)
        return {"zone": key, "resolution_minutes": resolution_minutes(s),
                "mixed_resolution": mixed_resolution(s), "mean_spread": mean_spread, "days": days}

    return mcp


def main() -> None:
    build_server().run()


if __name__ == "__main__":
    main()
