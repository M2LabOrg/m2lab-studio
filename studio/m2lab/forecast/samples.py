"""Fictional planning data for the forecasting demo (no real company or figures).

* ``retail-sales_by-region-product.csv``  monthly units by region × product with
  price and promotion drivers, a missing month and two anomalies (an outage
  and a one-off bulk order). Built-in truth: price elasticity −1.2, promotions
  +18 %, trend +4 % a year, peak in December. The harness should recover them.
* ``energy-demand_weekly.xlsx``  weekly site energy use with temperature.
"""

from __future__ import annotations

import csv
import math
from datetime import date, timedelta
from pathlib import Path

import numpy as np

REGIONS = {"North": 1.0, "South": 0.8, "West": 0.6}
PRODUCTS = {"Widgets": (1.0, 20.0), "Gadgets": (0.7, 35.0), "Gizmos": (0.45, 12.0)}
TRUTH = {"elasticity": -1.2, "promo_lift_pct": 18.0, "growth_per_year_pct": 4.0, "peak_month": "December"}


def retail_rows(seed: int = 7, start=(2019, 1), months: int = 95) -> list[dict]:
    rng = np.random.default_rng(seed)
    season = {1: 0.88, 2: 0.82, 3: 0.92, 4: 0.97, 5: 1.0, 6: 1.02, 7: 0.98, 8: 0.96, 9: 1.0, 10: 1.05, 11: 1.15, 12: 1.30}
    rows = []
    prices = {p: v[1] for p, v in PRODUCTS.items()}
    for t in range(months):
        y, mth = start[0] + (start[1] - 1 + t) // 12, (start[1] - 1 + t) % 12 + 1
        if (y, mth) == (2020, 7):
            continue  # missing month: the export failed
        for p, (share, ref) in PRODUCTS.items():
            if rng.random() < 0.08:  # occasional price change
                prices[p] = round(prices[p] * rng.choice([0.92, 1.05, 1.08, 1.1]), 2)
            for r, size in REGIONS.items():
                promo = int(rng.random() < 0.15)
                level = 1000 * size * share * (1.04 ** (t / 12)) * season[mth]
                units = level * (prices[p] / ref) ** TRUTH["elasticity"] * (1.18 if promo else 1.0)
                units *= math.exp(rng.normal(0, 0.05))
                if (y, mth) == (2022, 4) and r == "South":
                    units *= 0.45  # warehouse outage
                if (y, mth) == (2024, 3) and p == "Gadgets" and r == "North":
                    units *= 2.6   # one-off bulk order
                rows.append({"month": f"{y}-{mth:02d}", "region": r, "product": p, "units": round(units),
                             "price": prices[p], "promo": promo})
    return rows


def make_retail_csv(path: Path) -> None:
    rows = retail_rows()
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def make_energy_xlsx(path: Path, weeks: int = 208, seed: int = 11) -> None:
    from openpyxl import Workbook

    rng = np.random.default_rng(seed)
    wb = Workbook()
    ws = wb.active
    ws.title = "Weekly energy"
    ws.append(["week_start", "energy_kwh", "avg_temperature_c"])
    d = date(2022, 1, 3)
    for t in range(weeks):
        doy = (d - date(d.year, 1, 1)).days
        temp = 11 - 9 * math.cos(2 * math.pi * (doy - 15) / 365.25) + rng.normal(0, 2)
        kwh = 52000 + 1400 * max(0, 15 - temp) + 900 * max(0, temp - 21) - 40 * t + rng.normal(0, 1500)
        ws.append([d, round(kwh), round(temp, 1)])
        d += timedelta(days=7)
    wb.save(path)


def generate(target: Path) -> list[Path]:
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    made = []
    for fn, name in ((make_retail_csv, "retail-sales_by-region-product.csv"), (make_energy_xlsx, "energy-demand_weekly.xlsx")):
        p = target / name
        fn(p)
        made.append(p)
    return made
