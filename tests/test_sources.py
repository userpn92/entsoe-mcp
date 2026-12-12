from datetime import date

import pytest
import requests

from entsoe_mcp import sources
from entsoe_mcp.errors import UpstreamError
from entsoe_mcp.guard import RateLimiter
from entsoe_mcp.sources import EntsoeSource, parse_a44
from entsoe_mcp.zones import ZONES


def test_a03_points_carry_forward():
    assert list(parse_a44(doc("A03", pt(1, 10) + pt(3, 30))).to_numpy()) == [10, 10, 30, 30]


def test_acknowledgement_means_no_data():
    xml = (b'<Acknowledgement_MarketDocument xmlns="urn:x"><Reason><text>No matching data'
           b'</text></Reason></Acknowledgement_MarketDocument>')
    with pytest.raises(LookupError):
        parse_a44(xml)


class FakeResponse:
    def __init__(self, status_code, content=b"", headers=None):
        self.status_code, self.content, self.headers = status_code, content, headers or {}

    def iter_content(self, size):
        yield self.content

    def close(self):
        pass


def patch_get(monkeypatch, codes):
    calls = []

    def fake_get(url, params=None, timeout=None, stream=False):
        calls.append(params)
        code = codes[min(len(calls) - 1, len(codes) - 1)]
        if code == "timeout":
            raise requests.Timeout("https://web-api.tp.entsoe.eu/api?securityToken=SECRET")
        if code == "other":
            raise requests.exceptions.InvalidURL("https://x?securityToken=SECRET")
        if code == 429:
            return FakeResponse(429, headers={"Retry-After": "7"})
        return FakeResponse(code, b"<ok/>")

    monkeypatch.setattr(sources.requests, "get", fake_get)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    return calls


def test_retries_server_errors_then_succeeds(monkeypatch):
    calls = patch_get(monkeypatch, [599, "timeout", 200])
    assert EntsoeSource("SECRET")._get({}) == b"<ok/>"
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


def doc(curve, body, res="PT15M", end="2026-01-01T01:00Z"):
    return f"""<Publication_MarketDocument xmlns="urn:x"><TimeSeries><curveType>{curve}</curveType>
      <Period><timeInterval><start>2026-01-01T00:00Z</start><end>{end}</end></timeInterval>
      <resolution>{res}</resolution>{body}</Period></TimeSeries></Publication_MarketDocument>""".encode()


def pt(pos, price):
    return f"<Point><position>{pos}</position><price.amount>{price}</price.amount></Point>"


def test_a01_gaps_are_not_filled():
    s = parse_a44(doc("A01", pt(1, 10) + pt(3, 30)))
    assert list(s.to_numpy()) == [10, 30] and len(s) == 2


def test_mixed_resolutions_in_one_document_are_kept_apart():
    xml = (b'<P xmlns="urn:x"><TimeSeries><curveType>A01</curveType>'
           b'<Period><timeInterval><start>2026-01-01T00:00Z</start><end>2026-01-01T01:00Z</end></timeInterval>'
           b'<resolution>PT60M</resolution><Point><position>1</position><price.amount>5</price.amount></Point></Period>'
           b'</TimeSeries><TimeSeries><curveType>A01</curveType>'
           b'<Period><timeInterval><start>2026-01-01T01:00Z</start><end>2026-01-01T01:30Z</end></timeInterval>'
           b'<resolution>PT15M</resolution><Point><position>1</position><price.amount>6</price.amount></Point>'
           b'<Point><position>2</position><price.amount>7</price.amount></Point></Period></TimeSeries></P>')
    s = parse_a44(xml)
    assert list(s.to_numpy()) == [5, 6, 7]
    assert [str(t.minute) for t in s.index] == ["0", "0", "15"]


def test_unsupported_resolution_is_an_upstream_error():
    with pytest.raises(UpstreamError):
        parse_a44(doc("A01", pt(1, 1), res="P1D"))


def test_429_is_retried_and_honours_retry_after(monkeypatch):
    calls = patch_get(monkeypatch, [429, 200])
    slept = []
    monkeypatch.setattr(sources.time, "sleep", slept.append)
    assert EntsoeSource("k")._get({}) == b"<ok/>" and len(calls) == 2 and slept == [7]


def test_any_requests_error_hides_the_url(monkeypatch):
    patch_get(monkeypatch, ["other"])
    with pytest.raises(UpstreamError) as e:
        EntsoeSource("SECRET", tries=2)._get({})
    assert "SECRET" not in str(e.value) and "InvalidURL" in str(e.value)


def test_unreadable_xml_is_an_upstream_error(monkeypatch):
    monkeypatch.setattr(EntsoeSource, "_get", lambda self, params: b"<broken")
    with pytest.raises(UpstreamError) as e:
        EntsoeSource("k").prices("GR", ZONES["GR"], date(2026, 1, 5), date(2026, 1, 5))
    assert "ParseError" in str(e.value)


def test_oversized_response_is_refused(monkeypatch):
    monkeypatch.setattr(sources, "MAX_RESPONSE_BYTES", 5)
    with pytest.raises(UpstreamError):
        EntsoeSource._read(FakeResponse(200, b"0123456789"))
