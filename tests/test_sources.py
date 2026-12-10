from datetime import date

import pytest
import requests

from entsoe_mcp import sources
from entsoe_mcp.errors import UpstreamError
from entsoe_mcp.guard import RateLimiter
from entsoe_mcp.sources import EntsoeSource, parse_a44
from entsoe_mcp.zones import ZONES


def test_a03_points_carry_forward():
    xml = b"""<Publication_MarketDocument xmlns="urn:x"><TimeSeries><Period>
      <timeInterval><start>2026-01-01T00:00Z</start><end>2026-01-01T01:00Z</end></timeInterval>
      <resolution>PT15M</resolution>
      <Point><position>1</position><price.amount>10</price.amount></Point>
      <Point><position>3</position><price.amount>30</price.amount></Point>
    </Period></TimeSeries></Publication_MarketDocument>"""
    assert list(parse_a44(xml).to_numpy()) == [10, 10, 30, 30]


def test_acknowledgement_means_no_data():
    xml = (b'<Acknowledgement_MarketDocument xmlns="urn:x"><Reason><text>No matching data'
           b'</text></Reason></Acknowledgement_MarketDocument>')
    with pytest.raises(LookupError):
        parse_a44(xml)


class FakeResponse:
    def __init__(self, status_code, content=b""):
        self.status_code, self.content = status_code, content


def patch_get(monkeypatch, codes):
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append(params)
        code = codes[min(len(calls) - 1, len(codes) - 1)]
        if code == "timeout":
            raise requests.Timeout("https://web-api.tp.entsoe.eu/api?securityToken=SECRET")
        return FakeResponse(code, b"<ok/>")

    monkeypatch.setattr(sources.requests, "get", fake_get)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    return calls


def test_retries_server_errors_then_succeeds(monkeypatch):
    calls = patch_get(monkeypatch, [599, "timeout", 200])
    assert EntsoeSource("SECRET")._get({}).status_code == 200
    assert len(calls) == 3


def test_client_error_is_refused_at_once_and_hides_the_key(monkeypatch):
    calls = patch_get(monkeypatch, [401])
    with pytest.raises(UpstreamError) as e:
        EntsoeSource("SECRET")._get({"securityToken": "SECRET"})
    assert len(calls) == 1 and "SECRET" not in str(e.value)


def test_giving_up_does_not_leak_the_url(monkeypatch):
    patch_get(monkeypatch, ["timeout"])
    with pytest.raises(UpstreamError) as e:
        EntsoeSource("SECRET", tries=3)._get({})
    assert "SECRET" not in str(e.value) and "Timeout" in str(e.value)


def test_request_covers_the_local_day_in_utc(monkeypatch):
    calls = patch_get(monkeypatch, [200])
    monkeypatch.setattr(sources, "parse_a44",
                        lambda b: __import__("pandas").Series(dtype=float))
    out = EntsoeSource("k").prices("GR", ZONES["GR"], date(2026, 1, 5), date(2026, 1, 5))
    assert out.empty
    assert calls[0]["periodStart"] == "202601042200"  # 00:00 Athens, UTC+2
    assert calls[0]["periodEnd"] == "202601052200"
    assert calls[0]["in_Domain"] == ZONES["GR"].eic


def test_rate_limiter_window_expires():
    now = [0.0]
    limiter = RateLimiter(limit=1, window=10, clock=lambda: now[0])
    limiter.check()
    with pytest.raises(Exception):
        limiter.check()
    now[0] = 10.0
    limiter.check()
