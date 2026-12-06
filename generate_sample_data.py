"""Sample data generator for the Risk Data Validation and Reporting pipeline.

Generates realistic reference dimensions (products, counterparties, risk limits,
daily FX rates) and multi-day position records with exact, orthogonal injected
data quality issues recorded to injected_issues.json, plus a 1M-row benchmark mode.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sqlite3
import uuid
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

BASE_FX_TO_USD: dict[str, float] = {
    "USD": 1.0000,
    "EUR": 1.0850,
    "GBP": 1.2720,
    "JPY": 0.0067,
    "CHF": 1.1310,
    "CAD": 0.7320,
    "AUD": 0.6540,
    "SGD": 0.7450,
    "HKD": 0.1285,
}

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
    load_id: str = "DEMO-GEN",
) -> tuple[list[tuple[str, float]], list[tuple[str, str, str, float]], dict[str, int], Iterable[list[tuple]]]:
    """Build risk limits, FX rates, manifest counts, and stream position batches."""
    rng = random.Random(seed)
    ref_end = end_date or dt.date.today()
    while ref_end.weekday() >= 5:
        ref_end -= dt.timedelta(days=1)

    all_bdays = generate_business_days(ref_end, count_with_gaps=62)
    missing_indices = {18, 41} if inject_issues else set()
    active_bdays = [d for idx, d in enumerate(all_bdays) if idx not in missing_indices]
    num_days = len(active_bdays)
    rows_per_day = max(1, target_rows // num_days)
    low_vol_day_idx = 28 if (inject_issues and num_days > 30 and rows_per_day >= 10) else -1
    missing_fx_day_idx = 35 if (inject_issues and num_days > 36) else -1

    num_products = len(PRODUCTS)
    num_cptys = len(COUNTERPARTIES)
    cpty_weights = [1.0 / ((i + 1) ** 0.65) for i in range(num_cptys)]

    prod_ids = [p[0] for p in PRODUCTS]
    prod_ccys = [p[3] for p in PRODUCTS]
    prod_base = [p[4] for p in PRODUCTS]
    cpty_ids = [c[0] for c in COUNTERPARTIES]

    slot_prod_idx = [i % num_products for i in range(rows_per_day)]
    slot_cpty_idx = rng.choices(range(num_cptys), weights=cpty_weights, k=rows_per_day)
    slot_status = rng.choices(VALID_STATUSES, weights=STATUS_WEIGHTS, k=rows_per_day)
    scale_ladder = (0.60, 0.82, 1.00, 1.22, 1.48)
    slot_scale = [
        scale_ladder[((slot // num_products) + (slot % num_products)) % len(scale_ladder)]
        * rng.uniform(0.95, 1.05)
        for slot in range(rows_per_day)
    ]

    # Clamp normal daily drift so clean days never cross DQ07 (>50% DoD / >3 sigma)
    daily_factors: list[list[float]] = []
    cur_factors = [1.0] * num_products
    for day_idx in range(num_days):
        day_vec = []
        for p_idx in range(num_products):
            shock = max(-0.045, min(0.045, rng.gauss(0.001, 0.015)))
            if day_idx == num_days - 1:
                if p_idx in (4, 15):
                    shock = 0.24
                elif p_idx in (9, 18):
                    shock = -0.19
                elif p_idx == 0:
                    shock = 0.14
            cur_factors[p_idx] = max(0.65, min(1.45, cur_factors[p_idx] * (1.0 + shock)))
            day_vec.append(cur_factors[p_idx])
        daily_factors.append(day_vec)

    # FX rates table (all currencies -> USD across active days; omit CHF on missing_fx_day_idx)
    fx_rate_rows: list[tuple[str, str, str, float]] = []
    missing_fx_date_str = active_bdays[missing_fx_day_idx].isoformat() if missing_fx_day_idx >= 0 else None
    fx_lookup: dict[tuple[str, str], float] = {}
    for day_idx, bdate in enumerate(active_bdays):
        bdate_str = bdate.isoformat()
        for ccy, base_rate in BASE_FX_TO_USD.items():
            if day_idx == missing_fx_day_idx and ccy == "CHF":
                continue
            rate_val = 1.0 if ccy == "USD" else round(base_rate * (1.0 + rng.uniform(-0.008, 0.008)), 6)
            fx_rate_rows.append((bdate_str, ccy, "USD", rate_val))
            fx_lookup[(bdate_str, ccy)] = rate_val

    approx_slots_per_prod = max(1.0, rows_per_day / num_products)
    risk_limit_rows: list[tuple[str, float]] = []
    for p_idx, p in enumerate(PRODUCTS):
        last_date = active_bdays[-1].isoformat()
        fx_to_usd = fx_lookup.get((last_date, p[3]), BASE_FX_TO_USD.get(p[3], 1.0))
        expected_daily_base = approx_slots_per_prod * p[4] * daily_factors[-1][p_idx] * fx_to_usd
        risk_limit_rows.append((p[0], round(expected_daily_base * p[5], 2)))

    # Count CHF rows on missing_fx_day_idx for exact DQ11 manifest
    dq11_expected = 0
    if missing_fx_day_idx >= 0:
        day_slots = rows_per_day
        dq11_expected = sum(1 for s in range(day_slots) if prod_ccys[slot_prod_idx[s]] == "CHF")

    # Orthogonal injected anomaly counts (dedicated rows so counts match injected_issues.json 1:1)
    n_nulls = 30 if inject_issues else 0
    n_exact_dups = 45 if inject_issues else 0       # 45 pairs = 90 participating rows
    n_conflict_dups = 5 if inject_issues else 0     # 5 pairs = 10 participating rows
    n_negs = 40 if inject_issues else 0
    n_orphans = 20 if inject_issues else 0
    n_stale_future = 4 if inject_issues else 0      # 2 stale + 2 future
    n_outliers = 15 if inject_issues else 0         # > 3 std dev spikes on PRD-001
    n_bad_ccy_status = 12 if inject_issues else 0   # 8 bad currencies + 4 bad statuses

    manifest: dict[str, int] = {
        "DQ01": n_nulls,
        "DQ02": (n_exact_dups + n_conflict_dups) * 2,
        "DQ03": n_negs,
        "DQ04": n_orphans,
        "DQ05": len(missing_indices),
        "DQ06": n_stale_future,
        "DQ07": n_outliers,
        "DQ08": n_bad_ccy_status,
        "DQ09": 1 if low_vol_day_idx >= 0 else 0,
        "DQ10": 0,  # Reconciliation bridge: staging = promoted + quarantined (unexplained = 0.00)
        "DQ11": dq11_expected,
        "exact_duplicate_extra_rows": n_exact_dups,
        "conflicting_duplicate_rows": n_conflict_dups * 2,
    }

    def _batch_iterator() -> Iterable[list[tuple]]:
        batch: list[tuple] = []
        src_row_num = 1
        latest_bdate_str = active_bdays[-1].isoformat()

        def emit(row_9: tuple) -> None:
            nonlocal src_row_num, batch
            batch.append(row_9 + (load_id, src_row_num))
            src_row_num += 1

        # 1. Clean multi-day book
        dup_candidates: list[tuple] = []
        for day_idx, bdate in enumerate(active_bdays):
            bdate_str = bdate.isoformat()
            d_fac = daily_factors[day_idx]
            day_limit = int(rows_per_day * 0.74) if day_idx == low_vol_day_idx else rows_per_day
            for slot in range(day_limit):
                p_idx = slot_prod_idx[slot]
                c_idx = slot_cpty_idx[slot]
                pos_id = f"POS-{slot + 1:06d}"
                prod_id = prod_ids[p_idx]
                cpty_id = cpty_ids[c_idx]
                ccy = prod_ccys[p_idx]
                stat = slot_status[slot]

                jitter = 1.0 + rng.uniform(-0.015, 0.015)
                exposure = round(prod_base[p_idx] * slot_scale[slot] * d_fac[p_idx] * jitter, 2)
                market_value = round(exposure * rng.uniform(0.92, 1.12), 2)
                notional = round(exposure * rng.uniform(1.15, 2.25), 2)
                row = (pos_id, bdate_str, prod_id, cpty_id, notional, market_value, exposure, ccy, stat)
                emit(row)

                if (
                    inject_issues
                    and day_idx not in (0, num_days - 1, missing_fx_day_idx, low_vol_day_idx)
                    and ccy != "CHF"
                    and len(dup_candidates) < (n_exact_dups + n_conflict_dups)
                    and slot % 17 == 0
                ):
                    dup_candidates.append(row)

                if len(batch) >= batch_size:
                    yield batch
                    batch = []

        # 2. Orthogonal injected anomalies (isolated IDs so each DQ rule hits exact count)
        if inject_issues:
            null_cols = ("position_id", "as_of_date", "product_id", "counterparty_id", "exposure")
            for i in range(n_nulls):
                vals: list = [f"POS-NULL-{i + 1:04d}", latest_bdate_str, "PRD-001", "CP-001", 200_000.0, 100_000.0, 100_000.0, "USD", "ACTIVE"]
                col = null_cols[i % len(null_cols)]
                idx_map = {"position_id": 0, "as_of_date": 1, "product_id": 2, "counterparty_id": 3, "exposure": 6}
                vals[idx_map[col]] = None
                emit(tuple(vals))

            # Exact duplicates (copy existing valid rows) + Conflicting duplicates (distinct exposure)
            for idx, orig in enumerate(dup_candidates[:n_exact_dups]):
                emit(orig)
            for idx in range(n_conflict_dups):
                cid = f"POS-CDUP-{idx + 1:04d}"
                emit((cid, latest_bdate_str, "PRD-001", "CP-001", 300_000.0, 150_000.0, 150_000.0, "USD", "ACTIVE"))
                emit((cid, latest_bdate_str, "PRD-001", "CP-001", 300_000.0, 150_000.0, 185_000.0, "USD", "ACTIVE"))

            # Negatives
            for i in range(n_negs):
                kind = i % 3
                notional = -100_000.0 if kind == 1 else 250_000.0
                mv = -50_000.0 if kind == 2 else 200_000.0
                exp = -75_000.0 if kind == 0 else 200_000.0
                emit((f"POS-NEG-{i + 1:04d}", latest_bdate_str, "PRD-001", "CP-001", notional, mv, exp, "USD", "ACTIVE"))

            # Orphans (normal exposure so they don't trigger DQ07)
            for i in range(n_orphans):
                prod = "PRD-999" if i % 2 == 0 else "PRD-001"
                cpty = "CP-999" if i % 2 == 1 else "CP-001"
                emit((f"POS-ORP-{i + 1:04d}", latest_bdate_str, prod, cpty, 250_000.0, 200_000.0, 200_000.0, "USD", "ACTIVE"))

            # Stale & future dates
            stale_date = (ref_end - dt.timedelta(days=200)).isoformat()
            future_date = (ref_end + dt.timedelta(days=10)).isoformat()
            for i in range(n_stale_future):
                dt_val = stale_date if i < 2 else future_date
                emit((f"POS-DATE-{i + 1:04d}", dt_val, "PRD-001", "CP-001", 250_000.0, 200_000.0, 200_000.0, "USD", "ACTIVE"))

            # Outliers (>3 std dev on PRD-001, unique position_id so no DoD recovery false-flag)
            for i in range(n_outliers):
                emit((f"POS-OUT-{i + 1:04d}", latest_bdate_str, "PRD-001", "CP-001", 10_000_000.0, 8_000_000.0, 8_000_000.0, "USD", "ACTIVE"))

            # Invalid currency / status
            bad_ccys = ("ZZZ", "BTC", "XX", "US")
            bad_stats = ("PENDING_ERR", "UNKNOWN_STAT", "HOLD", "BAD")
            for i in range(n_bad_ccy_status):
                ccy = bad_ccys[i % len(bad_ccys)] if i < 8 else "USD"
                stat = bad_stats[i % len(bad_stats)] if i >= 8 else "ACTIVE"
                emit((f"POS-DOM-{i + 1:04d}", latest_bdate_str, "PRD-001", "CP-001", 250_000.0, 200_000.0, 200_000.0, ccy, stat))

        if batch:
            yield batch

    return risk_limit_rows, fx_rate_rows, manifest, _batch_iterator()


def load_sample_data_to_db(
    conn: sqlite3.Connection,
    target_rows: int = 100_000,
    end_date: dt.date | None = None,
    seed: int = 42,
    inject_issues: bool = True,
    manifest_path: Path | None = None,
) -> dict[str, int]:
    """Populate dimensions, FX rates, risk_limits, load_runs, and stg_positions."""
    cur = conn.cursor()
    cur.execute("DELETE FROM quarantine_positions;")
    cur.execute("DELETE FROM fact_positions;")
    cur.execute("DELETE FROM stg_positions;")
    cur.execute("DELETE FROM fx_rates;")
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

    load_id = f"DEMO-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    risk_limit_rows, fx_rate_rows, manifest, batches = generate_positions_batches(
        target_rows=target_rows,
        end_date=end_date,
        seed=seed,
        inject_issues=inject_issues,
        load_id=load_id,
    )
    cur.executemany(
        "INSERT INTO risk_limits (product_id, limit_amount) VALUES (?, ?);",
        risk_limit_rows,
    )
    cur.executemany(
        "INSERT INTO fx_rates (as_of_date, from_currency, to_currency, rate) VALUES (?, ?, ?, ?);",
        fx_rate_rows,
    )

    inserted = 0
    insert_sql = (
        "INSERT INTO stg_positions "
        "(position_id, as_of_date, product_id, counterparty_id, notional, market_value, exposure, currency, status, load_id, source_row_number) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);"
    )
    for batch in batches:
        cur.executemany(insert_sql, batch)
        inserted += len(batch)

    loaded_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur.execute(
        """
        INSERT INTO load_runs (load_id, file_name, dataset_type, sha256, row_count, as_of_date_scope, loaded_by, loaded_at)
        VALUES (?, ?, 'demo', ?, ?, '60_business_days', 'synthetic_generator', ?);
        """,
        (load_id, f"synthetic_{target_rows}.gen", f"seed_{seed}_rows_{target_rows}_issues_{inject_issues}", inserted, loaded_at),
    )
    conn.commit()

    if manifest_path is not None:
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return {
        "products": len(PRODUCTS),
        "counterparties": len(COUNTERPARTIES),
        "risk_limits": len(risk_limit_rows),
        "fx_rates": len(fx_rate_rows),
        "staging_rows": inserted,
        "manifest": manifest,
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
    parser.add_argument(
        "--manifest",
        default="injected_issues.json",
        help="Output path for injected_issues.json manifest.",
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
            manifest_path=Path(args.manifest),
        )
        print(
            f"Loaded {stats['staging_rows']:,} staging rows, "
            f"{stats['fx_rates']:,} FX rates, {stats['products']} products into {args.db}. "
            f"Manifest written to {args.manifest}."
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
