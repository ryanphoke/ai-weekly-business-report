"""Generate a realistic fake sales database (SQLite) for a small online store.

The store ("Northwind Outdoor Co." -- a fictional brand) sells outdoor gear to
customers in the US, Canada, the UK and the Eurozone. Orders are recorded in the
customer's local currency, so the weekly report has to convert them to USD using
live exchange rates -- that is what the public API is for.

Realism baked in:
  * a year of history with a gentle upward trend
  * weekly seasonality (weekends busier) and holiday peaks (Black Friday, December)
  * products with different popularity, price points and categories
  * repeat customers vs. first-time customers
  * a small share of refunded orders

Usage:
    python scripts/generate_sample_data.py                    # data up to yesterday
    python scripts/generate_sample_data.py --end 2026-12-06   # fixed end date
"""
from __future__ import annotations

import argparse
import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "store.db"

# (sku, name, category, base price USD, popularity weight)
PRODUCTS = [
    ("TNT-2P", "Ridgeline 2-Person Tent", "Camping", 249.00, 5),
    ("TNT-4P", "Basecamp 4-Person Tent", "Camping", 389.00, 2),
    ("SLP-20", "Alpine 20F Sleeping Bag", "Camping", 179.00, 5),
    ("SLP-PAD", "Insulated Sleeping Pad", "Camping", 89.00, 6),
    ("STV-01", "Compact Backpacking Stove", "Camping", 59.00, 6),
    ("LNT-01", "Rechargeable Camp Lantern", "Camping", 39.00, 7),
    ("BKP-45", "Trailhead 45L Backpack", "Packs", 199.00, 6),
    ("BKP-28", "Summit 28L Daypack", "Packs", 119.00, 8),
    ("BKP-HYD", "Hydration Vest 12L", "Packs", 99.00, 4),
    ("JKT-SHL", "Stormshell Rain Jacket", "Apparel", 229.00, 7),
    ("JKT-DWN", "Featherlight Down Jacket", "Apparel", 279.00, 6),
    ("FLC-01", "Midweight Fleece Pullover", "Apparel", 89.00, 9),
    ("BSL-01", "Merino Base Layer Top", "Apparel", 79.00, 8),
    ("SCK-3P", "Merino Hiking Socks (3-pack)", "Apparel", 34.00, 14),
    ("HAT-01", "Wool Beanie", "Apparel", 29.00, 10),
    ("BOT-MID", "Trekker Mid Hiking Boots", "Footwear", 189.00, 7),
    ("SHO-TRL", "Trail Runner Shoes", "Footwear", 149.00, 8),
    ("GTR-01", "Waterproof Gaiters", "Footwear", 49.00, 3),
    ("BTL-1L", "Insulated Bottle 1L", "Accessories", 36.00, 12),
    ("HDL-01", "400-Lumen Headlamp", "Accessories", 45.00, 10),
    ("PLS-01", "Carbon Trekking Poles", "Accessories", 129.00, 4),
    ("FAK-01", "Trail First Aid Kit", "Accessories", 32.00, 6),
    ("FLT-01", "Squeeze Water Filter", "Accessories", 42.00, 7),
    ("GPS-01", "Handheld GPS Navigator", "Electronics", 299.00, 2),
    ("PWR-20", "20,000mAh Power Bank", "Electronics", 69.00, 6),
]

# Holiday-season products get an extra boost in Nov/Dec.
GIFTY = {"JKT-DWN", "FLC-01", "HAT-01", "SCK-3P", "BTL-1L", "HDL-01", "PWR-20", "LNT-01"}

# (country, currency, share of customers, local price multiplier vs USD list price)
MARKETS = [
    ("US", "USD", 0.62, 1.00),
    ("CA", "CAD", 0.12, 1.36),
    ("GB", "GBP", 0.11, 0.80),
    ("DE", "EUR", 0.08, 0.93),
    ("FR", "EUR", 0.07, 0.93),
]

FIRST = ["Alex", "Sam", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn",
         "Harper", "Rowan", "Elliot", "Sasha", "Noor", "Mateo", "Lena", "Priya", "Kenji", "Ines"]
LAST = ["Rivera", "Chen", "Patel", "Novak", "Okafor", "Schmidt", "Dubois", "Murphy", "Silva", "Kowalski",
        "Haddad", "Larsen", "Moreau", "Tanaka", "Byrne", "Fischer", "Costa", "Walsh", "Ibrahim", "Lund"]

SCHEMA = """
DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS products;

CREATE TABLE products (
    sku        TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    category   TEXT NOT NULL,
    list_price_usd REAL NOT NULL
);

CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    country     TEXT NOT NULL,
    currency    TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE orders (
    order_id    INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    ordered_at  TEXT NOT NULL,          -- ISO timestamp, store local time
    currency    TEXT NOT NULL,          -- currency the customer paid in
    status      TEXT NOT NULL           -- 'completed' or 'refunded'
);

CREATE TABLE order_items (
    order_id    INTEGER NOT NULL REFERENCES orders(order_id),
    sku         TEXT NOT NULL REFERENCES products(sku),
    quantity    INTEGER NOT NULL,
    unit_price  REAL NOT NULL           -- in the order's currency, after discount
);

CREATE INDEX idx_orders_ordered_at ON orders(ordered_at);
CREATE INDEX idx_items_order ON order_items(order_id);
"""


