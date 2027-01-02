"""``taxrecon-ops`` — operator command line (plan 05 P3-03, §18.2).

Currently ships ``gate run``; the backup/restore/purge/reset-demo/stats
commands arrive with P7-06. Runs from a repository checkout (the gold set
and prompts live there). Exit codes for ``gate run``: 0 = gate bars met,
1 = below the bars, 2 = infrastructure error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from taxrecon.gate import GateError, GateReport, run_gate, write_gate_report, write_report
from taxrecon.llm.adapters.groq import GroqAdapter
from taxrecon.llm.adapters.ollama import OllamaAdapter
from taxrecon.llm.adapters.openai_compat import OpenAICompatAdapter
from taxrecon.llm.base import LLMProvider
from taxrecon.llm.registry import ModelEntry, RegistryError, load_registry


def _entry_request_model(entry: ModelEntry) -> str:
    if entry.provider == "ollama":
        if entry.ollama_tag is None:
            raise RegistryError(f"registry entry {entry.id!r} has no ollama_tag")
        return entry.ollama_tag
    if entry.api_model_id is None:
        raise RegistryError(f"registry entry {entry.id!r} has no api_model_id")
    return entry.api_model_id


def _build_adapter(
    args: argparse.Namespace, entry: ModelEntry
) -> tuple[LLMProvider | None, int | None]:
    if entry.provider == "groq":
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
    if entry.provider == "ollama":
        return OllamaAdapter(args.base_url or "http://127.0.0.1:11434", edition="self_host"), None
    if entry.provider == "openai_compat":
        if not args.base_url:
            print(
                json.dumps(
                    {
                        "error": "invalid_arguments",
                        "detail": "--base-url is required for openai_compat models",
                    }
                ),
                file=sys.stderr,
            )
            return None, 2
        gateway_key = os.environ.get("OPENAI_COMPAT_API_KEY", "").strip() or None
        allowlist = [item for item in (args.allowlist or "").split(",") if item.strip()]
        return (
            OpenAICompatAdapter(
                args.base_url, gateway_key, edition="self_host", allowlist=allowlist
            ),
            None,
        )
    print(
        json.dumps(
            {"error": "invalid_arguments", "detail": f"unsupported provider {entry.provider!r}"}
        ),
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


async def _run(adapter: LLMProvider, args: argparse.Namespace, entry: ModelEntry) -> GateReport:
    try:
        return await run_gate(
            adapter,
            model=_entry_request_model(entry),
            report_model=entry.id,
            provider_name=entry.provider,
            price_in_usd_per_mtok=entry.price_in_usd_per_mtok,
            price_out_usd_per_mtok=entry.price_out_usd_per_mtok,
            timeout_s=60.0 if entry.provider == "ollama" else 30.0,
            delay_between_cases=args.delay_between_cases,
        )
    finally:
        await _close(adapter)


def _cmd_gate_run(args: argparse.Namespace) -> int:
    try:
        registry = load_registry()
    except RegistryError as exc:
        print(
            json.dumps({"error": "invalid_registry", "detail": str(exc)}),
            file=sys.stderr,
        )
        return 2
    entry = registry.maybe_get(args.model)
    if entry is None:
        print(
            json.dumps(
                {
                    "error": "unknown_model",
                    "detail": f"no registry entry with id {args.model!r}; "
                    f"known ids: {', '.join(registry.ids())}",
                }
            ),
            file=sys.stderr,
        )
        return 2

    adapter, error = _build_adapter(args, entry)
    if adapter is None:
        assert error == 2
        return 2

    try:
        report = asyncio.run(_run(adapter, args, entry))
    except GateError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.message}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error": "gate_error",
                    "detail": f"{type(exc).__name__}: {exc}",
                    "run_id": uuid4().hex,
                }
            ),
            file=sys.stderr,
        )
        return 2

    mapping = report.to_mapping()
    if args.out:
        write_report(mapping, Path(args.out))
    elif not args.no_write:
        written = write_gate_report(
            report,
            reports_dir=Path(args.reports_dir) if args.reports_dir else None,
        )
        print(json.dumps({"written_to": str(written)}), file=sys.stderr)
    json.dump(mapping, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if report.meets_bar else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="taxrecon-ops",
        description="TaxRecon operator commands (plan 05).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    gate = subparsers.add_parser("gate", help="model compatibility gate")
    gate_sub = gate.add_subparsers(dest="gate_command", required=True)
    run = gate_sub.add_parser(
        "run",
        help="run the full gold-v2 diagnosis gate on a registry model",
    )
    run.add_argument("--model", required=True, help="registry entry id (e.g. gpt-oss-120b)")
    run.add_argument(
        "--base-url",
        default=None,
        help="loopback Ollama URL (default http://127.0.0.1:11434), "
        "or the openai_compat base URL (required for openai_compat)",
    )
    run.add_argument(
        "--allowlist",
        default="",
        help="comma-separated IP/CIDR allow-list for an openai_compat gateway",
    )
    run.add_argument(
        "--reports-dir",
        default=None,
        help="override evals/reports/models as the report destination",
    )
    run.add_argument("--out", help="write the JSON report to this exact path")
    run.add_argument(
        "--no-write", action="store_true", help="print to stdout without writing a file"
    )
    run.add_argument(
        "--delay-between-cases",
        type=float,
        default=0.0,
        help="seconds to wait between gold cases (for quota-limited free plans; "
        "the Groq free plan sustains roughly one call per 10 seconds)",
    )
    run.set_defaults(func=_cmd_gate_run)

    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.error("unsupported command")
    result = func(args)
    assert isinstance(result, int)
    return result


if __name__ == "__main__":
    sys.exit(main())
