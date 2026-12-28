# TaxRecon

GST input tax credit (ITC) reconciliation for Indian freelancers and small businesses.
Full problem analysis, architecture, and the implementation plan live in [`docs/`](docs/).

Status: pre-alpha, under active development — see the phase tracker in
[`docs/05-implementation-plan.md`](docs/05-implementation-plan.md).
Live demo URL: _to be added when the hosted edition ships (P8)_.

## Development

Requires Python 3.12 (uv) and Node 24.

```sh
uv sync            # backend deps + dev deps
make lint          # ruff + frontend lint
make typecheck     # mypy + frontend typecheck
make test          # unit tests
make eval          # deterministic engine eval gate
make dev           # run the API locally on :8000
```
