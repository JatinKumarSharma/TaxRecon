"""Maintainer gate runner (plan 05 P3-03): full gold-v2 diagnosis gate.

Usage (from a repository checkout):

    python -m evals.run_gate --provider groq --model gpt-oss-120b \
        --price-in 0.15 --price-out 0.60
    python -m evals.run_gate --provider ollama --model qwen3-8b
    python -m evals.run_gate --provider openai_compat --model my-gateway \
        --base-url http://127.0.0.1:8080/v1 --allowlist 127.0.0.1/32

Keys come from the environment, never from files or chat:
``GROQ_API_KEY`` (groq via GroqAdapter), ``OPENAI_COMPAT_API_KEY`` (optional
bearer for a custom gateway). Prices are USD per million tokens (used only for
the estimated cost-per-100 figure; omit them to report cost as unknown).

The report is written to ``evals/reports/models/<provider>-<model>-<date>.json``
unless ``--out`` names a different path; ``--no-write`` prints to stdout only.
Exit codes: 0 = gate bars met, 1 = below the bars, 2 = infrastructure error
(missing key, gold set, invalid arguments).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from taxrecon.gate import GateError, run_gate, write_gate_report, write_report
from taxrecon.llm.adapters.groq import GroqAdapter
from taxrecon.llm.adapters.ollama import OllamaAdapter
from taxrecon.llm.adapters.openai_compat import OpenAICompatAdapter


def _build_adapter(args: argparse.Namespace):
    if args.provider == "groq":
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key:
            print(
                json.dumps(
                    {"error": "missing_env", "detail": "GROQ_API_KEY is not set in the environment"}
                ),
                file=sys.stderr,
            )
            return None, 2
        return GroqAdapter(key), None
    if args.provider == "ollama":
        return OllamaAdapter(args.base_url, edition="self_host"), None
    if args.provider == "openai_compat":
        if args.base_url is None:
            print(
                json.dumps(
                    {
                        "error": "invalid_arguments",
                        "detail": "--base-url is required for openai_compat",
                    }
                ),
                file=sys.stderr,
            )
            return None, 2
        key = os.environ.get("OPENAI_COMPAT_API_KEY", "").strip() or None
        allowlist = [item for item in (args.allowlist or "").split(",") if item.strip()]
        return (
            OpenAICompatAdapter(args.base_url, key, edition="self_host", allowlist=allowlist),
            None,
        )
    print(
        json.dumps({"error": "invalid_arguments", "detail": f"unknown provider {args.provider!r}"}),
        file=sys.stderr,
    )
    return None, 2


async def _close(adapter: Any) -> None:
    close_fn = getattr(adapter, "aclose", None)
    if close_fn is None:
        return
    outcome = close_fn()
    if asyncio.iscoroutine(outcome):
        await outcome


async def _run(adapter: Any, args: argparse.Namespace) -> Any:
    try:
        return await run_gate(
            adapter,
            model=args.model,
            provider_name=args.provider_name or args.provider,
            price_in_usd_per_mtok=args.price_in,
            price_out_usd_per_mtok=args.price_out,
            timeout_s=60.0 if args.provider == "ollama" else 30.0,
            delay_between_cases=args.delay_between_cases,
        )
    finally:
        await _close(adapter)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the full gold-v2 diagnosis gate against a provider."
    )
    parser.add_argument("--provider", required=True, choices=["groq", "openai_compat", "ollama"])
    parser.add_argument("--model", required=True, help="registry id (or ollama tag for ollama)")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:11434",
        help="loopback Ollama URL (default), or the openai_compat base URL",
    )
    parser.add_argument(
        "--allowlist",
        default="",
        help="comma-separated IP/CIDR allow-list for an openai_compat gateway",
    )
    parser.add_argument("--price-in", type=float, default=None, help="USD per million input tokens")
    parser.add_argument(
        "--price-out", type=float, default=None, help="USD per million output tokens"
    )
    parser.add_argument(
        "--out",
        help="write the JSON report to this path instead of the models folder",
    )
    parser.add_argument(
        "--no-write", action="store_true", help="print to stdout without writing a file"
    )
    parser.add_argument(
        "--provider-name", default="", help="override the provider name in the report"
    )
    parser.add_argument(
        "--delay-between-cases",
        type=float,
        default=0.0,
        help="seconds to wait between gold cases (for quota-limited free plans; "
        "the Groq free plan sustains roughly one call per 10 seconds)",
    )
    args = parser.parse_args(argv)
    if args.provider == "openai_compat" and args.base_url == "http://127.0.0.1:11434":
        print(
            json.dumps(
                {
                    "error": "invalid_arguments",
                    "detail": "--base-url must be passed explicitly for openai_compat",
                }
            ),
            file=sys.stderr,
        )
        return 2
    if (args.price_in is None) != (args.price_out is None):
        print(
            json.dumps(
                {
                    "error": "invalid_arguments",
                    "detail": "--price-in and --price-out must be passed together",
                }
            ),
            file=sys.stderr,
        )
        return 2

    adapter, error = _build_adapter(args)
    if adapter is None:
        assert error == 2
        return 2

    try:
        report = asyncio.run(_run(adapter, args))
    except GateError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.message}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(
            json.dumps({"error": "gate_error", "detail": f"{type(exc).__name__}: {exc}"}),
            file=sys.stderr,
        )
        return 2

    mapping = report.to_mapping()
    if args.out:
        write_report(mapping, Path(args.out))
    elif not args.no_write:
        write_gate_report(report)
    json.dump(mapping, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if report.meets_bar else 1


if __name__ == "__main__":
    sys.exit(main())
