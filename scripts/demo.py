"""Start the server as a subprocess over stdio, call its tools and print what an agent sees.

    python scripts/demo.py

Uses the synthetic sample file, so it needs no API key and no network."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from mcp import Client, StdioServerParameters

SAMPLE = Path(__file__).resolve().parents[1] / "tests" / "data" / "sample_prices_GR.csv"


async def main() -> None:
    audit = Path(tempfile.mkdtemp()) / "audit.jsonl"
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "entsoe_mcp.server"],
        env={"ENTSOE_MCP_CSV": str(SAMPLE), "ENTSOE_MCP_AUDIT_LOG": str(audit)})
    async with Client(params) as client:
        print("tools:", [t.name for t in (await client.list_tools()).tools])
        day = await client.call_tool("day_ahead_prices", {"zone": "GR", "date": "2026-01-05"})
        prices = json.loads(day.content[0].text)["prices"]
        print(f"\nday_ahead_prices GR 2026-01-05: {len(prices)} prices, first {prices[0]}")
        spread = await client.call_tool(
            "daily_spread", {"zone": "GR", "start_date": "2026-01-05", "end_date": "2026-01-11"})
        print("\ndaily_spread, mean:", json.loads(spread.content[0].text)["mean_spread"])
        bad = await client.call_tool("day_ahead_prices", {"zone": "XX", "date": "2026-01-05"})
        print("\nrefused call:", bad.is_error, "-", bad.content[0].text)
    print("\naudit log:")
    print(audit.read_text())


if __name__ == "__main__":
    asyncio.run(main())