def demand_multiplier(d: date, start: date) -> float:
    """How busy the store is on a given day, relative to a baseline day."""
    days_in = (d - start).days
    trend = 1.0 + 0.35 * days_in / 365          # ~35% growth over the year
    weekday = [0.85, 0.80, 0.85, 0.90, 1.05, 1.30, 1.25][d.weekday()]
    season = 1.0
    if d.month in (6, 7, 8):
        season = 1.15                            # summer hiking season
    elif d.month in (1, 2):
        season = 0.85                            # post-holiday lull
    # Black Friday -> Cyber Monday spike (4th Thursday of November + 4 days)
    nov1 = date(d.year, 11, 1)
    thanksgiving = nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)
    if thanksgiving + timedelta(days=1) <= d <= thanksgiving + timedelta(days=4):
        season = 2.4
    elif d.month == 12 and d.day <= 20:
        season = 1.45                            # holiday gifting
    elif d.month == 12:
        season = 0.95
    return trend * weekday * season


def generate(db_path: Path, end: date, days: int = 400, seed: int = 42) -> dict:
    rng = random.Random(seed)
    start = end - timedelta(days=days - 1)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)

    con.executemany("INSERT INTO products VALUES (?,?,?,?)", [(s, n, c, p) for s, n, c, p, _ in PRODUCTS])

    skus = [p[0] for p in PRODUCTS]
    prices = {p[0]: p[3] for p in PRODUCTS}
    weights = {p[0]: p[4] for p in PRODUCTS}
    market_weights = [m[2] for m in MARKETS]

    customers: list[tuple] = []   # (id, country, currency, multiplier)
    orders, items = [], []
    order_id = 0
    base_orders_per_day = 38

    for offset in range(days):
        d = start + timedelta(days=offset)
        expected = base_orders_per_day * demand_multiplier(d, start)
        n_orders = max(0, int(rng.gauss(expected, expected ** 0.5)))
        holiday = d.month == 12 or (d.month == 11 and d.day >= 20)

        for _ in range(n_orders):
            # ~42% of orders come from returning customers once a customer base exists
            if customers and rng.random() < 0.42:
                cust = rng.choice(customers)
            else:
                country, currency, _, mult = rng.choices(MARKETS, weights=market_weights)[0]
                cid = len(customers) + 1
                cust = (cid, country, currency, mult)
                customers.append(cust)
                name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
                con.execute("INSERT INTO customers VALUES (?,?,?,?,?)",
                            (cid, name, country, currency, d.isoformat()))
            cid, _, currency, mult = cust

            order_id += 1
            ts = datetime(d.year, d.month, d.day, rng.choices(range(24), weights=[1, 1, 1, 1, 1, 2, 3, 5, 6, 7, 8, 8, 9, 8, 7, 7, 7, 8, 9, 10, 9, 7, 4, 2])[0],
                          rng.randrange(60), rng.randrange(60))
            status = "refunded" if rng.random() < 0.035 else "completed"
            orders.append((order_id, cid, ts.isoformat(sep=" "), currency, status))

            n_lines = rng.choices([1, 2, 3, 4], weights=[55, 28, 12, 5])[0]
            w = [weights[s] * (1.8 if holiday and s in GIFTY else 1.0) for s in skus]
            chosen = set()
            for _ in range(n_lines):
                sku = rng.choices(skus, weights=w)[0]
                if sku in chosen:
                    continue
                chosen.add(sku)
                qty = rng.choices([1, 2, 3], weights=[80, 15, 5])[0]
                discount = 0.0
                if d.month == 11 and d.day >= 20:
                    discount = rng.choice([0.15, 0.20, 0.25])     # Black Friday sale
                elif rng.random() < 0.12:
                    discount = 0.10                               # occasional promo code
                unit = round(prices[sku] * mult * (1 - discount), 2)
                items.append((order_id, sku, qty, unit))

    con.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)
    con.executemany("INSERT INTO order_items VALUES (?,?,?,?)", items)
    con.commit()
    con.close()
    return {"db": str(db_path), "start": start.isoformat(), "end": end.isoformat(),
            "orders": len(orders), "customers": len(customers), "order_lines": len(items)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1),
                    help="last day of data (default: yesterday)")
    ap.add_argument("--days", type=int, default=400)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    stats = generate(args.db, args.end, args.days, args.seed)
    print("Generated sample store database:")
    for k, v in stats.items():
        print(f"  {k:12} {v}")


if __name__ == "__main__":
    main()
