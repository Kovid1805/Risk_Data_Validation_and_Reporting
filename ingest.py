"""Real-data ingestion module for CSV/XLSX uploads and watched inbox/ folder.

Handles column mapping via mapping.yaml, strict required-column validation,
SHA-256 lineage tracking in load_runs, idempotent loading per as_of_date, and
source_row_number tagging on staging rows. All DQ & risk rules remain in SQL.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_MAPPING_PATH = BASE_DIR / "mapping.yaml"
DEFAULT_INBOX_DIR = BASE_DIR / "inbox"


class IngestionError(ValueError):
    """Raised when an uploaded or inbox file fails structural/header validation."""


def load_mapping_config(mapping_path: Path = DEFAULT_MAPPING_PATH) -> dict[str, Any]:
    """Load dataset column rules and aliases from mapping.yaml."""
    raw = yaml.safe_load(mapping_path.read_text(encoding="utf-8"))
    return raw.get("datasets", {})


def get_template_csv(dataset_type: str, mapping_path: Path = DEFAULT_MAPPING_PATH) -> str:
    """Return a downloadable CSV header + sample row template for `dataset_type`."""
    datasets = load_mapping_config(mapping_path)
    if dataset_type not in datasets:
        raise IngestionError(f"Unsupported dataset_type '{dataset_type}'.")
    cols = datasets[dataset_type]["required"]
    sample_rows = {
        "positions": "POS-000001,2026-12-04,PRD-001,CP-001,500000.00,260000.00,250000.00,USD,ACTIVE",
        "products": "PRD-001,US Large Cap Equity Swap,Equities,USD",
        "counterparties": "CP-001,JPMorgan Chase Bank NA,AA-,US",
        "risk_limits": "PRD-001,30000000.00",
        "fx_rates": "2026-12-04,EUR,USD,1.0850",
    }
    header = ",".join(cols)
    sample = sample_rows.get(dataset_type, "")
    return f"{header}\n{sample}\n" if sample else f"{header}\n"


def parse_tabular_bytes(file_name: str, raw_bytes: bytes) -> pd.DataFrame:
    """Read CSV or XLSX bytes into a raw DataFrame without silently dropping nulls."""
    ext = Path(file_name).suffix.lower()
    buf = io.BytesIO(raw_bytes)
    try:
        if ext == ".csv":
            df = pd.read_csv(buf, dtype=str, keep_default_na=True)
        elif ext in (".xlsx", ".xlsm"):
            df = pd.read_excel(buf, dtype=str, keep_default_na=True)
        else:
            raise IngestionError(
                f"Unsupported file format '{ext}' for '{file_name}'. Upload .csv or .xlsx."
            )
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(f"Could not parse '{file_name}': {exc}") from exc

    if df.empty and len(df.columns) == 0:
        raise IngestionError(f"File '{file_name}' is empty.")
    return df


def map_and_validate_columns(
    df: pd.DataFrame,
    dataset_type: str,
    mapping_path: Path = DEFAULT_MAPPING_PATH,
) -> pd.DataFrame:
    """Apply mapping.yaml aliases and reject files missing required columns."""
    datasets = load_mapping_config(mapping_path)
    if dataset_type not in datasets:
        raise IngestionError(
            f"Unknown dataset type '{dataset_type}'. Expected one of: {', '.join(sorted(datasets))}."
        )

    spec = datasets[dataset_type]
    required: list[str] = spec["required"]
    aliases: dict[str, list[str]] = spec.get("aliases", {})

    alias_lookup: dict[str, str] = {}
    for canonical in required:
        alias_lookup[canonical.lower()] = canonical
        for alt in aliases.get(canonical, []):
            alias_lookup[str(alt).strip().lower()] = canonical

    rename_map: dict[str, str] = {}
    received_cols = [str(c).strip() for c in df.columns]
    for orig_col, clean_col in zip(df.columns, received_cols):
        canonical = alias_lookup.get(clean_col.lower())
        if canonical and canonical not in rename_map.values():
            rename_map[orig_col] = canonical

    mapped_df = df.rename(columns=rename_map)
    missing = [col for col in required if col not in mapped_df.columns]
    if missing:
        raise IngestionError(
            f"Missing required columns for '{dataset_type}': {', '.join(missing)}. "
            f"Received columns: {', '.join(received_cols) or '(none)'}."
        )

    # Preserve exact required column order and track 1-based data row number
    out = mapped_df[required].copy()
    out["source_row_number"] = range(1, len(out) + 1)
    return out


def _to_float_or_none(val: Any) -> float | None:
    if val is None or pd.isna(val):
        return None
    txt = str(val).strip()
    if txt == "":
        return None
    try:
        return float(txt.replace(",", ""))
    except ValueError:
        return None


def _to_str_or_none(val: Any) -> str | None:
    if val is None or pd.isna(val):
        return None
    txt = str(val).strip()
    return txt if txt != "" else None


def ingest_bytes(
    conn: sqlite3.Connection,
    dataset_type: str,
    file_name: str,
    raw_bytes: bytes,
    loaded_by: str = "ui_upload",
    mapping_path: Path = DEFAULT_MAPPING_PATH,
) -> dict[str, Any]:
    """Parse, validate columns, and idempotently load a dataset into SQLite."""
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    raw_df = parse_tabular_bytes(file_name, raw_bytes)
    mapped_df = map_and_validate_columns(raw_df, dataset_type, mapping_path=mapping_path)

    # Idempotency check 1: exact same file SHA-256 already loaded and active
    existing_load = conn.execute(
        "SELECT load_id, row_count, loaded_at FROM load_runs WHERE dataset_type = ? AND sha256 = ? LIMIT 1;",
        (dataset_type, sha256),
    ).fetchone()
    if existing_load:
        load_id_existing = existing_load[0]
        still_present = True
        if dataset_type == "positions":
            cnt = conn.execute(
                "SELECT COUNT(*) FROM stg_positions WHERE load_id = ?;",
                (load_id_existing,),
            ).fetchone()[0]
            still_present = cnt > 0
        if still_present:
            return {
                "status": "already_loaded",
                "load_id": load_id_existing,
                "dataset_type": dataset_type,
                "file_name": file_name,
                "sha256": sha256,
                "row_count": int(existing_load[1]),
                "loaded_at": existing_load[2],
            }

    load_id = f"LOAD-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    loaded_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row_count = len(mapped_df)
    as_of_scope: str | None = None

    if dataset_type == "positions":
        rows_to_insert: list[tuple] = []
        valid_dates: set[str] = set()
        for row in mapped_df.itertuples(index=False):
            as_of = _to_str_or_none(row.as_of_date)
            if as_of:
                valid_dates.add(as_of)
            rows_to_insert.append(
                (
                    _to_str_or_none(row.position_id),
                    as_of,
                    _to_str_or_none(row.product_id),
                    _to_str_or_none(row.counterparty_id),
                    _to_float_or_none(row.notional),
                    _to_float_or_none(row.market_value),
                    _to_float_or_none(row.exposure),
                    _to_str_or_none(row.currency),
                    _to_str_or_none(row.status),
                    load_id,
                    int(row.source_row_number),
                )
            )

        # Idempotency per as_of_date: replace existing staging/fact/quarantine for incoming dates
        if valid_dates:
            placeholders = ",".join("?" for _ in valid_dates)
            date_params = sorted(valid_dates)
            as_of_scope = f"{date_params[0]}..{date_params[-1]}" if len(date_params) > 1 else date_params[0]
            conn.execute(f"DELETE FROM fact_positions WHERE as_of_date IN ({placeholders});", date_params)
            conn.execute(f"DELETE FROM quarantine_positions WHERE as_of_date IN ({placeholders});", date_params)
            conn.execute(f"DELETE FROM stg_positions WHERE as_of_date IN ({placeholders});", date_params)

        conn.executemany(
            """
            INSERT INTO stg_positions (
                position_id, as_of_date, product_id, counterparty_id,
                notional, market_value, exposure, currency, status,
                load_id, source_row_number
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            rows_to_insert,
        )

    elif dataset_type == "products":
        prod_rows = [
            (
                _to_str_or_none(r.product_id),
                _to_str_or_none(r.product_name),
                _to_str_or_none(r.asset_class),
                (_to_str_or_none(r.currency) or "").upper(),
            )
            for r in mapped_df.itertuples(index=False)
        ]
        conn.executemany(
            """
            INSERT INTO dim_product (product_id, product_name, asset_class, currency)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(product_id) DO UPDATE SET
                product_name = excluded.product_name,
                asset_class  = excluded.asset_class,
                currency     = excluded.currency;
            """,
            prod_rows,
        )

    elif dataset_type == "counterparties":
        cpty_rows = [
            (
                _to_str_or_none(r.counterparty_id),
                _to_str_or_none(r.counterparty_name),
                (_to_str_or_none(r.rating) or "").upper(),
                (_to_str_or_none(r.country) or "").upper(),
            )
            for r in mapped_df.itertuples(index=False)
        ]
        conn.executemany(
            """
            INSERT INTO dim_counterparty (counterparty_id, counterparty_name, rating, country)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(counterparty_id) DO UPDATE SET
                counterparty_name = excluded.counterparty_name,
                rating            = excluded.rating,
                country           = excluded.country;
            """,
            cpty_rows,
        )

    elif dataset_type == "risk_limits":
        lim_rows = [
            (_to_str_or_none(r.product_id), _to_float_or_none(r.limit_amount))
            for r in mapped_df.itertuples(index=False)
        ]
        conn.executemany(
            """
            INSERT INTO risk_limits (product_id, limit_amount)
            VALUES (?, ?)
            ON CONFLICT(product_id, effective_from) DO UPDATE SET
                limit_amount = excluded.limit_amount;
            """,
            lim_rows,
        )

    elif dataset_type == "fx_rates":
        fx_rows = []
        fx_dates: set[str] = set()
        for r in mapped_df.itertuples(index=False):
            dt_str = _to_str_or_none(r.as_of_date)
            if dt_str:
                fx_dates.add(dt_str)
            fx_rows.append(
                (
                    dt_str,
                    (_to_str_or_none(r.from_currency) or "").upper(),
                    (_to_str_or_none(r.to_currency) or "").upper(),
                    _to_float_or_none(r.rate),
                )
            )
        if fx_dates:
            sorted_d = sorted(fx_dates)
            as_of_scope = f"{sorted_d[0]}..{sorted_d[-1]}" if len(sorted_d) > 1 else sorted_d[0]
        conn.executemany(
            """
            INSERT INTO fx_rates (as_of_date, from_currency, to_currency, rate)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(as_of_date, from_currency, to_currency) DO UPDATE SET
                rate = excluded.rate;
            """,
            fx_rows,
        )

    conn.execute(
        """
        INSERT INTO load_runs (
            load_id, file_name, dataset_type, sha256, row_count, as_of_date_scope, loaded_by, loaded_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
        """,
        (load_id, file_name, dataset_type, sha256, row_count, as_of_scope, loaded_by, loaded_at),
    )
    conn.commit()

    return {
        "status": "loaded",
        "load_id": load_id,
        "dataset_type": dataset_type,
        "file_name": file_name,
        "sha256": sha256,
        "row_count": row_count,
        "as_of_date_scope": as_of_scope,
        "loaded_by": loaded_by,
        "loaded_at": loaded_at,
    }


