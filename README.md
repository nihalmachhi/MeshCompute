<p align="center">
  <img src="assets/readme-icon.png" alt="MeshCompute icon" width="112" />
</p>

<p align="center">
  <img alt="CI" src="https://github.com/nihalmachhi/MeshCompute/actions/workflows/ci.yml/badge.svg" />
  <img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue.svg" />
</p>

<h1 align="center">MeshCompute</h1>

MeshCompute is an educational distributed task-processing system. It demonstrates how to
persist jobs in PostgreSQL, lease task chunks to authenticated worker processes, recover
expired work, and combine results. It is built to explain durable queues and distributed
execution through a real implementation rather than an in-memory queue demo.

## Features

- FastAPI coordinator with PostgreSQL persistence and transactional task claims.
- HTTP workers with registration tokens, heartbeats, leases, retries, and attempt fencing.
- Registered word-count, BMP image-resize, and CSV aggregation handlers.
- Dependency DAG validation and gating, priority aging, capability filtering, and per-job
  fairness.
- Transactional event outbox with PostgreSQL `LISTEN`/`NOTIFY`, polling recovery, and local
  WebSocket fanout.
- Dead-letter records, idempotent job submission, metrics, readiness, and result retention.
- One React/TypeScript project site with a browser-only scheduler and DAG simulator.

## Architecture

```mermaid
flowchart LR
  Client --> API[FastAPI coordinator]
  API --> DB[(PostgreSQL)]
  Worker[Authenticated worker] --> API
  Worker --> Child[Allow-listed handler process]
  Child -->|fenced result| API
  API -->|job state and outbox| DB
  DB -->|LISTEN / NOTIFY plus polling| Events[Coordinator event dispatcher]
  Events --> WS[Local WebSocket clients]
  Browser[React site] -. local simulation .-> Sim[TypeScript simulator]
```

The coordinator, worker, and database are separate runtime roles in a feature-oriented,
layered Python application. The site simulator runs locally in the browser and does not
submit work to backend workers. See [howitsworks.md](howitsworks.md) for the lifecycle, schema,
API, scheduling, operations, and testing details.

## Technology

Python 3.12+, FastAPI, Pydantic, SQLAlchemy, Alembic, PostgreSQL 16, HTTPX, pytest, Ruff,
mypy, and Docker Compose. The site uses React, TypeScript, Vite, Vitest, and Node.js 22.

## Quick start

With Docker Desktop running, from the repository root in PowerShell:

```powershell
Copy-Item .env.example .env
# Edit .env and set MESH_COMPUTE_ADMIN_TOKEN to a long random value.
uv sync --frozen --extra dev --all-extras
docker compose up --build
```

Compose starts PostgreSQL, applies migrations, and starts the coordinator and two workers.
The API docs are at <http://localhost:8000/docs>. Generate sample input with
`uv run python scripts/make_sample_data.py`, then submit a word-count job with
`uv run python scripts/run_demo.py` from another terminal. The site is also
[deployed on GitHub Pages](https://nihalmachhi.github.io/MeshCompute/).

## API and safety

Job submission, worker registration, worker inventory, cancellation, and dead-letter
inspection require the configured admin bearer token. Workers receive a separate token;
the coordinator stores only its hash. Job reads, metrics, readiness, and WebSocket events are
public in this version. The API accepts registered handler names and data, never arbitrary
code. Handler results are size-limited and run in child processes with timeouts; POSIX CPU,
memory, and file limits are unavailable to native Windows workers.

Execution is at least once. Attempt-number fencing prevents a stale worker from committing
task state after reassignment, but it cannot guarantee exactly-once external side effects.

## Development checks

```powershell
uv sync --frozen --extra dev --all-extras
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -q --cov=meshcompute --cov-fail-under=80
uv run alembic upgrade head
uv run alembic check
docker compose config -q
```

The PostgreSQL integration tests require a reachable database configured by
`MESH_COMPUTE_DATABASE_URL`. From `site/`, run `npm ci`, `npm run lint`, `npm run typecheck`,
`npm test -- --run`, and `npm run build`.

## Simulator and evaluation

`uv run python -m meshcompute.sim.report` prints deterministic FIFO, fair-share, and SJF
simulations with an optional injected worker failure. `uv run python site/scripts/export_fixtures.py`
regenerates the parity fixtures and site results; install the vision extra for the image
evaluation. These generated synthetic metrics are not production
throughput measurements.

## Limitations

MeshCompute requires PostgreSQL and supports registered handlers only. Execution is at least
once, WebSocket subscribers are process-local, and the simulator uses synthetic workloads.
This is an educational system rather than a managed queue or multi-region control plane.

## License

MeshCompute is distributed under the [MIT License](LICENSE).
