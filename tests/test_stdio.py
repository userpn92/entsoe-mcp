"""Start the server as a subprocess, the way an MCP client launches it."""
import json
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

SAMPLE = Path(__file__).parent / "data" / "sample_prices_GR.csv"


async def test_server_runs_over_stdio(tmp_path):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "entsoe_mcp.server"],
        env={"ENTSOE_MCP_CSV": str(SAMPLE), "ENTSOE_MCP_AUDIT_LOG": str(tmp_path / "a.jsonl"),
             "PATH": ""})
    async with Client(params) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert "day_ahead_prices" in tools
        result = await client.call_tool("list_zones", {})
        prices = await client.call_tool("day_ahead_prices", {"zone": "GR", "date": "2026-01-15"})
    assert not prices.is_error and json.loads(prices.content[0].text)["prices"]
    assert not result.is_error
    assert "GR" in result.content[0].text
    assert (tmp_path / "a.jsonl").exists()
