# How MeshCompute Works

This guide describes the implementation in this repository. The Python coordinator and
workers form the durable task system. The React site is a separate, static explanation and
browser simulator; the browser simulator does not send work to the backend.

## A. Project introduction

MeshCompute is an educational distributed task-processing system. A client submits a job
that names one of the built-in handlers. The coordinator plans the job into chunks, saves
the job and tasks in PostgreSQL, and assigns ready tasks to authenticated worker processes.
Workers execute registered handlers and report results. The coordinator checks ownership and
attempt numbers, stores results, and combines them into a job result.

This is useful for learning how a queue can divide work across processes while retaining
state through coordinator or worker restarts. Example workloads include counting words in
files, resizing bounded BMP batches, and calculating numeric summaries of CSV files.

An in-memory queue loses its queued work when its process stops and cannot coordinate claims
between independent processes without another shared mechanism. MeshCompute uses PostgreSQL
transactions and row locks for durable state and task claims. PostgreSQL is part of the system,
not an optional cache or a replaceable in-memory demo queue.

## B. System architecture

The codebase is a feature-oriented modular monolith with layered responsibilities. The
coordinator, worker, and PostgreSQL run as separate runtime roles. Their implementation stays
in one Python package, with the site in the single `site/` React application. The coordinator
uses synchronous SQLAlchemy sessions inside FastAPI's synchronous request handlers.

```mermaid
flowchart LR
  Client[Client] -->|HTTP JSON, admin bearer token| API[FastAPI coordinator]
  API --> Planner[Registered handler planner]
  Planner -->|job, tasks, DAG, outbox| DB[(PostgreSQL)]
  Worker[HTTP worker process] -->|worker token, claim| API
  API -->|task, attempt, lease| Worker
  Worker --> Child[Handler child process]
  Child -->|JSON result or failure| Worker
  Worker -->|attempt-fenced report| API
  API -->|result, aggregate, outbox| DB
  Reaper[Lease reaper] --> DB
  DB -->|LISTEN / NOTIFY plus polling| Dispatcher[Coordinator event dispatcher]
  Dispatcher --> WS[Local WebSocket clients]
  Site[React site and browser simulator] -. runs locally in browser .-> SiteEngine[Seeded TypeScript simulation]
```

The coordinator validates requests and handler plans, persists jobs and tasks, schedules
claims, manages worker ownership and leases, accepts or rejects results, updates job state,
and writes outbox events. The worker registers, heartbeats, claims one task at a time, starts
the task, runs the selected handler in a child process, and reports success or failure.
Handlers implement only the work-specific `split`, `execute`, and `merge` operations.

PostgreSQL stores durable state and coordinates transactions. HTTP carries client and worker
requests. The worker process boundary isolates timeouts and (where the platform supports
POSIX `resource` limits) CPU, address-space, and file-size limits. Logging and metrics expose
operational state. The static site has its own TypeScript simulator and checked-in generated
fixtures; it is not connected to worker processes.

## C. Complete job lifecycle

1. A client sends `POST /api/v1/jobs` with a registered `job_type`, an `input_ref`, options,
   and optionally dependency edges, priority, required capabilities, and an idempotency key.
2. The admin bearer token is checked. Pydantic validates the request shape and bounds. The
   coordinator resolves the job type through the fixed handler registry; clients cannot send
   Python functions, shell commands, or arbitrary executable code.
3. The registered handler's `split(input_ref, options)` validates and plans deterministic
   task payloads. The coordinator validates dependency indexes, duplicate edges, and cycles,
   and checks the configured pending-task admission limit.
4. In one database transaction, it inserts the job, its task rows, dependency edges, optional
   hashed idempotency binding, and `job.submitted` outbox event. The API returns HTTP 202 and
   the job ID. A repeated idempotency key and identical canonical request returns the same
   job; using the key for different request content conflicts.
5. A worker registers with the admin token. The coordinator returns a worker UUID and a
   one-time worker bearer token, storing only the token's SHA-256 hash. Workers declare
   capability labels at registration.
