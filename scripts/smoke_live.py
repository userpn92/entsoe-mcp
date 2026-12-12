"""Check the server against the live ENTSO-E API. Needs ENTSOE_API_KEY in the environment.

    ENTSOE_API_KEY=... python scripts/smoke_live.py [ZONE]

Starts the server over stdio, asks for one day of prices a few days back (which is always
published) and exits non-zero if the answer is missing, short or an error."""
import asyncio
import json
import os
import sys
from datetime import date, timedelta

from mcp import Client, StdioServerParameters


async def main(zone: str) -> int:
    key = os.environ.get("ENTSOE_API_KEY")
    if not key:
        print("ENTSOE_API_KEY is not set")
        return 2
    day = (date.today() - timedelta(days=3)).isoformat()
    params = StdioServerParameters(command=sys.executable, args=["-m", "entsoe_mcp.server"],
                                   env={"ENTSOE_API_KEY": key, "PATH": os.environ.get("PATH", "")})
    async with Client(params) as client:
        result = await client.call_tool("day_ahead_prices", {"zone": zone, "date": day})
    if result.is_error:
        print("FAILED:", result.content[0].text)
        return 1
    out = json.loads(result.content[0].text)
    n, res = len(out["prices"]), out["resolution_minutes"]
    print(f"{zone} {day}: {n} prices at {res} minute resolution, first {out['prices'][0]}")
    ok = out["complete"] and n == out["expected_points"]
    if not ok:
        print(f"INCOMPLETE: {n} points, {out['expected_points']} expected")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "GR")))
