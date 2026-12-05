# Scheduling

The production coordinator uses PostgreSQL-backed task claiming. The scheduler policy is
implemented in `coordinator/repositories/task_repo.py`; the API service supplies the worker's
capabilities, current time, lease expiry, and priority-aging interval.

## Eligibility

A task is eligible when it is `PENDING`, `available_at` is due, its required capabilities are
a subset of the worker's declared capabilities, and all prerequisite tasks are `COMPLETED`.
An unmatched task stays queued. Capability labels are declarations and are not hardware
attestation.

## Production ordering

For each job with eligible work, the coordinator finds the oldest eligible task by its
original `queued_at`. Its effective priority is:

```text
submitted priority + floor(queue age in seconds / priority aging interval)
```

Submitted priorities range from 0 to 10; the default aging interval is 30 seconds. Effective
priority can therefore exceed 10. Job candidates are ranked by higher effective priority,
then fewer currently assigned/running tasks, then older eligible queue time. Within the
selected job, the oldest task is claimed, with `task_index` breaking a timestamp tie. Retries
retain their original `queued_at` and wait until `available_at` before they can be claimed.

The claim query uses PostgreSQL `FOR UPDATE SKIP LOCKED`. The claim, task attempt increment,
worker ownership, lease, and outbox event are committed in one transaction. A worker can own
at most one task at a time.

## Fairness and limits

The lower-active-task tie-breaker distributes claims among eligible jobs when their aged
priorities match. It is not a weighted fair-queue guarantee. A job with a higher effective
priority may be selected repeatedly. Aging raises long-waiting jobs over time, though
capability constraints and prerequisite gates can still leave tasks waiting indefinitely if
no worker can run them or a prerequisite never completes.

The repository currently checks the pending-task admission limit in the job service, guarded
by a process-local lock. That lock does not coordinate admissions across multiple coordinator
processes; the default deployment runs one coordinator. This is a limitation of the current
admission-control implementation.

## Simulator policies

The separate `meshcompute.sim` model and the browser simulator compare FIFO, round-robin-ish
fair share, and shortest-job-first (SJF). The simulator knows synthetic task durations, so SJF
can sort by duration; production tasks do not expose a duration estimate to the claim policy.
Simulator policy names do not configure the production coordinator. Seeded simulator results
are synthetic comparisons, not production benchmarks.
