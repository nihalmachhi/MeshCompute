# Architecture

MeshCompute is a feature-oriented modular monolith with layered responsibilities. The API
coordinator, HTTP worker process, and PostgreSQL are separate runtime roles. The codebase is
one Python package plus one React/TypeScript site; it is not split into microservices.

```mermaid
flowchart LR
  C[Client] -->|admin-authenticated submission| A[FastAPI coordinator]
  A --> P[Registered handler planner]
  P --> DB[(PostgreSQL jobs, tasks, workers, results)]
  W[HTTP worker] -->|claim and heartbeat| A
  A -->|lease and attempt token| W
  W --> X[Handler child process]
  X -->|result or error| W
  W -->|fenced report| A
  A -->|result, aggregation, outbox| DB
  R[Lease reaper and retention purger] --> DB
  DB -->|LISTEN / NOTIFY, cursor polling| O[Outbox dispatcher]
  O --> H[Local WebSocket event hub]
  S[React site] -. in-browser only .-> SIM[TypeScript simulator]
```

## Layers and responsibilities

- `coordinator/api`: HTTP and WebSocket boundary, Pydantic schemas, token checks, error
  mapping.
- `coordinator/services`: job admission, task scheduling, worker lifecycle, leases,
  completion/retry, aggregation, and metrics.
- `coordinator/domain`: status transitions, DAG planning, and scheduling rules that do not
  depend on HTTP or SQLAlchemy.
- `coordinator/repositories` and `coordinator/db`: PostgreSQL queries, ORM mappings, session,
  transaction scope, and the unit of work.
- `coordinator/background`: lease recovery, outbox dispatch, and retention cleanup.
- `worker`: coordinator HTTP client, worker poll/heartbeat loop, and process-isolated handler
  executor.
- `handlers`: fixed registry and input-specific split/execute/merge implementations.
- `core`: shared settings, errors, UTC clock, retry timing, and structured logging.
- `sim` and `evaluation.py`: synthetic discrete-event simulation and deterministic reports.
- `site`: one static React application with the browser simulator; it does not start backend
  worker execution.

Services depend on repositories and domain rules. Handlers do not own coordinator state or
database connections. The worker uses the HTTP API rather than connecting to PostgreSQL.
PostgreSQL provides durable records, transaction boundaries, row locks, and notification
wakeups.

## Durable state and task ownership

The final database schema is described by `src/meshcompute/coordinator/db/tables.py` and the
ordered migrations. Jobs own task rows; tasks may reference a worker, task results, dependency
edges, task audit rows, and dead-letter rows. Job idempotency binds a hashed request key to a
job. The outbox stores state events separately. See
[`howitsworks.md`](../howitsworks.md#d-database-and-data-model) for the table-by-table schema.

Each operation uses a transaction-scoped `UnitOfWork`. Task claims lock an eligible task with
`SKIP LOCKED` and persist assignment, attempt increment, lease expiry, worker ownership, and
outbox event together. Completion validates worker ownership and attempt number before
persisting one result. These fences prevent stale attempts from overwriting task state; they
do not make handler side effects exactly once.

## DAGs and scheduling

Submission chunks are planned by registered handlers. Optional dependency indexes are
validated as an acyclic graph, then persisted as prerequisite edges. Claiming gates dependent
tasks until prerequisites complete. A terminal prerequisite failure cancels queued
descendants. Outputs are not passed automatically between dependent tasks. The production
claim path uses capability filtering, priority aging, lower-active-job tie-breaking, and FIFO
within the chosen job. Simulator FIFO/fair/SJF policies are separate.

## Events and interface

Domain changes enqueue an outbox row in the same PostgreSQL transaction. A transactional
`NOTIFY` wakes each coordinator's listener; ordered cursor polling recovers missed wakeups.
Each dispatcher fans events out to WebSocket clients connected to its own process. Socket
subscribers are not shared between replicas and do not have durable replay cursors.

The React site and TypeScript simulator run separately from the coordinator API. Generated
site results come from deterministic Python simulation/evaluation scripts. They are not live
worker metrics or production throughput results.

## Delivery guarantees

Task execution is at least once. A worker may repeat a task after a failure or lease
recovery. The database accepts one result row per task and rejects a stale attempt after a
newer attempt is assigned. Integrations that perform effects outside PostgreSQL must tolerate
duplicate execution. Outbox rows are durable with their state changes, but WebSocket fanout
is best-effort live delivery: each dispatcher starts at the current outbox head and clients
have no durable replay cursor.