6. The worker polls `POST /api/v1/tasks/claim`. PostgreSQL selects an eligible pending task
   whose retry time has arrived, whose prerequisites completed, and whose requirements fit
   the worker's declared capabilities. A row lock with `SKIP LOCKED` protects concurrent
   claims. The worker may hold only one task.
7. The coordinator changes the task to `ASSIGNED`, increments its attempt number, records the
   worker ID and lease expiry, sets the worker's current task, and writes an outbox event in
   the claim transaction.
8. The worker starts the task through the coordinator, then starts the handler in a spawned
   child process. The worker heartbeat thread renews worker liveness and the active lease.
9. The child calls the allow-listed handler's `execute(payload)`. It returns a JSON object or
   a bounded error summary. The worker enforces a wall-clock timeout and, on POSIX platforms,
   process resource limits. The worker checks serialized result size before returning it.
10. The worker posts the result and its measured duration. The coordinator verifies the
    worker identity, current owner, attempt number, and active task status. It rejects an
    oversized result, stores one result for the task, marks the task complete, and clears the
    worker's current task.
11. When every task completed, the coordinator reads task outputs in task-index order and
    calls the handler's `merge`. It marks the job complete and sets its retention expiry. If
    all tasks are terminal and at least one failed, it marks the job failed instead.
12. State changes and outbox rows are committed together. PostgreSQL `NOTIFY` is sent in the
    same transaction, so listeners only wake after commit. Each coordinator's dispatcher
    reads after its own cursor and sends events to its own WebSocket subscribers.
13. Job/task endpoints, `/metrics`, `/metrics/summary`, `/health`, and `/ready` expose state
    and operational information.

If a worker fails or stops heartbeating, its lease expires and the background reaper returns
the task to pending with a delayed retry, or marks it failed and dead-letters it when its
attempt budget is exhausted. If a handler reports an error, the same attempt budget and
backoff policy apply. A terminal prerequisite failure cancels its queued descendants. A
coordinator crash before commit rolls the transaction back; after commit, job/task state and
the corresponding outbox event remain durable. A lost `NOTIFY` is recovered by polling after
the dispatcher's cursor.

## D. Database and data model

The final schema is built by the seven ordered revisions in `migrations/versions/`. The
models in `src/meshcompute/coordinator/db/tables.py` describe the current application view.
The migrations are intentionally frozen history; do not rewrite applied revisions to make
schema changes.

| Table | Stored information and relationships |
| --- | --- |
| `jobs` | UUID, registered job type, input reference, planned task count, status, priority, merged JSON result, creation/finish timestamps, and terminal expiry. |
| `tasks` | UUID, parent job, stable task index, JSON payload, required capabilities, state, current attempt, maximum attempts, optional worker owner, lease expiry, queue/retry availability times, and start/finish times. `(job_id, task_index)` is unique. Job deletion cascades. |
| `workers` | UUID, name, status, registration and last-heartbeat times, optional current task ID, SHA-256 token hash, and declared capability labels. A task's worker foreign key is set null when that worker row is deleted. |
| `task_results` | One JSON output, attempt number, duration, and commit timestamp per task. `task_id` is the primary key and references the task with cascade deletion. |
| `task_dependencies` | Composite key `(task_id, depends_on_task_id)`: the first task is the dependent and the second is its prerequisite. Both reference tasks with cascade deletion; self-edges are prohibited. |
| `task_events` | Append-only task lifecycle event rows with event type, optional worker ID, timestamp, and JSON details. Rows cascade with the task. |
| `dead_letters` | Exhausted task ID, parent job, copied payload, attempt count, reason, and timestamp. The task and job references cascade on deletion. |
| `job_idempotency_keys` | SHA-256 key digest, canonical request digest, parent job ID, and creation time. The digest binding cascades with the job. |
| `outbox_events` | UUID, JSON event payload, and creation time. The final schema has a `(created_at, id)` cursor index; it does not use a global published flag. |