def infer_dataset_type_from_filename(file_path: Path) -> str | None:
    """Infer dataset type from inbox filename prefix."""
    stem = file_path.stem.lower()
    for prefix in ("products", "counterparties", "risk_limits", "fx_rates", "positions"):
        if stem.startswith(prefix):
            return prefix
    return None


def scan_inbox_folder(
    conn: sqlite3.Connection,
    inbox_dir: Path = DEFAULT_INBOX_DIR,
    loaded_by: str = "inbox_watcher",
    archive_processed: bool = True,
) -> list[dict[str, Any]]:
    """Scan inbox/ for CSV/XLSX feeds in dependency order (dims -> fx -> positions)."""
    inbox_dir.mkdir(parents=True, exist_ok=True)
    processed_dir = inbox_dir / "processed"
    rejected_dir = inbox_dir / "rejected"
    if archive_processed:
        processed_dir.mkdir(parents=True, exist_ok=True)
        rejected_dir.mkdir(parents=True, exist_ok=True)

    candidates = [
        p
        for p in sorted(inbox_dir.iterdir())
        if p.is_file() and p.suffix.lower() in (".csv", ".xlsx", ".xlsm")
    ]

    order_rank = {"products": 1, "counterparties": 2, "risk_limits": 3, "fx_rates": 4, "positions": 5}
    ordered = sorted(
        candidates,
        key=lambda p: (order_rank.get(infer_dataset_type_from_filename(p) or "", 99), p.name),
    )

    results: list[dict[str, Any]] = []
    for file_path in ordered:
        dataset_type = infer_dataset_type_from_filename(file_path)
        if not dataset_type:
            results.append(
                {
                    "status": "ignored",
                    "file_name": file_path.name,
                    "detail": "Filename must start with products, counterparties, risk_limits, fx_rates, or positions.",
                }
            )
            continue

        raw_bytes = file_path.read_bytes()
        try:
            res = ingest_bytes(
                conn,
                dataset_type=dataset_type,
                file_name=file_path.name,
                raw_bytes=raw_bytes,
                loaded_by=loaded_by,
            )
            results.append(res)
            if archive_processed and res.get("status") in ("loaded", "already_loaded"):
                shutil.move(str(file_path), str(processed_dir / file_path.name))
        except (IngestionError, sqlite3.Error) as exc:
            results.append(
                {
                    "status": "error",
                    "dataset_type": dataset_type,
                    "file_name": file_path.name,
                    "detail": str(exc),
                }
            )
            if archive_processed:
                shutil.move(str(file_path), str(rejected_dir / file_path.name))

    return results
