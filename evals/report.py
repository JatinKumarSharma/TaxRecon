"""Gate report builder for the eval harness (P3-03, plan 05 §18.2).

The implementation lives in :mod:`taxrecon.gate` (packaged in the wheel so
``taxrecon-ops gate run --model <id>`` works from an installed build); this
module re-exports it for the maintainer path (``python -m evals.run_gate``)
so there is exactly one code path and one report format.

Reports land in ``evals/reports/models/<provider>-<model>-<date>.json`` with
the gold-set version, gold-set sha256, date and the §18.2 metrics; maintainers
commit the file for each evaluated model at P3-04.
"""

from __future__ import annotations

from typing import Any

from taxrecon.gate import (
    GateReport,
    default_reports_dir,
    report_filename,
    safe_component,
    write_gate_report,
    write_report,
)

__all__ = [
    "GateReport",
    "build_gate_report",
    "default_reports_dir",
    "report_filename",
    "safe_component",
    "write_gate_report",
    "write_report",
]


def build_gate_report(report: GateReport) -> dict[str, Any]:
    """Build the JSON-serializable report mapping from a gate run."""
    return report.to_mapping()