Foreign keys and retention cleanup remove dependent task data when a job expires. The
coordinator's repositories stage changes through a `UnitOfWork`, which commits or rolls back
the SQLAlchemy transaction as one unit. PostgreSQL `JSONB` stores task payloads, results,
capabilities, audit details, and event data. The outbox has no configured retention cleanup
in the current source, so its rows accumulate.

## E. Scheduling

The production coordinator does not offer the simulator's FIFO/fair/SJF choices as selectable
policies. It uses a database-backed policy with these steps:

1. A task must be `PENDING`, have `available_at <= now`, satisfy the worker's declared
   capabilities, and have every prerequisite in `COMPLETED` state.
2. For each eligible job, the coordinator considers its oldest eligible task's original
   `queued_at` and computes `job.priority + floor(wait_seconds / aging_interval)`. The default
   aging interval is 30 seconds. Aging can raise the effective priority above the submitted
   range of 0 to 10.
3. It selects the job with the highest effective priority, then fewer active tasks, then the
   oldest eligible work. Within that job it selects the oldest queued task and then lowest
   task index. This combines priority aging, per-job load balancing, and FIFO ordering within
   a job.
4. PostgreSQL `FOR UPDATE SKIP LOCKED` claims a task without waiting on a task row already
   locked by another claimant. Claim, worker ownership, attempt increment, lease, and event
   writes commit together.

Worker capability labels are operator declarations, not hardware verification. If no
worker's capabilities include a task's requirements, that task waits. Retries remain
`PENDING` but are excluded from claims until their `available_at` time.

The Python and TypeScript simulators have separate `fifo`, `fair`, and `sjf` policies. Their
fair-share rotation and duration-aware SJF operate only on synthetic tasks with known
durations. They are not production coordinator scheduling modes.

## F. Leases, retries, and fencing

A lease is a time-limited coordinator record that a worker owns a particular task attempt.
The worker renews the lease with heartbeats while the handler runs. Defaults are a 30-second
lease, a 10-second heartbeat interval, and a reaper pass every 5 seconds. The reaper also
marks silent workers stale/offline and removes sufficiently old offline worker rows with no
active task.

Lease expiry makes a task eligible for the reaper; expiry alone does not immediately revoke
the current owner. If the worker still owns that attempt, it may heartbeat or report a result
before the reaper reassigns the task. Reassignment increments the attempt number. Every
start, heartbeat, completion, and failure checks worker ownership and attempt number, so an
old worker's report is rejected after reassignment. A unique result row per task prevents a
second committed result.

Failed handler attempts and expired leases use bounded exponential retry delay with
deterministic per-task/per-attempt jitter. The default maximum is three attempts, the base
delay is one second, the cap is 60 seconds, and the jitter fraction is 0.2. When the budget is
exhausted, the task is marked failed and a dead-letter row preserves its payload and a bounded
failure reason. A terminal task failure fails the job once remaining work is terminal and
cancels queued DAG descendants.

For example, a worker may finish its computation just as its heartbeat is late. If its lease
has expired but the reaper has not reassigned the task, the current attempt can still commit.
If the reaper has already requeued it and another worker has claimed attempt 2, the old
worker's attempt 1 result fails the fence. The second worker's attempt is authoritative for
task state.

Execution is **at least once**. A worker can perform an external side effect and crash before
reporting success; the task may run again. Attempt fencing protects MeshCompute's task state
and stored result from stale reports. It cannot undo or deduplicate side effects outside the
database. Handler side effects must be idempotent if duplicate execution is unsafe.

## G. Task dependencies

Clients can submit `task_dependencies` as pairs `[prerequisite_index, dependent_index]`. The
indices refer to the chunks produced by the selected handler's deterministic planner. Before
persisting the job, the coordinator validates that each index exists, edges are unique, and
the graph is acyclic. `plan_dag` returns a topological order and critical path.

The database stores each edge in `task_dependencies`. A dependent task is not claimable until
all prerequisite tasks are `COMPLETED`. If a prerequisite exhausts its retries, queued
descendants are cancelled and the job eventually fails. The API DAG estimate assigns one
unit of duration to each task; it is a structural estimate, not measured runtime.

