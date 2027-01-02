# Autonomous Story-to-Shorts Video Pipeline & Control Plane V1

[![CI Pipeline](https://github.com/Chiru9030/Automation/actions/workflows/ci.yml/badge.svg)](https://github.com/Chiru9030/Automation/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](requirements.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](app/api.py)
[![FFmpeg & Remotion](https://img.shields.io/badge/Media-FFmpeg%20%7C%20Remotion-000000?logo=ffmpeg&logoColor=white)](video-app/package.json)
[![SQLite WAL / PostgreSQL](https://img.shields.io/badge/Database-SQLite%20WAL%20%7C%20PostgreSQL-4169E1?logo=postgresql&logoColor=white)](app/storage.py)
[![Docker](https://img.shields.io/badge/Docker-Non--Root_UID_1000-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![Kubernetes](https://img.shields.io/badge/Kubernetes-Hardened-326CE5?logo=kubernetes&logoColor=white)](k8s/deployment.yaml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

An automated AI short-form video generation pipeline paired with a hardened **FastAPI + SQLite WAL / PostgreSQL Control Plane** (`app/`), **5-Gate Quality Auditor (`story_pipeline/strict_pipeline_auditor.py`)**, structured JSON observability (`story_pipeline/structured_log.py`), **Remotion/FFmpeg composition**, **Gemini (`gemini-3.5-flash-lite`)**, **FLUX.1-schnell**, and **Edge-TTS**.

---

## Live Demo & Screenshot

![Automation Control Plane Demo](docs/demo.gif)

![Automation Control Plane Console](docs/screenshot.png)

---

## System Architecture

```mermaid
flowchart LR
    UI["jQuery Operator Console"] -->|Bearer JWT| CP["FastAPI Control Plane + 5-Stage DAG Runner"]
    CP -->|"SQLite WAL / PostgreSQL\ndatabases + SHA-256 checkpoints"| DB[("pipeline_jobs\ndag_stage_checkpoints\ndag_run_manifests")]
    CP -->|"/metrics"| PROM["Prometheus Histograms & Cost Counters"]
    DAG["script -> storyboard -> assets -> tts -> render"] -->|Quality Gates + Resume| CP
    CLI["story_runner.py CLI"] --> PIPE["Topic -> Script -> FLUX -> TTS -> Remotion/FFmpeg"]
    PIPE --> AUD["7-Gate Strict Quality Auditor"]
    AUD -->|Dry-Run / Certified| PUB["YouTube / Instagram / Telegram Publishers"]
```

```text
Automation/
├── app/
│   ├── config.py             # Production AUTOMATION_JWT_SECRET (>=32 chars) & DB settings
│   ├── security.py           # Salted scrypt passwords, HS256 JWT, sliding-window rate limiter
│   ├── storage.py            # SQLite WAL / PostgreSQL jobs, SHA-256 checkpoints & manifests
│   ├── telemetry.py          # Per-stage latency/token/asset USD manifest & Prometheus metrics
│   ├── dag_runner.py         # Resumable 5-stage DAG (script, storyboard, assets, tts, render)
│   ├── api.py                # FastAPI job queue, DAG /run /resume /checkpoints /manifest & /metrics
│   └── main.py               # Control-plane runner
├── static/                   # CSP-strict jQuery operator dashboard
├── story_pipeline/           # Modular script, HD visual, neural TTS, subtitle, SFX & audit stages
│   └── structured_log.py     # Shared stdlib JSON telemetry & recoverable exception logger
├── video-app/                # Remotion vertical composition workspace
├── story_runner.py           # CLI batch runner (--sample / --topic / zero-upload guard)
├── Dockerfile                # Non-root UID 1000 container with FFmpeg & /healthz probe
├── docker-compose.yml        # PostgreSQL 16 + control-plane stack
├── k8s/                      # Non-root Kubernetes Deployment, ConfigMap, Secret template, Service
├── render.yaml               # Render Docker deployment blueprint
└── deploy/vm/provision.sh    # Hardened Ubuntu Docker + systemd VM installer
```

---

## Resumable DAG Checkpointing & Telemetry Architecture

Every pipeline execution orchestrated via `POST /api/jobs/:id/run` or `POST /api/jobs/:id/resume` runs a deterministic 5-stage topological DAG (`app/dag_runner.py`):

1. `script` → Hook, 5-beat script, word count & `<60s` gate (`input_tokens`, `output_tokens`)
2. `storyboard` → Camera moves & per-beat visual prompts (`input_tokens`, `output_tokens`)
3. `assets` → `1080x1920` visual asset generation & integrity check (`assets`)
4. `tts` → Narration timing segments & `<60s` ceiling check (`audio_chars`, `audio_seconds`)
5. `render` → Composited short specification, loudness (`-14.0 LUFS`), and zero-upload dry-run guard (`video_seconds`)

- **SHA-256 WAL Durability (`dag_stage_checkpoints`):** Before each stage runs, canonical `input_sha256` is computed from job metadata and upstream outputs; after completion, `output_sha256`, serialized output, wall-clock `latency_ms`, unit counts, and estimated USD cost are persisted under `PRAGMA journal_mode=WAL`. On resume after a crash or timeout, upstream `COMPLETED` stages matching both `input_sha256` and stored `output_sha256` load directly from checkpoint without re-calling providers; mismatched upstream hashes automatically invalidate and recompute downstream stages.
- **Run Manifest & Prometheus Exposition (`app/telemetry.py`):** Each run persists a structured manifest JSON (`dag_run_manifests`) summarizing per-stage source (`executed` vs `checkpoint`), latency, token/asset counts, and USD cost, while `/metrics` exports `automation_stage_duration_ms` histograms (`_bucket`, `_sum`, `_count`) plus execution, unit, cost, and run outcome counters.

---

## Control Plane API Endpoints

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/health`, `/healthz` | Public | Liveness probe |
| `GET` | `/readyz` | Public | Storage ping & planner readiness probe |
| `GET` | `/metrics` | Public | Prometheus request, error, stage histogram, unit & USD cost metrics |
| `POST` | `/api/auth/register` | Public | Register operator account (returns JWT) |
| `POST` | `/api/auth/login` | Public | Authenticate operator (returns JWT) |
| `POST` | `/api/jobs` | Bearer JWT | Plan, validate 5 quality gates, and queue pipeline job |
| `GET` | `/api/jobs` | Bearer JWT | List operator's queued & certified pipeline jobs |
| `POST` | `/api/jobs/:id/run` | Bearer JWT | Execute the 5-stage resumable DAG with WAL checkpointing |
| `POST` | `/api/jobs/:id/resume` | Bearer JWT | Resume a crashed/failed job strictly from the failed stage |
| `GET` | `/api/jobs/:id/checkpoints` | Bearer JWT | Inspect per-stage WAL checkpoints and SHA-256 hashes |
| `GET` | `/api/jobs/:id/manifest` | Bearer JWT | Fetch structured per-stage latency, token/asset & USD run manifest |
| `DELETE` | `/api/jobs/:id` | Bearer JWT | Delete an owned pipeline job |

---

## Setup & Installation

### 1. Local Setup & Control Plane
```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -v
python3 -m app.main
# Dashboard: http://localhost:8090
```

### 2. CLI Sample Run (Zero-Upload Safe Preview)
```bash
python3 story_runner.py --sample
```

### 3. Docker, Kubernetes, Render & Ubuntu VM
- **Docker Compose (Postgres 16 + Control Plane)**:
  ```bash
  AUTOMATION_JWT_SECRET=$(openssl rand -hex 32) POSTGRES_PASSWORD=strong_local_pw docker compose up --build
  ```
- **Kubernetes**: Provision [`k8s/secret.example.yaml`](k8s/secret.example.yaml), then apply [`k8s/deployment.yaml`](k8s/deployment.yaml).
- **Render**: Blueprint defined in [`render.yaml`](render.yaml).
- **Ubuntu VM**: Automated Docker + systemd setup at [`deploy/vm/provision.sh`](deploy/vm/provision.sh).

---

## Environment Variables
See [`.env.example`](.env.example): `PORT`, `APP_ENV`, `AUTOMATION_JWT_SECRET` (`>=32` chars in prod), `AUTOMATION_SQLITE_PATH`, `DATABASE_URL`, `ALLOWED_ORIGINS`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `IG_USERNAME`, `IG_PASSWORD`.

## Testing
```bash
pytest -v
```

Automated suite (`tests/test_automation_v1.py`, `tests/test_dag_resume.py`):
- Enforces AST-wide guarantee of **0 silently swallowed exceptions** (`except: pass/continue`) across all Python modules.
- Validates production secret startup enforcement, deterministic 5-gate hook/duration planning, JWT tenant isolation, `/healthz`, `/readyz`, and `/metrics`.
- Simulates a deterministic Stage 3 (`assets`) crash, verifies SQLite WAL persistence across resume/restart (`script` and `storyboard` executed once cleanly from SHA-256 checkpoint), verifies structured manifest latency/cost totals, and parses Prometheus histograms/counters on `/metrics`.

## Versioning & Release Policy
- Bump the minor version (`v3.1`, `v3.2`, `v3.3`…) in [`story_runner.py`](story_runner.py) (`PIPELINE_VERSION`) for every incremental upgrade or polish change and publish a matching GitHub Release tag.
- Reserve major version bumps (`v4.0`, etc.) strictly for massive architectural upgrades or explicit user requests.

## License
MIT License — see [LICENSE](LICENSE).
