# Threat model and safety boundaries

This document describes the protections implemented in the current source. MeshCompute is an
educational service and should be run behind a trusted network boundary. Its public read
endpoints are not a multi-tenant authorization system.

## Assets

- Job inputs, task payloads, results, worker identities, and failure details in PostgreSQL.
- The administrator token used for job submission, worker registration, cancellation, worker
  inventory, and dead-letter inspection.
- Worker tokens used to claim tasks and report task state.
- Shared input and output directories mounted into the runtime.
- Availability and integrity of task state and results.

## Trust boundaries and controls

- **Client to coordinator:** clients submit a fixed job type, references, options, and JSON
  data. Pydantic schemas bound string/list fields and validate known job types. Arbitrary
  Python, shell commands, or serialized callbacks are not accepted.
- **Administrator authentication:** protected admin operations require a configured bearer
  token. The comparison uses constant-time comparison, and missing configuration fails
  closed. The plaintext admin token is configured as a secret; it must not be committed or
  logged.
- **Worker authentication:** registration is admin-protected and returns a random worker
  token. Only a SHA-256 digest is stored. Worker operations verify token hash, worker ID, and
  active status. Transport is HTTP in the local Compose setup; deploy over a trusted network
  or add TLS at the ingress boundary.
- **Worker to coordinator state:** every task mutation checks ownership and the attempt
  number. PostgreSQL row locks and a unique result primary key prevent competing attempts
  from both committing a task result.
- **Handler process:** a spawned child process can be terminated on wall-clock timeout. On
  POSIX, CPU time, address space, and file-size resource limits are also set. Those limits are
  absent on native Windows and do not constitute a full container or OS sandbox.
- **Filesystem references:** text/CSV inputs and image inputs are resolved under the configured
  data root; image outputs are resolved under the output root. Compose mounts the data folder
  read-only and uses a named output volume. Keep untrusted inputs out of shared directories
  unless their file formats and sizes are appropriate for these handlers.
- **Database state and events:** domain writes and outbox records commit atomically. Task
  result output size is bounded before it is stored. Failure reasons in dead letters are
  truncated to a bounded length.

## Exposed endpoints

The API protects job submission, job cancellation, worker registration, worker inventory,
and dead-letter listing with the admin token. Worker heartbeat, claim, start, completion, and
failure routes require the worker token. Job listing/details/tasks/DAG/results, metrics,
health/readiness, and the WebSocket endpoint are public in this version. In particular,
dead-letter payloads are admin-only, while ordinary task/job views are public. Do not expose
the service publicly without adding access control appropriate to the data.

## Failure semantics

Task execution is at least once. A handler may have performed an external side effect when
the worker crashes or loses its lease. Attempt fencing protects coordinator task state, not
those external effects. Handlers that call external systems need idempotency keys or
application-level deduplication.

Outbox notifications are wakeups, not the durable event record. Each coordinator reads the
outbox after its local cursor and polls after missed notifications. WebSocket subscriber
queues are process-local and bounded; a slow subscriber can lose its oldest queued event.
There is no authenticated event history or client replay cursor.

## Known limitations and mitigations

- Public read endpoints can disclose submitted job metadata and status. Restrict network
  access or add read authorization before using sensitive workloads.
- There is no TLS configuration in the application/Compose files. Terminate TLS at a trusted
  reverse proxy for non-local use.
- Capability strings are declarations and may be false; they are not attestation.
- POSIX limits are not supported on native Windows workers. Use the Linux Compose runtime for
  the configured limits, and treat containers as defense in depth rather than a hardened
  sandbox.
- A compromised worker can access mounted inputs and output paths available to its process.
- Job result retention is configured, but the current outbox has no pruning policy.
- Pending-job admission is protected by a process-local lock, so the limit is not a
  cross-coordinator global quota.

For the exact API contract, deployment commands, and configuration names, see
[`howitsworks.md`](../howitsworks.md).