Dependencies currently gate execution order only. A task's output is **not** automatically
passed into a dependent task's input. The browser DAG builder is a separate fixed three-stage
illustration with fixed durations.

## H. Worker execution and safety

`src/meshcompute/handlers/registry.py` contains the only job types accepted by the API:
`word_count`, `image_resize`, and `dataset_aggregate`. Each handler validates input, creates
chunks, executes one chunk, and merges results. Other graph, NLP, and vision modules are
supporting computation utilities; they are not all registered job types. Arbitrary submitted
code would let clients run commands with worker permissions, so requests carry data and
options only and resolve through the fixed registry.

Workers use HTTP to communicate with the coordinator. Registration requires the admin
bearer token and returns a separate random worker token. The coordinator stores the worker
token hash; task operations require the matching token and worker ID. Admin secrets are
compared with a constant-time comparison and missing admin configuration fails closed.

The executor starts a spawned child process for each handler and terminates it on the
wall-clock timeout. It requires a JSON-object result and checks the serialized child output
against the default 10,000,000-byte limit. The coordinator applies the same configured limit
before storing the task result. CPU time (300 seconds), address space (1 GiB), and file size
(10,000,000 bytes) limits use POSIX `resource.setrlimit` when that module exists. Native
Windows has no equivalent `resource` module in this implementation, so those three OS limits
are not enforced there; the child process timeout still applies. These are process limits,
not a container security boundary. The Compose worker shares the read-only input directory
and writable output volume with the coordinator's filesystem role.

Input references for file handlers are resolved under `MESH_COMPUTE_DATA_DIR`; output paths
are confined under `MESH_COMPUTE_OUTPUT_DIR`. The image resize handler only accepts bounded,
uncompressed 24-bit BMP input and limits image dimensions. Optional Pillow vision utilities
validate supported formats and decoded pixel count.

## I. Transactional outbox and events

Publishing an event directly after a database commit creates a failure gap: the database may
commit and the process may crash before publishing, or publishing may happen before a
transaction later rolls back. MeshCompute instead adds an `outbox_events` row in the same
transaction as each state change. PostgreSQL `NOTIFY meshcompute_events` is also issued in
that transaction; listeners receive the notification after commit.

Each coordinator process listens on its own PostgreSQL connection, reads outbox rows after
its local `(created_at, id)` cursor, and publishes to its local event hub. Polling continues
even without a notification, recovering missed wakeups and listener reconnects. A coordinator
starts its cursor at the current outbox head, so the stream is for live events rather than a
historical replay API.

WebSocket connections subscribe to an in-memory queue at `/api/v1/ws/events`. Subscribers
are local to the coordinator handling that connection. Slow clients have their oldest queued
event dropped when the bounded queue fills. The outbox row is durable, but WebSocket delivery
is not a durable at-least-once client contract: a coordinator starts at the current outbox
head, and client reconnect does not provide a durable cursor or replay contract. Polling
recovers missed database notifications while a dispatcher is running; it does not replay
events skipped before that process established its cursor.

## J. API and operations

All REST endpoints below are rooted at `/api/v1`. Unless marked otherwise, job reads and
metrics are unauthenticated in this version. Admin endpoints require
`Authorization: Bearer <MESH_COMPUTE_ADMIN_TOKEN>`. Worker endpoints require the bearer token
issued at registration, and the body worker ID must match that token. The API schemas in
`coordinator/api/schemas.py` define the request and response fields.

