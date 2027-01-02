# TaxRecon

GST input tax credit (ITC) reconciliation that shows its work. TaxRecon compares a purchase
register against a GSTR-2B export and puts every line into a reviewable bucket, with the rule,
score, flags and raw source rows behind each decision.

**Live demo:** <https://taxrecon-gamma.vercel.app/> — synthetic ledger at [`/demo`](https://taxrecon-gamma.vercel.app/demo),
file upload at [`/reconcile`](https://taxrecon-gamma.vercel.app/reconcile).

> This is an engine-only, pre-alpha build and not tax or legal advice. It is a focused demo of
> the deterministic reconciliation engine, not the full product described in [`docs/`](docs/).

## What is live

| Shipped in the hosted demo | Not shipped yet |
|---|---|
| Purchase-register parser: CSV and XLSX | LLM diagnosis and follow-up drafting |
| GSTR-2B parser: JSON (`b2b` and `cdnr` records) | Accounts, persistence and audit trail |
| Deterministic matching: T0 exact, T1 key variant, T2 fuzzy | T3 carry-forward, IMS actions and PDF bill parsing |
| Row-level buckets, explanations, flags and exports | GSTR-2B Excel ingestion |
| Synthetic demo ledger with reproducible counts | Statutory deadline and interest calculations |

The hosted build is a static React SPA (`frontend/`) plus one stateless Python Vercel Function
(`api/index.py`) running the real engine in `src/taxrecon/`. Uploaded files are processed in
memory for a single response; there is no database, login, stored upload, or AI model call. The
synthetic demo uses invented suppliers, GSTINs and invoices; its parsers, matcher and
explanations are the same code paths used for uploads.

### API

All errors use one envelope: `{"error": {"code", "message", "details", "request_id"}}`.

| Method and path | Purpose |
|---|---|
| `GET /api/v1/health` | Service status and version |
| `POST /api/v1/reconcile` | Multipart upload: `register_file` (`.csv` or `.xlsx`), `gstr2b` (`.json`), optional `period` (`YYYY-MM`). 5 MB per file |
| `GET /api/v1/demo/run` | Run the deterministic synthetic ledger (October 2026) |
| `GET /api/v1/demo/files/{register.csv\|gstr2b.json}` | Download the synthetic sample inputs |
| `GET /api/v1/showcase/metrics` | Eval-gate numbers read from the committed report |

The repository also adds `POST /api/v1/snapshots` for the persistent snapshot store (P1-02
below), `GET /api/v1/snapshots/template/{kind}` serving sample uploads for `register` (CSV)
and `gstr2b` (JSON) (P1-04), and the DB-backed run pipeline (P1-07): `POST /api/v1/runs`
queues a reconciliation over the period's latest snapshots (`202` + run id; `409
run_in_progress` while a run is queued or running), a DB job worker claims and executes it
(per-org Postgres advisory lock, lease + retry, stale leases re-queued at boot), and
`GET /api/v1/runs/{id}` and `GET /api/v1/runs/{id}/results` expose status, bucket/tier
summary and line-level results. Exports (P1-08) come from the same router:
`GET /api/v1/runs/{id}/export?kind=buckets|exceptions&format=xlsx|csv` downloads the run's
bucket workbook (a Summary sheet plus one sheet per bucket, plus Duplicates) or the exceptions
list; amounts use Indian ₹ grouping (e.g. `₹1,23,45,678.90`). These routers are
not registered inside the stateless Vercel function (detected via the `VERCEL` environment
variable), so the demo exposes no database-backed routes.

## Measured, not asserted

The landing page reads its numbers from `/api/v1/showcase/metrics`, which is generated from the
committed report [`evals/reports/engine-spike.json`](evals/reports/engine-spike.json) (measured
2026-12-28). The engine is gated in CI on a larger gold set since 2026-12-31, and on the
re-labelled gold-v2 since 2027-01-01
([`evals/reports/latest.json`](evals/reports/latest.json), task P1-09):

- **269** synthetic gold cases — **226 train (146 match + 80 diagnosis) + 21 frozen match-holdout + 22 frozen diagnosis-holdout**
  (`evals/gold_set/gold-v2.jsonl`, deterministic, byte-stable, `evals/gold_set/make_gold_v2.py`); the gate
  evaluates the **train** split's match cases only and the holdout is never used to tune the engine
- The train split carries **115** expected register ↔ GSTR-2B pairs
- **115 / 115** pairs matched, **auto-tier false matches 0** (T0/T1, hard bar), assisted-tier
  (T2) precision **1.0**, overall recall **1.0**, every gated slice ≥ 0.80 (all at 1.0)
- Gate thresholds: auto false matches = 0, assisted precision ≥ 0.995, recall ≥ 0.97,
  per-slice recall floor 0.80 (slices with ≥ 3 expected pairs) — **PASS** (runs in CI on every push,
  `.github/workflows/ci.yml`)
- Both free Groq candidates were gate-measured on the diagnosis gold on 2027-01-02 and fell below
  the bars (`gpt-oss-120b`: schema_valid 1.0 / accuracy 0.625 / abstain 0.3; `gpt-oss-20b`:
  0.9125 / 0.5 / 0.1; reports committed under `evals/reports/models/`), so the hosted launch records
  **engine-only + precomputed demo diagnoses** — no platform model is currently `supported`
  (registry: both candidates `compatible_warning`, see `registry/models.yaml`)
- Comparison with the naive key-normalised Excel baseline
  ([`evals/reports/baseline-comparison.json`](evals/reports/baseline-comparison.json)): baseline **88/115**
  pairs matched (recall 0.77), precision 0.86, **14 false matches** — the engine's T1/T2 machinery and
  doc-type separation are what Excel cannot do

The gold-v1 historical record (160 cases, 132/132 pairs, precision 1.0, recall 1.0, 0 false
matches on 2026-12-31) is superseded by gold-v2, whose amendment-pairing semantics change what
the correct answer is for amendment rows. The gold-v1 files (`gold-v1.jsonl`, `schema-v1.json`,
`validate_gold_set.py`) remain for reference and are no longer gated in CI.

The spike report remains as the historical record of the original 50-case set:

- **50** synthetic gold cases, **39** expected register ↔ GSTR-2B pairs
- **39 / 39** pairs matched, precision **1.0**, recall **1.0**, **0** false matches

This is an execution-contract check on synthetic gold sets for the T0–T3 matcher. It does
not measure tax correctness, real-client accuracy, question quality, or production latency.
The gold set includes **102 diagnosis cases** (80 train: 7 per cause across the ten causes
+ 10 `insufficient_evidence`, labelled per the evidence rules in
[`evals/gold_set/LABELLING.md`](evals/gold_set/LABELLING.md), plus a frozen 22-case holdout).
The deterministic diagnosis pre-pass gates them in CI (`evals/run_diagnosis_prepass.py`,
P4-03): **100% exact** on both the train split (84 labels) and the frozen holdout
(23 labels), bar ≥ 95%; the model gate runs on the train split only. Evidence-visible
corroboration: `evals/reports/diagnosis_prepass.json`.

The diagnosis agent is wired end to end (P4-04): an exception is diagnosed by the
pre-pass without a model call whenever the evidence proves a cause; everything else
goes to the model through the organisation's configured provider (BYOK, or the
operator-funded platform key when enabled) with schema-validated, citation-checked
output — parked `failed` with the provider's error code, never a guessed label,
never a wiped human override. Every diagnosis also carries a decision card (P4-05):
deterministic §8.3 recommendation, deadlines, section 50(3) interest from the
utilisation date, citations and the "not tax advice" line — persisted with the
verdict, computed without any model. No model is currently `supported` (see the
gate bars above), so the hosted launch records engine-only with precomputed
diagnoses.

### Synthetic demo ledger

`src/taxrecon/demo/fixtures/` holds 15 register lines and 13 GSTR-2B lines for October 2026
(19 reconciled rows: 7 matched, 2 matched with tax-head difference, 3 open, 3 missing in
register, 3 ambiguous, 1 RCM excluded; 12 exceptions; ₹89,498.00 taxable value eligible in
this pass). Regenerate the fixtures byte-for-byte with:

```sh
python scripts/make_demo_data.py
```

## Development

Requires Python 3.12+ and Node 24. The hosted Vercel function is stateless and needs no database,
queue or secrets. The repository also contains the P1-01/P1-02 persistence layer (SQLAlchemy 2.x,
Alembic, psycopg 3, immutable snapshot storage): SQLite under `TAXRECON_DATA_DIR` by default, or
Postgres via `DATABASE_URL`.

```sh
# Backend (from the repo root)
uv sync                                             # or use system Python with the deps installed
PYTHONPATH=src python -m uvicorn taxrecon.main:app --host 127.0.0.1 --port 8000

# Frontend (second terminal)
cd frontend
npm ci
npm run dev                                         # http://127.0.0.1:5173, proxies /api to :8000
```

Checks (same commands CI runs in [`.github/workflows/ci.yml`](.github/workflows/ci.yml)):

```sh
python -m ruff check . && python -m ruff format --check .
python -m mypy
PYTHONPATH=src python -m pytest tests -q
python evals/validate_gold.py
PYTHONPATH=src python -m evals.run_engine_eval --gate
PYTHONPATH=src python -m evals.run_diagnosis_prepass --gate
node scripts/check_docs.mjs

cd frontend && npm run lint && npm run typecheck && npm run build
```

On Windows, `PYTHONPATH=src` is `$env:PYTHONPATH='src'` in PowerShell, and the local `.venv`
interpreter may be blocked by Application Control policy; system Python works.

### Database foundation (P1-01)

The schema is host-neutral: SQLite (WAL) is the default local/self-host database, and
`DATABASE_URL` selects Postgres. Alembic owns the schema; `0001_foundation` creates `orgs`,
`snapshots`, `invoice_lines`, `recon_runs`, `matches`, `jobs` and `app_meta`, with append-only
triggers on `snapshots` for both dialects.

```sh
PYTHONPATH=src python -m alembic upgrade head
PYTHONPATH=src python -m alembic downgrade base

# Optional Postgres parity check (Postgres 16 on 127.0.0.1:55432)
docker compose -f docker-compose.postgres.yml up -d --wait
DATABASE_URL=postgresql+psycopg://taxrecon:taxrecon@127.0.0.1:55432/taxrecon_test \
  TAXRECON_TEST_POSTGRES_URL=$DATABASE_URL PYTHONPATH=src python -m pytest tests -q
docker compose -f docker-compose.postgres.yml down
```

The snapshot store (`src/taxrecon/services/snapshots.py`, `POST /api/v1/snapshots`) stores each
upload once by SHA-256 under `TAXRECON_DATA_DIR/snapshots/<org_id>/<sha256>` on self-host, or as
gzip-compressed bytes in `snapshots.raw_bytes` when `TAXRECON_EDITION=hosted`. Duplicate uploads
for the same org, kind, period and hash return the existing snapshot without re-storing it;
oversize files return `upload_too_large`, and an org exceeding `LIMIT_STORAGE_PER_ORG_MB`
returns `storage_limit_reached`. Until accounts arrive (P6a), the endpoint uses one local
workspace organisation. The default limits are 50 MB per file with unlimited org storage on
self-host, and 5 MB per file with 25 MB per org on hosted.

The hosted Vercel demo does not run migrations or connect to a database.

## Deployment

Production runs on Vercel at <https://taxrecon-gamma.vercel.app/>.

- `frontend/` builds to `frontend/dist/` and is served as static files.
- `api/index.py` exposes the FastAPI app as a Python 3.12 function. Vercel installs Python
  dependencies from `uv.lock`, so run `uv lock` after changing `pyproject.toml`. The function
  bundles `src/taxrecon/**` via `includeFiles` in `vercel.json` (code, YAML rules and demo
  fixtures).
- `vercel.json` rewrites `/api/(.*)` to the function before the SPA fallback, marks hashed
  assets immutable, sends `no-store` on API responses, and sets CSP and other security headers.
  The CSP allows Google Fonts styles/fonts and inline style attributes (used for decorative
  grids) only.

```sh
npx --yes vercel@latest deploy --prod --yes
```

This Vercel deployment intentionally does not implement the Render/Neon/GHCR architecture in
`docs/02-architecture.md` and `docs/04-deployment-and-editions.md`; see the delivery note in
[`docs/05-implementation-plan.md`](docs/05-implementation-plan.md). The free-tier hosting
assumptions (Render free image-backed service, deploy by GHCR digest through the deploy hook,
wake after idle, Neon Postgres readiness, `pg_dump` + private HF dataset upload, included
bandwidth) were measured in P0-09 and recorded in
[`evals/reports/hosting-spike.md`](evals/reports/hosting-spike.md); that spike used throwaway
resources and does not change the live Vercel demo.

## Repository map

```text
api/index.py                 Vercel Python function entry point
src/taxrecon/engine/         normalisation, GSTIN validation, T0-T3 matching, run report/exports
src/taxrecon/engine/parsers/ purchase-register CSV/XLSX and GSTR-2B JSON parsers
src/taxrecon/services/       reconcile orchestration, snapshot store, run service + job worker
src/taxrecon/demo/           synthetic fixtures, manifest and showcase metrics
src/taxrecon/api/            FastAPI routers, error envelope, request IDs
src/taxrecon/db/             SQLAlchemy models and SQLite/Postgres engine helpers
migrations/                  Alembic environment and 0001_foundation migration
frontend/src/                React SPA: landing, demo ledger, line detail, upload workspace
evals/                       gold sets v0/v1 (historical) and v2 (gate), validators, eval runner, reports
scripts/make_demo_data.py    deterministic synthetic fixture generator
tests/unit/                  backend unit and API tests
tests/test_architecture.py   org_id / tenant-index guards
```

## License

Apache-2.0. See [`LICENSE`](LICENSE) and [`SECURITY.md`](SECURITY.md).
