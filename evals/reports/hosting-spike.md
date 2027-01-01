# Free-tier hosting spike (P0-09) — 2027-01-01

**Goal:** prove the riskiest hosting assumptions of ADR-0004/0014/0015 with throwaway resources before P8 depends on them: a Render free image-backed web service built from a GHCR image, a Neon free Postgres project, and a private Hugging Face dataset. All measurements were taken from the operator machine (Singapore-adjacent network, local IST) against the live services.

**Result: PASS.** ADR-0004 and ADR-0015 are confirmed without amendment; Q13/Q14 are resolved and the R17 fallback is not needed.

| Check | Measured | Target / result |
|---|---|---|
| Wake after ≥ 15 min idle | **31.09 s** from first request to `GET /api/v1/ready` 200 (four `502` responses while the instance booted, then 200; `/api/v1/health` 200 immediately after at 0.42 s) | `/api/v1/ready` 200 within 2 min — PASS |
| Deploy by image digest | Render deploy hook accepted `imgURL=ghcr.io/jatinkumarsharma/taxrecon-spike@sha256:dc64b9b…`; deploy `dep-dcrs7oh42hec73bjdhng` finished in 17.5 s and served the new digest | Works — PASS (R17 not triggered) |
| Postgres-backed `/ready` | `200 {"status":"ok","db":"ok"}` against Neon; warm latency 0.245–0.651 s over three calls; Alembic `upgrade head` applied `0001_foundation` on Neon | PASS |
| `pg_dump` | `pg_dump` 18, custom format, `--compress=9`, `--no-owner --no-privileges`, 27,177 bytes: 11.43 s cold, 11.26 s and 13.92 s warm | Timing recorded |
| HF upload | Private dataset `Happy5556/taxrecon-spike-backups`; 27 KB dump uploaded and committed in 3.7 s (browser uploader; no `HF_TOKEN` exists on this machine yet) | Timing recorded; API/HF_TOKEN path deferred to P8-01 |
| Included bandwidth | Render Billing (workspace `Jatin_Sharma_AI_Workspace`, Hobby plan, no card on file): Included Bandwidth **5 GB**, usage 21 MB / 5 GB at reading; Free Instance Hours 0.67 / 750 h | Confirms Q13 (5 GB/month, 750 instance-hours) |

## Resources used (all throwaway)

- **Render**: web service `taxrecon-spike` (`srv-dcrs76vlot8c7388fov0`), region Singapore, Free instance type (0.1 CPU, 512 MB RAM, no persistent disk, spins down after inactivity, wakes on request), image-backed from public GHCR package `ghcr.io/jatinkumarsharma/taxrecon-spike` (no registry credentials required). Service URL: <https://taxrecon-spike.onrender.com>. `PORT` is honoured by the container command (`uvicorn … --port ${PORT:-8000}`).
- **Neon**: free project `taxrecon-spike` (`tiny-paper-73437949`), region AWS Asia Pacific 1 (Singapore), Postgres 18, branch `production` (`br-gentle-salad-br4utk1p`), database `neondb`. `DATABASE_URL` (direct endpoint, `postgresql+psycopg://…`) was set as a Render environment variable. The connection string is a secret and is not recorded in this repo.
- **Hugging Face**: private dataset `Happy5556/taxrecon-spike-backups`; uploaded `taxrecon-spike.dump` (commit `c24d74a`, 27.2 kB) and a timed duplicate for the upload measurement.
- **Images**: temporary GitHub Actions workflow `hosting-spike-image` built two images from existing source commits: `spike-pre` (`sha256:5849fec17ce537228f06a0775880fd752832c97d7feb09b1b23cfd2f1b1683e0`, source `6e946b0`, before `/api/v1/ready`) and `spike-ready` (`sha256:dc64b9b551e7e02a3fa6e5e716225585fc381cbc1e08bf1485ab28c33d98abb9`, source `a04c194` with the new readiness endpoint).

## Timeline and evidence