| Method and path | Purpose | Access |
| --- | --- | --- |
| `POST /jobs` | Submit a registered job; optional `Idempotency-Key` header. Returns 202. | Admin |
| `GET /jobs?limit=50&offset=0` | List recent jobs with task-state counts; limit 1–200. | Public |
| `GET /jobs/{job_id}` | Read job status and progress counts. | Public |
| `GET /jobs/{job_id}/tasks` | Read per-task state, attempts, capabilities, owner, and lease timestamps. | Public |
| `GET /jobs/{job_id}/dag` | Read dependency edges, topological order, and unit-cost critical path. | Public |
| `GET /jobs/{job_id}/result` | Read the merged result after successful completion; conflicts while not ready. | Public |
| `POST /jobs/{job_id}/cancel` | Cancel queued and active work; increments active attempt fences. | Admin |
| `POST /workers/register` | Register name and capability labels; returns worker ID/token and heartbeat cadence. | Admin |
| `GET /workers` | List worker status and heartbeat ages. | Admin |
| `POST /workers/{worker_id}/heartbeat` | Refresh liveness and optionally renew a task lease with task ID and attempt. | Worker |
| `POST /tasks/claim` | Claim a ready task for an idle worker; returns 204 when none is available. | Worker |
| `POST /tasks/{task_id}/start` | Mark the owned attempt running. | Worker |
| `POST /tasks/{task_id}/complete` | Commit a JSON result and duration for the owned attempt. | Worker |
| `POST /tasks/{task_id}/fail` | Report a bounded failure for retry or dead-letter handling. | Worker |
| `GET /dead-letters?limit=50` | Inspect up to 200 exhausted tasks and their payloads/reasons. | Admin |
| `GET /metrics/summary` | JSON queue, worker, recent completion, retry, failure, runtime, and heuristic drain hint. | Public |
| `GET /metrics` | Prometheus text exposition for queue, workers, counters, and a 24-hour duration histogram. | Public |
| `GET /health` | Process liveness; does not require the database. | Public, outside API prefix |
| `GET /ready` | Database readiness check (`SELECT 1`); returns 503 when unavailable. | Public, outside API prefix |
| `WS /ws/events` | Receive local live state-change events. | Public |

FastAPI's interactive OpenAPI page is at `/docs`. Expected domain errors include 401/403 for
authentication failures, 404 for missing objects, 409 for state or idempotency conflicts,
413 for oversized task results, 422 for invalid DAGs, and 429 when the pending-task admission
limit is exceeded. Request validation also uses FastAPI/Pydantic validation responses.

The autoscaling hint extrapolates recent completed tasks per active worker over a one-minute
target. It is a heuristic, not a capacity guarantee. The liveness endpoint remains healthy
when PostgreSQL is down; readiness is the database check.

## K. Simulator and evaluation

`meshcompute.sim` implements a deterministic discrete-event scheduler simulator. Its seeded
workload generator creates one larger job and several smaller jobs. The simulator compares
FIFO, fair-share rotation, and shortest-job-first and can inject one worker loss at two
seconds. Metrics include makespan, mean and p95 queue wait, worker utilization, Jain fairness,
task count, retries, and a task timeline. The Python `mulberry32` generator is mirrored in
TypeScript for fixture parity.

`meshcompute.evaluation` also creates small synthetic duplicate-detection inputs: generated
geometric image variants measured with dHash and generated multilingual text measured with
64-permutation MinHash. A chunk-size optimizer models fixed task overhead, assumed input
throughput, worker count, and candidate chunk sizes. `uv run python site/scripts/export_fixtures.py`
reproduces the checked-in Python/TypeScript parity fixture and
`site/src/data/results.generated.json` report. That command requires the `vision` extra for
Pillow. `uv run python -m meshcompute.sim.report` prints the scheduler and failure simulation
without generating the optional image evaluation.

These workloads, duration assumptions, and measurements are synthetic. They demonstrate
behavior and deterministic comparison; they are not production throughput or handler-quality
benchmarks. The browser simulator is computed in the browser and never launches backend jobs.

## L. Repository structure

- `src/meshcompute/core/`: environment-backed settings, clock, errors, retry policy, and JSON
  logging shared by runtime roles.
- `src/meshcompute/coordinator/api/`: FastAPI routes, request/response schemas, and admin or
  worker authentication.
- `src/meshcompute/coordinator/domain/`: state transitions, dependency planning, and pure
  scheduling rules.
- `src/meshcompute/coordinator/services/`: job, worker, lease, scheduler, task, aggregation,
  query, and metric use cases.
- `src/meshcompute/coordinator/repositories/`: PostgreSQL queries and persistence adapters.
- `src/meshcompute/coordinator/db/`: SQLAlchemy mappings, session setup, and transaction-scoped
  unit of work.
