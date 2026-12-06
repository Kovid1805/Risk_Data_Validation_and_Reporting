"""Build a self-contained static GitHub Pages bundle in `site/`."""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from run_pipeline import run_pipeline  # noqa: E402


def _build_scenario_bundle(demo_data_dest: Path, sample_rows: int, clean_data: bool) -> None:
    """Generate and snapshot one static scenario bundle (`dirty` or `clean`)."""
    exports_dest = demo_data_dest / "exports"
    templates_dest = demo_data_dest / "templates"
    exports_dest.mkdir(parents=True, exist_ok=True)
    templates_dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_file = tmp_path / "pages.db"
        exp_dir = tmp_path / "reports"
        manifest_file = tmp_path / "injected_issues.json"

        run_pipeline(
            db_path=str(db_file),
            export_dir=str(exp_dir),
            rows=sample_rows,
            clean_data=clean_data,
            manifest_path=manifest_file,
        )

        app = create_app(db_path=db_file, export_dir=exp_dir, demo_mode=True)
        client = TestClient(app)
        login_res = client.post("/api/auth/login", json={"username": "admin", "password": "Admin!Risk2026"})
        login_res.raise_for_status()

        meta = client.get("/api/metadata").json()
        dashboard = client.get("/api/dashboard").json()
        admin_rules = client.get("/api/admin/rules").json()
        dq_trends = client.get("/api/dq-trends").json()

        dq_drilldowns: dict[str, dict] = {}
        for i in range(1, 12):
            cid = f"DQ{i:02d}"
            dq_drilldowns[cid] = client.get(f"/api/dq-drilldown/{cid}?page=1&page_size=200").json()

        product_trends: dict[str, dict] = {}
        for prod in meta.get("products", []):
            pid = prod["product_id"]
            resp = client.get(f"/api/product-trend/{pid}")
            if resp.status_code == 200:
                product_trends[pid] = resp.json()

        # Precompute product-day exposure table for client-side date comparison & date switching
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        prod_day_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT as_of_date, product_id, product_name, asset_class, product_currency,
                       position_count, total_exposure
                FROM v_exposure_by_product_day
                ORDER BY as_of_date ASC, product_id ASC;
                """
            ).fetchall()
        ]
        conn.close()

        for exp_file in exp_dir.iterdir():
            if exp_file.is_file():
                shutil.copy2(exp_file, exports_dest / exp_file.name)

        for tpl_file in (ROOT / "templates").glob("*.csv"):
            target_name = tpl_file.name.replace("_template.csv", ".csv")
            shutil.copy2(tpl_file, templates_dest / target_name)

    (demo_data_dest / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (demo_data_dest / "dashboard.json").write_text(json.dumps(dashboard), encoding="utf-8")
    (demo_data_dest / "admin_rules.json").write_text(json.dumps(admin_rules), encoding="utf-8")
    (demo_data_dest / "dq_trends.json").write_text(json.dumps(dq_trends), encoding="utf-8")
    (demo_data_dest / "dq_drilldowns.json").write_text(json.dumps(dq_drilldowns), encoding="utf-8")
    (demo_data_dest / "product_trends.json").write_text(json.dumps(product_trends), encoding="utf-8")
    (demo_data_dest / "product_day_series.json").write_text(json.dumps(prod_day_rows), encoding="utf-8")


def build_pages_site(output_dir: Path, sample_rows: int = 5_000) -> Path:
    """Assemble static HTML/CSS/JS, JSON data snapshots, and report exports into `output_dir`."""
    static_src = ROOT / "static"
    static_dest = output_dir / "static"

    if output_dir.exists():
        shutil.rmtree(output_dir)

    _build_scenario_bundle(static_dest / "demo_data", sample_rows=sample_rows, clean_data=False)
    _build_scenario_bundle(static_dest / "demo_data_clean", sample_rows=sample_rows, clean_data=True)

    # Copy frontend assets with relative paths & static-mode bootstrap script
    shutil.copy2(static_src / "styles.css", static_dest / "styles.css")
    shutil.copy2(static_src / "app.js", static_dest / "app.js")

    html = (static_src / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="/static/styles.css"', 'href="static/styles.css"')
    html = html.replace('src="/static/app.js"', 'src="static/app.js"')
    html = html.replace('href="/api/export/', 'href="static/demo_data/exports/')
    html = html.replace('href="/api/templates/', 'href="static/demo_data/templates/')
    html = html.replace(
        '<script src="static/app.js"></script>',
        '<script>window.STATIC_PAGES_MODE = true;</script>\n  <script src="static/app.js"></script>',
    )
    (output_dir / "index.html").write_text(html, encoding="utf-8")
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages bundle.")
    parser.add_argument("--output", default="site", help="Output directory (default: site).")
    parser.add_argument("--rows", type=int, default=5_000, help="Sample rows to bundle.")
    args = parser.parse_args()
    dest = build_pages_site(Path(args.output), sample_rows=args.rows)
    print(f"Built static GitHub Pages bundle at {dest}")


if __name__ == "__main__":
    main()