1. **First deploy (pre-ready digest `5849fec…`)**: Render built nothing (image-backed); first deploy completed in 16.6 s. `GET /api/v1/health` returned `200 {"status":"ok","version":"0.2.0","edition":"self_host"}`; `GET /api/v1/ready` returned `404` (the old digest has no readiness route), proving the first digest was running.
2. **Digest deploy through the deploy hook**: `POST` to `https://api.render.com/deploy/srv-dcrs76vlot8c7388fov0?key=…&imgURL=ghcr.io/jatinkumarsharma/taxrecon-spike@sha256:dc64b9b…` returned `{"deploy":{"id":"dep-dcrs7oh42hec73bjdhng"}}`; Render dashboard shows `Deploy 20d481c@dc64b9b … TRIGGER Deploy Hook … DURATION 17.5s … Live`. Immediately afterwards `GET /api/v1/ready` returned `200 {"status":"ok","db":"ok"}`. This proves ADR-0015's digest-pinned promotion path works on a free image-backed service; the hook accepted the unencoded `<repo>@sha256:…` value in `imgURL`.
3. **Postgres-backed readiness**: the readiness handler opens a SQLAlchemy connection from `DATABASE_URL` and runs `SELECT 1` (503 `not_configured` when the URL is unset; 503 `unavailable` on a database error; both unit-tested in `tests/unit/test_app_skeleton.py`). Warm timings from the operator machine after deploy: `/api/v1/ready` 0.424 s, 0.651 s, 0.245 s; `/api/v1/health` 0.260 s, 0.335 s, 0.329 s. The first `/api/v1/ready` immediately after the deploy took 1.22 s.
4. **Alembic on Neon**: `alembic upgrade head` against the Neon direct endpoint applied `0001_foundation` and `alembic current` reported `0001_foundation (head)`.
5. **Cold start / wake after ≥ 15 min idle**: at 21:09 IST (after ≥ 15 min with no request to the service) polling `GET /api/v1/ready` every 2 s returned `502` at t=1.06 s, 3.67 s, 6.45 s and 9.06 s, then `200 {"status":"ok","db":"ok"}` at **t=31.09 s**. The fifth request itself took 20.03 s (it was waiting for the instance to boot). Immediately afterwards `GET /api/v1/health` returned 200 in 0.42 s. This is the expected Render loading behaviour (502s during wake, then the app answers), so readiness polling must tolerate 502s until the instance boots.
6. **`pg_dump`**: from the operator machine using PostgreSQL 18 `pg_dump` (`--format=custom --compress=9 --no-owner --no-privileges`) against the Neon direct endpoint, the spike schema dump was 27,177 bytes and took 11.43 s cold, 11.26 s and 13.92 s warm (connection/schema scan dominates at this size; `psql -c 'select 1'` against the same endpoint took 1.31 s / 1.10 s).
7. **HF upload**: private dataset created in the browser (owner session); the 27,177-byte dump uploaded and committed in 3.7 s (browser uploader including the Xet commit). No Hugging Face token exists in the operator environment, so the API path (`huggingface_hub` / `HF_TOKEN`) and encrypted dump format were not exercised here; issue a write token scoped to the backup dataset at P8-01 and re-measure then.

## Caveats and follow-ups

- The spike's `/api/v1/ready` checks **database reachability only**. The full readiness contract in §6.1 also checks schema at head and worker heartbeat freshness; those checks belong with the worker/ops phases (P8-01) and must be added before go-live.
- The dump is schema-only (fresh Neon project with `0001_foundation`, no demo data); production backup timing/size must be re-measured at P8-01/P8-07 with real data and encryption (`BACKUP_KEY`).
- `HF_TOKEN` (write, scoped to `OWNER/taxrecon-backups`) and the Groq key are still owner-provided secrets for P8-01/P3-04; none were needed to prove the hosting mechanisms above.
- No payment method is attached to Render, Neon or Hugging Face. The throwaway Render service was deleted after the measurements. The spike service was created in the existing Render workspace rather than an isolated project; on 2027-01-01 a dedicated empty Render project `TaxRecon` (`prj-dcrtuiu8bjmc739dpl60`, environment `Production`, 0 services) was created so future production resources are kept separate from the existing live services `cvi-portfolio` and `financial-analyst-api`. Those two services were not modified and keep deploying from their existing `Agentic_AI_Projects` commits. The Neon project `taxrecon-spike` and private HF dataset `Happy5556/taxrecon-spike-backups` remain for the owner to delete (the browser sessions expired before cleanup); neither has a payment method attached, and the dataset holds only the 27 KB spike dump plus a timed copy. The temporary GHCR workflow/Dockerfile used for the spike was removed from the repo; the digest image remains in the public GHCR package until pruned.

## Decision

- **ADR-0004 confirmed**: one free Render web service (512 MB / 0.1 CPU / ephemeral disk / sleep after idle) + Neon free Postgres as the only durable store; `/ready` is Postgres-backed; wake to `/ready` was **31.09 s** after ≥ 15 min idle, comfortably inside the 2-minute target.
- **ADR-0015 confirmed**: GHCR image digest promoted to Render through the deploy hook with `imgURL=<repo>@sha256:…`; no Render build; fallback R17 not needed. Deploy cycle observed: 17.5 s deploy duration (plus wake when asleep, measured above).
- **Q13 confirmed**: Render Hobby included 5 GB/month bandwidth and 750 instance-hours (dashboard reading: 21 MB / 5 GB bandwidth, 0.67 / 750 h instance hours); ADR-0004's treated caps are correct. **Q14 resolved**: deploy hook accepts digest-pinned images.
