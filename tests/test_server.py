import json
from datetime import date
from pathlib import Path

import pytest
from mcp import Client

from entsoe_mcp.guard import RateLimiter
from entsoe_mcp.server import build_server
from entsoe_mcp.sources import CsvSource

SAMPLE = Path(__file__).parent / "data" / "sample_prices_GR.csv"  # GR, 5 to 18 Jan 2026


@pytest.fixture
def audit(tmp_path):
    return tmp_path / "audit.jsonl"


def make_server(audit, limiter=None):
    return build_server(CsvSource(str(SAMPLE)), limiter=limiter,
                        audit_path=lambda: audit, today=lambda tz: date(2026, 1, 20))


async def call(server, tool, args):
    async with Client(server) as client:
        result = await client.call_tool(tool, args)
    text = result.content[0].text
    return result.is_error, (text if result.is_error else json.loads(text))


async def test_lists_only_read_only_tools(audit):
    async with Client(make_server(audit)) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"list_zones", "day_ahead_prices", "price_summary",
                                       "daily_spread"}
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


async def test_day_ahead_prices_one_local_day(audit):
    is_error, out = await call(make_server(audit), "day_ahead_prices",
                               {"zone": "gr", "date": "2026-01-05"})
    assert not is_error
    assert out["zone"] == "GR" and out["resolution_minutes"] == 60
    assert len(out["prices"]) == 24
    assert out["prices"][0]["start"].startswith("2026-01-05T00:00:00+02:00")


async def test_price_summary_and_spread_agree_with_the_data(audit):
    server = make_server(audit)
    _, summary = await call(server, "price_summary",
                            {"zone": "GR", "start_date": "2026-01-05", "end_date": "2026-01-18"})
    assert summary["points"] == 14 * 24
    assert summary["min"] <= summary["median_of_points"] <= summary["max"]
    _, spread = await call(server, "daily_spread",
                           {"zone": "GR", "start_date": "2026-01-05", "end_date": "2026-01-18"})
    assert len(spread["days"]) == 14
    assert all(d["spread"] == pytest.approx(d["max"] - d["min"], abs=0.02)
               for d in spread["days"])
    assert spread["mean_spread"] == pytest.approx(
        sum(d["spread"] for d in spread["days"]) / 14, abs=0.02)


@pytest.mark.parametrize("tool,args,message", [
    ("day_ahead_prices", {"zone": "XX", "date": "2026-01-05"}, "unknown zone"),
    ("day_ahead_prices", {"zone": "GR", "date": "05/01/2026"}, "ISO date"),
    ("daily_spread", {"zone": "GR", "start_date": "2026-01-18", "end_date": "2026-01-05"},
     "before start_date"),
    ("daily_spread", {"zone": "GR", "start_date": "2026-01-01", "end_date": "2026-06-01"},
     "longer than 62 days"),
    ("day_ahead_prices", {"zone": "GR", "date": "2026-01-25"}, "after tomorrow"),
    ("day_ahead_prices", {"zone": "GR", "date": "2025-06-01"}, "no prices"),
    ("day_ahead_prices", {"zone": "BG", "date": "2026-01-05"}, "only holds zone GR"),
])
async def test_bad_requests_are_refused_with_a_reason(audit, tool, args, message):
    is_error, text = await call(make_server(audit), tool, args)
    assert is_error and message in text


async def test_audit_log_records_calls_but_not_data(audit):
    server = make_server(audit)
    await call(server, "day_ahead_prices", {"zone": "GR", "date": "2026-01-05"})
    await call(server, "day_ahead_prices", {"zone": "XX", "date": "2026-01-05"})
    lines = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [(r["tool"], r["status"]) for r in lines] == [("day_ahead_prices", "ok"),
                                                         ("day_ahead_prices", "error")]
    assert lines[0]["args"] == {"zone": "GR", "date": "2026-01-05"}
    assert "unknown zone" in lines[1]["error"]
    assert "eur_per_mwh" not in audit.read_text()


async def test_rate_limit_blocks_the_call_after_the_limit(audit):
    server = make_server(audit, limiter=RateLimiter(limit=2, window=60))
    args = {"zone": "GR", "date": "2026-01-05"}
    assert not (await call(server, "day_ahead_prices", args))[0]
    assert not (await call(server, "day_ahead_prices", args))[0]
    is_error, text = await call(server, "day_ahead_prices", args)
    assert is_error and "rate limit exceeded" in text


async def test_day_reports_completeness_and_summary_is_time_weighted(audit):
    err, out = await call(make_server(audit), "day_ahead_prices", {"zone": "GR", "date": "2026-01-15"})
    assert not err and out["complete"] and out["expected_points"] == len(out["prices"])
    err, summ = await call(make_server(audit), "price_summary",
                           {"zone": "GR", "start_date": "2026-01-15", "end_date": "2026-01-15"})
    assert not err and summ["mixed_resolution"] is False


def test_summary_of_one_point_and_of_mixed_steps():
    import pandas as pd
    from entsoe_mcp.server import summarise
    one = pd.Series([5.0], index=pd.DatetimeIndex(["2026-01-01T00:00Z"]))
    assert summarise(one)["mean"] == 5.0
    idx = pd.DatetimeIndex(["2026-01-01T00:00Z", "2026-01-01T01:00Z", "2026-01-01T01:15Z"])
    s = summarise(pd.Series([0.0, 10.0, 10.0], index=idx))
    assert s["mixed_resolution"] is True and s["mean"] == round(10 * 0.5 / 1.5, 2)


def test_audit_log_strips_the_key_and_bounds_args(tmp_path):
    from entsoe_mcp.guard import RateLimiter, guarded
    path = tmp_path / "a.jsonl"

    @guarded("t", RateLimiter(10), lambda: path)
    def boom(x):
        raise ValueError("https://x/api?securityToken=SECRET&a=1")

    with pytest.raises(Exception):
        boom(x="y" * 5000)
    line = path.read_text()
    assert "SECRET" not in line and len(line) < 1000