- `src/meshcompute/coordinator/background/`: lease reaper, outbox listener/dispatcher, and
  retention purger started with the API lifespan.
- `src/meshcompute/worker/`: registration and polling loop, HTTP adapter, heartbeat thread,
  and child-process executor.
- `src/meshcompute/handlers/`: registry and implementations for word count, BMP resizing,
  and CSV aggregation; `graph/`, `nlp/`, and `vision/` contain utility algorithms.
- `src/meshcompute/sim/` and `evaluation.py`: seeded scheduling models, metrics, chunk-size
  model, and synthetic algorithm evaluation.
- `migrations/`: Alembic environment and immutable schema history; `alembic.ini` configures
  migration discovery.
- `tests/unit/` and `tests/integration/`: fast logic/process tests and tests that need a real
  PostgreSQL database.
- `site/src/`: the one React/TypeScript project site, its browser simulator, components,
  generated report data, and frontend tests. `site/scripts/` regenerates fixtures.
- `scripts/`: sample data generation and a small API demo. `docker-compose.yml` and `Dockerfile`
  describe the local runtime; `.github/workflows/` contains CI and Pages deployment.

## M. Setup and execution

### Prerequisites

For the Compose quick start, install Docker Desktop with its engine running. For local Python
development, use Python 3.12 or 3.13 and `uv`. Frontend development uses Node.js 22 and npm;
those versions are used by the site deployment workflow. PostgreSQL 16 is used in Compose and
CI. The Python package supports Python `>=3.12,<3.14`.

### Compose cluster

From the repository root, in PowerShell:

```powershell
Copy-Item .env.example .env
# Edit .env and set MESH_COMPUTE_ADMIN_TOKEN to a long random secret.
uv sync --frozen --extra dev --all-extras
docker compose up --build
```

Compose starts PostgreSQL on host port 5433, waits for its health check, applies Alembic
migrations in the coordinator command, starts the API on port 8000, and starts two workers.
The coordinator and workers share `./data` as read-only input and an output volume. Generate
the sample files from another terminal with `uv run python scripts/make_sample_data.py`.
Open `http://localhost:8000/docs`. The site can be developed locally as described below or
viewed at the GitHub Pages URL in the README. Stop the stack with `docker compose down`;
removing the named `meshcompute-data` volume deletes PostgreSQL data.

### Local coordinator and worker processes

Create `.env` as above and ensure its database URL points at the host port (`5433` with the
included Compose file). For local Windows processes, change `MESH_COMPUTE_DATA_DIR` to the
repository's `data` directory and `MESH_COMPUTE_OUTPUT_DIR` to a writable host directory
(for example, `output`) so the coordinator and worker resolve the same files. Start PostgreSQL
with `docker compose up -d db`, then in separate terminals run:

```powershell
uv sync --frozen --extra dev --all-extras
uv run alembic upgrade head
uv run uvicorn meshcompute.coordinator.main:create_app --factory --host 127.0.0.1 --port 8000
```

In a second terminal, start a worker with `uv run python -m meshcompute.worker`. Workers read
their coordinator URL and admin token through the same settings/environment. You can start
additional workers in more terminals. Migrations are not automatically applied when the
coordinator is started directly.

### Submit a sample job

Generate sample input with `uv run python scripts/make_sample_data.py`. With the coordinator
running, `uv run python scripts/run_demo.py` submits a word-count job using the configured
admin token. To submit manually from PowerShell:

```powershell
$headers = @{ Authorization = "Bearer $env:MESH_COMPUTE_ADMIN_TOKEN" }
$body = @{ job_type = "word_count"; input_ref = "sample.txt"; options = @{ chunk_bytes = 64 } } | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/jobs -Headers $headers -ContentType "application/json" -Body $body
```

Set `MESH_COMPUTE_ADMIN_TOKEN` in the current shell first if it is not already present there.
The `.env` file is read by the Python settings object but PowerShell itself does not import
its values.

### Migrations and runtime checks

