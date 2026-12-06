"""Sample data generator for the Risk Data Validation and Reporting pipeline.

Generates realistic reference dimensions (products, counterparties, risk limits)
and multi-day position records with deliberate data quality issues for QA testing,
plus a high-volume benchmark mode (--rows 1000000).
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import random
import sqlite3
from pathlib import Path
from typing import Iterable


PRODUCTS: list[tuple[str, str, str, str, float, float]] = [
    # (product_id, product_name, asset_class, currency, base_unit_exposure, limit_multiplier)
    ("PRD-001", "US Large Cap Equity Swap", "Equities", "USD", 250_000.0, 1.05),
    ("PRD-002", "Euro Stoxx 50 Futures", "Equities", "EUR", 190_000.0, 1.35),
    ("PRD-003", "FTSE 100 Index Option", "Equities", "GBP", 160_000.0, 1.12),
    ("PRD-004", "Nikkei 225 Total Return Swap", "Equities", "JPY", 140_000.0, 1.40),
    ("PRD-005", "US Tech Single-Stock Basket", "Equities", "USD", 210_000.0, 0.92),
    ("PRD-006", "US Treasury 10Y Note", "Fixed Income", "USD", 320_000.0, 1.25),
    ("PRD-007", "German Bund 10Y Future", "Fixed Income", "EUR", 280_000.0, 1.30),
    ("PRD-008", "IG Corporate Credit IRS", "Fixed Income", "USD", 240_000.0, 1.08),
    ("PRD-009", "UK Gilt 30Y Bond", "Fixed Income", "GBP", 175_000.0, 1.35),
    ("PRD-010", "EM Sovereign CDS Index", "Fixed Income", "USD", 150_000.0, 0.95),
    ("PRD-011", "EUR/USD FX Forward", "FX", "EUR", 260_000.0, 1.20),
    ("PRD-012", "USD/JPY FX Swap", "FX", "JPY", 230_000.0, 1.30),
    ("PRD-013", "GBP/USD FX Option", "FX", "GBP", 180_000.0, 1.15),
    ("PRD-014", "USD/CHF Cross-Currency Swap", "FX", "CHF", 165_000.0, 1.40),
    ("PRD-015", "AUD/USD NDF Forward", "FX", "AUD", 130_000.0, 1.35),
    ("PRD-016", "WTI Crude Oil Future", "Commodities", "USD", 220_000.0, 1.02),
    ("PRD-017", "Brent Crude Swap", "Commodities", "USD", 205_000.0, 1.28),
    ("PRD-018", "COMEX Gold Future", "Commodities", "USD", 195_000.0, 1.35),
    ("PRD-019", "Henry Hub Natural Gas Swap", "Commodities", "USD", 155_000.0, 0.88),
    ("PRD-020", "LME Copper Forward", "Commodities", "USD", 145_000.0, 1.32),
]

COUNTERPARTIES: list[tuple[str, str, str, str]] = [
    ("CP-001", "JPMorgan Chase Bank NA", "AA-", "US"),
    ("CP-002", "Goldman Sachs International", "A+", "GB"),
    ("CP-003", "Citibank NA", "A+", "US"),
    ("CP-004", "Morgan Stanley Capital", "A", "US"),
    ("CP-005", "Bank of America NA", "AA-", "US"),
    ("CP-006", "BNP Paribas SA", "A+", "FR"),
    ("CP-007", "Deutsche Bank AG", "A-", "DE"),
    ("CP-008", "Barclays Bank PLC", "A", "GB"),
    ("CP-009", "UBS AG", "A+", "CH"),
    ("CP-010", "HSBC Bank PLC", "AA-", "GB"),
    ("CP-011", "Societe Generale SA", "A", "FR"),
    ("CP-012", "Nomura Securities Co", "A-", "JP"),
    ("CP-013", "Mizuho Financial Group", "A-", "JP"),
    ("CP-014", "Royal Bank of Canada", "AA-", "CA"),
    ("CP-015", "Toronto-Dominion Bank", "AA-", "CA"),
    ("CP-016", "ING Bank NV", "A+", "NL"),
    ("CP-017", "Banco Santander SA", "A", "ES"),
    ("CP-018", "UniCredit SpA", "BBB+", "IT"),
    ("CP-019", "Standard Chartered Bank", "A+", "GB"),
    ("CP-020", "Macquarie Bank Ltd", "A+", "AU"),
    ("CP-021", "DBS Bank Ltd", "AA-", "SG"),
    ("CP-022", "BlackRock Institutional Trust", "AA", "US"),
    ("CP-023", "Citadel Securities LLC", "BBB+", "US"),
    ("CP-024", "Millennium Partners LP", "BBB", "US"),
    ("CP-025", "Bridgewater Associates LP", "A-", "US"),
    ("CP-026", "Vanguard Fixed Income Group", "AA", "US"),
    ("CP-027", "PIMCO Total Return Fund", "AA-", "US"),
    ("CP-028", "AQR Capital Management", "BBB+", "US"),
    ("CP-029", "Man Group Trading Ltd", "BBB", "GB"),
    ("CP-030", "Nordea Bank Abp", "AA-", "FI"),
]

VALID_STATUSES = ("ACTIVE", "SETTLED", "MATURED", "CANCELLED")
STATUS_WEIGHTS = (0.78, 0.10, 0.08, 0.04)


def generate_business_days(end_date: dt.date, count_with_gaps: int = 62) -> list[dt.date]:
    """Return `count_with_gaps` weekday dates ending on or before `end_date`."""
    days: list[dt.date] = []
    cur = end_date
    while len(days) < count_with_gaps:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= dt.timedelta(days=1)
    days.reverse()
    return days


def generate_positions_batches(
    target_rows: int = 100_000,
    end_date: dt.date | None = None,
    seed: int = 42,
    inject_issues: bool = True,
    batch_size: int = 25_000,
) -> tuple[list[tuple[str, str]], Iterable[list[tuple]]]:
    """Build dimension records and stream position batches ready for SQLite insert."""
    rng = random.Random(seed)
    ref_end = end_date or dt.date.today()
    # Ensure ref_end lands on a weekday so latest business date is deterministic
    while ref_end.weekday() >= 5:
        ref_end -= dt.timedelta(days=1)

    all_bdays = generate_business_days(ref_end, count_with_gaps=62)
    # Deliberately omit 2 interior business days so DQ05 detects 2 gaps
    missing_indices = {18, 41} if inject_issues else set()
    active_bdays = [d for idx, d in enumerate(all_bdays) if idx not in missing_indices]
    num_days = len(active_bdays)
    rows_per_day = max(1, target_rows // num_days)

    # Pre-assign stable base positions across products and counterparties
    num_products = len(PRODUCTS)
    num_cptys = len(COUNTERPARTIES)
    # Skew counterparty weights so concentration report shows realistic top-10 share
    cpty_weights = [1.0 / ((i + 1) ** 0.65) for i in range(num_cptys)]

    prod_ids = [p[0] for p in PRODUCTS]
    prod_ccys = [p[3] for p in PRODUCTS]
    prod_base = [p[4] for p in PRODUCTS]
    cpty_ids = [c[0] for c in COUNTERPARTIES]

    # Pre-assign product/cpty per slot index for consistent daily book
    slot_prod_idx = [i % num_products for i in range(rows_per_day)]
    slot_cpty_idx = rng.choices(range(num_cptys), weights=cpty_weights, k=rows_per_day)
    slot_status = rng.choices(VALID_STATUSES, weights=STATUS_WEIGHTS, k=rows_per_day)
    slot_scale = [rng.uniform(0.55, 1.55) for _ in range(rows_per_day)]

    # Daily market drift factors per product; amplify latest day on a few products for Top Movers
    daily_factors: list[list[float]] = []
    cur_factors = [1.0] * num_products
    for day_idx in range(num_days):
        day_vec = []
        for p_idx in range(num_products):
            shock = rng.gauss(0.001, 0.018)
            if day_idx == num_days - 1:
                if p_idx in (4, 15):  # Tech Basket + WTI Crude surge
                    shock = 0.24
                elif p_idx in (9, 18):  # EM CDS + Nat Gas drop
                    shock = -0.19
                elif p_idx == 0:
                    shock = 0.14
            cur_factors[p_idx] = max(0.35, cur_factors[p_idx] * (1.0 + shock))
            day_vec.append(cur_factors[p_idx])
        daily_factors.append(day_vec)

    # Compute expected steady-state daily exposure per product to calibrate risk_limits
    approx_slots_per_prod = max(1.0, rows_per_day / num_products)
    risk_limit_rows: list[tuple[str, float]] = []
    for p_idx, p in enumerate(PRODUCTS):
        expected_daily = approx_slots_per_prod * p[4] * 1.05 * daily_factors[-1][p_idx]
        risk_limit_rows.append((p[0], round(expected_daily * p[5], 2)))

    # Decide exact indices in the stream to inject dirty data (when inject_issues=True)
    total_clean_est = num_days * rows_per_day
    reserved_indices: set[int] = set()

    def pick_unique_indices(count: int) -> list[int]:
        chosen: list[int] = []
        attempts = 0
        limit = min(count, max(0, total_clean_est - len(reserved_indices)))
        while len(chosen) < limit and attempts < limit * 20:
            attempts += 1
            idx = rng.randrange(total_clean_est)
            if idx not in reserved_indices:
                reserved_indices.add(idx)
                chosen.append(idx)
        return chosen

    null_indices = set(pick_unique_indices(30)) if inject_issues else set()
    dup_indices = set(pick_unique_indices(50)) if inject_issues else set()
    neg_indices = set(pick_unique_indices(40)) if inject_issues else set()
    orphan_indices = set(pick_unique_indices(20)) if inject_issues else set()
    outlier_indices = set(pick_unique_indices(15)) if inject_issues else set()
    bad_ccy_indices = set(pick_unique_indices(8)) if inject_issues else set()
    bad_status_indices = set(pick_unique_indices(4)) if inject_issues else set()

    def _batch_iterator() -> Iterable[list[tuple]]:
        batch: list[tuple] = []
        global_idx = 0
        null_cols = ("position_id", "as_of_date", "product_id", "counterparty_id", "exposure")
        bad_ccys = ("ZZZ", "BTC", "XX", "US")
        bad_statuses = ("PENDING_ERR", "UNKNOWN_STAT", "HOLD")

        for day_idx, bdate in enumerate(active_bdays):
            bdate_str = bdate.isoformat()
            d_fac = daily_factors[day_idx]
            for slot in range(rows_per_day):
                p_idx = slot_prod_idx[slot]
                c_idx = slot_cpty_idx[slot]
                pos_id = f"POS-{slot + 1:06d}"
                prod_id = prod_ids[p_idx]
                cpty_id = cpty_ids[c_idx]
                ccy = prod_ccys[p_idx]
                stat = slot_status[slot]

                jitter = 1.0 + rng.uniform(-0.025, 0.025)
                exposure = round(prod_base[p_idx] * slot_scale[slot] * d_fac[p_idx] * jitter, 2)
                market_value = round(exposure * rng.uniform(0.90, 1.15), 2)
                notional = round(exposure * rng.uniform(1.10, 2.40), 2)
                as_of_val: str | None = bdate_str
                pos_val: str | None = pos_id
                prod_val: str | None = prod_id
                cpty_val: str | None = cpty_id
                exp_val: float | None = exposure

                if global_idx in null_indices:
                    col_to_null = null_cols[global_idx % len(null_cols)]
                    if col_to_null == "position_id":
                        pos_val = None
                    elif col_to_null == "as_of_date":
                        as_of_val = None
                    elif col_to_null == "product_id":
                        prod_val = None
                    elif col_to_null == "counterparty_id":
                        cpty_val = None
                    else:
                        exp_val = None
                elif global_idx in neg_indices:
                    kind = global_idx % 3
                    if kind == 0:
                        exp_val = -abs(exposure)
                    elif kind == 1:
                        notional = -abs(notional)
                    else:
                        market_value = -abs(market_value)
                elif global_idx in orphan_indices:
                    if global_idx % 2 == 0:
                        prod_val = "PRD-999"
                    else:
                        cpty_val = "CP-999"
                elif global_idx in outlier_indices:
                    # 18x spike well above 3 standard deviations
                    exp_val = round(exposure * 18.0, 2)
                elif global_idx in bad_ccy_indices:
                    ccy = bad_ccys[global_idx % len(bad_ccys)]
                elif global_idx in bad_status_indices:
                    stat = bad_statuses[global_idx % len(bad_statuses)]

                row = (
                    pos_val,
                    as_of_val,
                    prod_val,
                    cpty_val,
                    notional,
                    market_value,
                    exp_val,
                    ccy,
                    stat,
                )
                batch.append(row)

                if global_idx in dup_indices:
                    batch.append(row)

                if len(batch) >= batch_size:
                    yield batch
                    batch = []

                global_idx += 1

        if batch:
            yield batch

    return risk_limit_rows, _batch_iterator()


def load_sample_data_to_db(
    conn: sqlite3.Connection,
    target_rows: int = 100_000,
    end_date: dt.date | None = None,
    seed: int = 42,
    inject_issues: bool = True,
) -> dict[str, int]:
    """Populate dimension tables, risk_limits, and stg_positions inside `conn`."""
    cur = conn.cursor()

    # Clear target tables cleanly in FK-safe order
    cur.execute("DELETE FROM fact_positions;")
    cur.execute("DELETE FROM stg_positions;")
    cur.execute("DELETE FROM risk_limits;")
    cur.execute("DELETE FROM dim_product;")
    cur.execute("DELETE FROM dim_counterparty;")

    cur.executemany(
        "INSERT INTO dim_product (product_id, product_name, asset_class, currency) VALUES (?, ?, ?, ?);",
        [(p[0], p[1], p[2], p[3]) for p in PRODUCTS],
    )
    cur.executemany(
        "INSERT INTO dim_counterparty (counterparty_id, counterparty_name, rating, country) VALUES (?, ?, ?, ?);",
        COUNTERPARTIES,
    )

    risk_limit_rows, batches = generate_positions_batches(
        target_rows=target_rows,
        end_date=end_date,
        seed=seed,
        inject_issues=inject_issues,
    )
    cur.executemany(
        "INSERT INTO risk_limits (product_id, limit_amount) VALUES (?, ?);",
        risk_limit_rows,
    )

    inserted = 0
    insert_sql = (
        "INSERT INTO stg_positions "
        "(position_id, as_of_date, product_id, counterparty_id, notional, market_value, exposure, currency, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);"
    )
    for batch in batches:
        cur.executemany(insert_sql, batch)
        inserted += len(batch)

    conn.commit()
    return {
        "products": len(PRODUCTS),
        "counterparties": len(COUNTERPARTIES),
        "risk_limits": len(risk_limit_rows),
        "staging_rows": inserted,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate realistic financial risk data with deliberate DQ anomalies."
    )
    parser.add_argument("--db", default="risk_data.db", help="Target SQLite database path.")
    parser.add_argument(
        "--rows",
        type=int,
        default=100_000,
        help="Approximate number of position rows to generate (e.g. 1000000 for benchmark).",
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed.")
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Generate clean data without deliberate DQ anomalies.",
    )
    args = parser.parse_args()

    schema_path = Path(__file__).resolve().parent / "sql" / "01_schema.sql"
    conn = sqlite3.connect(args.db)
    try:
        conn.executescript(schema_path.read_text(encoding="utf-8"))
        stats = load_sample_data_to_db(
            conn,
            target_rows=args.rows,
            seed=args.seed,
            inject_issues=not args.clean,
        )
        print(
            f"Loaded {stats['staging_rows']:,} staging rows, "
            f"{stats['products']} products, {stats['counterparties']} counterparties into {args.db}."
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
