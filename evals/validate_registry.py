"""Model registry validator for the `contract` CI job (plan 05 P3-05).

Loads ``registry/models.yaml`` exactly as the application does (through
``taxrecon.llm.registry.load_registry``) and prints a one-line summary.
Exits 1 with the reason when the registry is invalid; the tests in
``tests/unit/test_llm_registry.py`` exercise the same rules in-memory,
including seeded bad registries (supported without a passing gate, retired
without an existing replacement). A committed registry that violates the
rules fails this step and the registry test module in CI.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from taxrecon.llm.registry import RegistryError, load_registry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate the model registry (registry/models.yaml by default)."
    )
    parser.add_argument("--path", help="validate this file instead of the committed registry")
    args = parser.parse_args(argv)
    try:
        registry = load_registry(Path(args.path) if args.path else None)
    except RegistryError as exc:
        print(f"REGISTRY INVALID: {exc}", file=sys.stderr)
        return 1
    tiers: dict[str, int] = {}
    for entry in registry:
        tiers[entry.tier] = tiers.get(entry.tier, 0) + 1
    tiers_text = ", ".join(f"{tier}={count}" for tier, count in sorted(tiers.items()))
    print(f"REGISTRY OK: {len(registry.models)} models ({tiers_text})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
