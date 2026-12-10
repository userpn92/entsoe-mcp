"""Write the synthetic price file used by the tests and the demo.

The shape imitates a spring day in a solar-heavy market (cheap midday, dear evening) but
the numbers are random. It is not ENTSO-E data."""
import csv
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests" / "data" / "sample_prices_GR.csv"
START_UTC = datetime(2026, 1, 4, 22, tzinfo=timezone.utc)  # local midnight, 5 Jan, UTC+2
HOURLY_BASE = [95, 90, 88, 86, 88, 95, 110, 130, 120, 95, 70, 50,
               40, 38, 45, 65, 100, 150, 190, 200, 185, 160, 130, 110]

rng = random.Random(7)
rows = []
for day in range(14):
    weekend = (START_UTC + timedelta(days=day, hours=2)).weekday() >= 5
    for hour in range(24):
        price = HOURLY_BASE[hour] * (0.85 if weekend else 1.0) + rng.gauss(0, 12)
        if 11 <= hour <= 14 and rng.random() < 0.25:
            price = rng.uniform(-5, 5)  # an occasional zero or negative midday hour
        ts = START_UTC + timedelta(days=day, hours=hour)
        rows.append((ts.strftime("%Y-%m-%d %H:%M:%S+00:00"), round(price, 2)))

with OUT.open("w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["timestamp_utc", "price_eur_mwh"])
    w.writerows(rows)
print(f"wrote {len(rows)} synthetic prices to {OUT}")
