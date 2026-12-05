# Simulation and evaluation

MeshCompute's checked-in evaluation data is generated from synthetic workloads. It helps
compare deterministic models and verify Python/TypeScript parity; it is not a performance
test of the PostgreSQL coordinator or real worker processes.

## Scheduler simulation

`meshcompute.sim.workloads.make_workload(seed=42)` builds a fixed mix with one larger job
and several smaller jobs. `mulberry32` gives Python and TypeScript the same task durations.
`meshcompute.sim.engine.simulate` models task durations and worker availability for three
policies: FIFO, per-job fair-share rotation, and SJF. Its optional failure injection removes
one worker at two seconds, interrupts that worker's active task, and reschedules the task.
This is an event model, not a network, database, or process-failure measurement.

Reported metrics are:

- **Makespan:** last modeled task completion time.
- **Mean and p95 wait:** modeled task start time minus arrival time.
- **Utilization:** modeled busy worker time divided by modeled worker capacity.
- **Fairness:** Jain's index over each job's number of completed tasks.
- **Retries:** tasks interrupted by the injected worker failure.

## Handler evaluation and chunk-size model

`meshcompute.evaluation` calculates pairwise precision/recall on generated fixtures. The
vision set contains three simple geometric images and resized, brightened, cropped, JPEG
variants evaluated with 64-bit dHash and Hamming threshold 12. The text set contains small
English, French, and Hindi sentence pairs plus unrelated negatives, evaluated using 64-value
MinHash signatures and a 0.45 similarity threshold. These small, constructed inputs do not
establish general image or language quality.

The chunk-size optimizer models an 8 MiB input, four workers, assumed throughput of 1 MiB/s,
fixed per-task overhead of 0.25 seconds, and candidate sizes from 256 KiB to 4 MiB. It assigns
chunks round-robin and chooses the lowest modeled worker makespan. These are assumptions, not
values calibrated from a live cluster.

## Browser simulator and generated files

The React site runs its TypeScript simulator locally in the browser. It has controls for
worker count, task count, injected failure, scheduler policy, and a fixed illustrative DAG.
It does not submit to the coordinator or run handlers on real workers. The precomputed result
cards read `site/src/data/results.generated.json`.

Regenerate the Python expected schedules and site report with:

```powershell
uv sync --frozen --extra dev --all-extras
uv run python site/scripts/export_fixtures.py
```

The `vision` extra supplies Pillow for image fixture generation. The CI workflow runs this
command and checks that `site/src/features/simulator/__fixtures__/cluster.json` and
`site/src/data/results.generated.json` have no changes. Run just the scheduler simulation
without image generation using `uv run python -m meshcompute.sim.report`.
