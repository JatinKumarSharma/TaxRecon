"""Synthetic demo ledger, sample downloads and showcase metrics."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from taxrecon.services.reconcile import run_reconcile

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
SHOWCASE_PATH = Path(__file__).resolve().parent / "showcase.json"

DEMO_PERIOD = "2026-10"
DEMO_REGISTER_NAME = "taxrecon-demo-register.csv"
DEMO_GSTR2B_NAME = "taxrecon-demo-gstr2b.json"


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Expected a JSON object in {path.name}")
    return cast(dict[str, Any], data)


@lru_cache(maxsize=1)
def demo_manifest() -> dict[str, Any]:
    return _read_json(FIXTURES_DIR / "manifest.json")


@lru_cache(maxsize=1)
def demo_register_bytes() -> bytes:
    return (FIXTURES_DIR / "register.csv").read_bytes()


@lru_cache(maxsize=1)
def demo_gstr2b_bytes() -> bytes:
    return (FIXTURES_DIR / "gstr2b.json").read_bytes()


def run_demo() -> dict[str, Any]:
    """Run the real reconciliation pipeline against the bundled synthetic fixtures."""
    manifest = demo_manifest()
    result = run_reconcile(
        register_bytes=demo_register_bytes(),
        register_filename=DEMO_REGISTER_NAME,
        gstr2b_bytes=demo_gstr2b_bytes(),
        gstr2b_filename=DEMO_GSTR2B_NAME,
        period=str(manifest["period"]),
        demo=True,
    )
    result["demo_meta"] = {"name": manifest["org_name"], "synthetic": True}
    return result


def demo_sample(kind: str) -> tuple[bytes, str, str] | None:
    """Return (content, media_type, filename) for a downloadable demo sample."""
    if kind == "register.csv":
        return demo_register_bytes(), "text/csv; charset=utf-8", DEMO_REGISTER_NAME
    if kind == "gstr2b.json":
        return demo_gstr2b_bytes(), "application/json", DEMO_GSTR2B_NAME
    return None


@lru_cache(maxsize=1)
def showcase_metrics() -> dict[str, Any]:
    return _read_json(SHOWCASE_PATH)