`uv run alembic upgrade head` applies migrations; `uv run alembic check` compares models with
the live schema. `docker compose config -q` validates Compose configuration. Use `uv run
python -m meshcompute.sim.report` for scheduler output. Use `uv run python
site/scripts/export_fixtures.py` (with all extras installed) to regenerate checked-in
evaluation fixtures.

### Tests and static checks

From the root, the CI commands are:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -q --cov=meshcompute --cov-fail-under=80
uv run alembic upgrade head
uv run alembic check
docker compose config -q
```

Integration tests need a reachable PostgreSQL database configured with
`MESH_COMPUTE_DATABASE_URL`. The CI workflow provisions PostgreSQL 16 and runs the same
migration and test checks. The coverage configuration intentionally omits several integration
adapters and runtime entry points from the Python coverage percentage.

From `site/`, install and run frontend checks:

```powershell
npm ci
npm run lint
npm run typecheck
npm test -- --run
npm run build
```

For local site development, run `npm run dev`. The GitHub Pages workflow builds and deploys
the static site on pushes to `main` that change `site/` or its workflow.

## N. Testing map

Unit tests cover state transitions (`test_domain_states.py`), DAG validation and planning
(`test_dag.py`), deterministic retry timing (`test_retry.py`), lease-expiry/fencing behavior
(`test_lease_grace.py`), auth (`test_auth.py`), result limits (`test_result_limit.py`), handler
chunking/execution (`test_handlers.py`, `test_executor_large_result.py`), metrics
(`test_metrics.py`), readiness (`test_readiness.py`), result retention (`test_result_retention.py`),
outbox semantics (`test_outbox.py`, `test_background.py`), and simulation/evaluation
(`test_simulator.py`, `test_evaluation.py`). `test_coverage.py` and `test_more.py` exercise
supporting handler and utility modules.

PostgreSQL integration tests cover dependency gating and failure propagation
(`test_dag_dependencies.py`), retry exhaustion and dead letters (`test_dead_letters.py`),
cancellation fencing (`test_job_cancel.py`), idempotency (`test_job_idempotency.py`), job and
worker retention (`test_job_retention.py`, `test_worker_retention.py`), committed outbox
notifications and fanout (`test_outbox_integration.py`), and priority aging/capability filtering
(`test_scheduler_policies.py`). Frontend tests verify simulator parity with Python, failure
recovery and metrics, DAG cycle prevention/critical-path display, and the landing page/tour.

## O. Limitations and future work

### Current limitations

- Task execution is at least once. Fencing protects task-state commits, not arbitrary
  external side effects. Outbox rows are durable, but WebSocket delivery is best-effort live
  fanout rather than a durable client delivery guarantee.
- Only built-in registered handlers run; handlers and their dependencies ship with workers.
- PostgreSQL is required for durable state, claiming, and outbox wakeups.
- WebSocket subscribers are process-local, bounded, and have no client-side replay cursor.
- The outbox has no retention policy in the current implementation.
- Capability labels are declarations, not attested hardware properties; there is no GPU or
  resource-aware production scheduler.
- The project is an educational single-coordinator Compose example, not a managed queue or a
  multi-region control plane. Although outbox cursors are process-local, the project does not
  provide production-scale coordination/operations guarantees for multiple replicas.
- POSIX resource limits do not apply to native Windows worker processes.
- The simulator and generated evaluation fixtures use synthetic workloads and assumptions;
  they do not measure production throughput or establish general vision/language quality.
- Task dependencies enforce order but do not route prerequisite output into dependent task
  input. The DAG critical-path estimate is unit-cost, not an ETA.
- The API exposes job details, task payload-related details, worker status, metrics, and
  dead-letter payloads without authentication. Deploy only behind a trusted network boundary
  unless access controls are added.

### Possible future work

Potential next steps include authenticated read scopes, bounded outbox retention, result
reference passing between dependent tasks, richer scheduler and worker resource models,
distributed WebSocket delivery, and operational tests for recovery under multi-process load.
These are future ideas, not features implemented by this repository.
