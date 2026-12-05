# BSK-Cloud

Spacecraft simulation as a service, built on [Basilisk](https://avslab.github.io/basilisk/).

**Team:** Cannon Whitney (individual project). Final project report: [`report/main.pdf`](report/main.pdf)
(source `report/main.typ`, build with `make report`).

Submit a scenario (an orbit, or a spacecraft pointing with reaction wheels) or a whole
parameter sweep / Monte Carlo campaign over HTTP; a pool of containerized Basilisk
workers runs the cases in parallel, and you get telemetry, plots, Vizard playback files
and a sweep summary back through signed download links.

```
                 ┌──────────── PostgreSQL (jobs, results, attempts, users) ◄──────────┐
                 │                                                                    │
 browser / CLI ──► FastAPI ──► RabbitMQ  sim.jobs ──► worker ─► worker ─► worker ... ─┤
  (X-API-Key)    │   │         (protobuf SimJob,      │ Basilisk in a child process   │
                 │   │          prefetch 1, DLQ)      └──► object storage ◄───────────┤
                 │   └────────► Redis (live status, sweep completion sets, rate limits)
                 │                                                                    │
                 └── signed URLs ◄── GCS / S3 / local      reconciler (repair loop) ──┘
                                                           KEDA scales workers on queue depth
```

| Component | Role |
|---|---|
| **API** (`bskcloud/api`, FastAPI + Pydantic) | Validates scenarios, expands sweeps, enforces per-user quotas and rate limits, records jobs in PostgreSQL and publishes one protobuf `SimJob` per run. Never runs a simulation. Serves the web UI at `/ui`. |
| **RabbitMQ** | Durable `sim.jobs` and `sim.aggregate` queues, prefetch 1, dead-letter exchange `bsk.dlx`, consumer timeout. |
| **Worker** (`bskcloud/worker`) | Consumes one job at a time, runs Basilisk in a child process with a wall-clock timeout, uploads outputs, commits the result, then acks. Also runs sweep aggregation (fan-in). |
| **PostgreSQL** | Durable state: users, sweeps, jobs, results, every attempt. |
| **Redis** | Live job status, sweep progress (idempotent completion sets), attempt counters, rate-limit buckets. |
| **Object storage** | Output files. GCS on GKE, S3-compatible (SeaweedFS) in Docker Compose, or a local directory with HMAC-signed links. Clients download directly with signed URLs. |
| **Reconciler** (`bskcloud/reconciler.py`) | Republishes jobs whose publish was lost, re-triggers missed aggregations, rebuilds Redis counters after a Redis restart. |
| **KEDA** | Scales the worker Deployment from 0 to 16 replicas on queue depth. |

## Quick start (Docker Compose)

Requires Docker with Compose v2.

```bash
make build                 # API and worker images (Basilisk is preinstalled in the worker image)
```

```bash
make up WORKERS=4          # postgres, redis, rabbitmq, S3, api, 4 workers, reconciler
```

Open http://localhost:8000 (API key `demo-key`; the admin key is `admin-key`). The web UI
lets you pick a template, edit parameters, submit runs and sweeps, follow progress and
plot results with Plotly. Interactive API docs are at http://localhost:8000/docs and the
RabbitMQ console at http://localhost:15672 (`bsk` / `bsk`).

From the command line (`pip install -e .` for the client only, or `make install` for everything):

```bash
export BSK_API_URL=http://localhost:8000 BSK_API_KEY=demo-key
```

```bash
bskcloud submit examples/attitude_nadir.json --wait --download results/nadir
```

```bash
bskcloud sweep examples/sweep_mc_attitude.json --runs 50 --wait --download results/mc
```

## Simulation templates

| Template | What it simulates | Main outputs and metrics |
|---|---|---|
| `orbit` | Point-mass Earth gravity with optional J2 and exponential-atmosphere drag (`spacecraft`, `gravBodyFactory`, `exponentialAtmosphere`, `dragDynamicEffector`). | Altitude, osculating elements, ground track; final elements, RAAN and semi-major-axis change, altitude range, re-entry time. |
| `attitude_rw` | Rigid spacecraft with 3 orthogonal or 4 pyramid reaction wheels; inertial, nadir (`hillPoint`) or velocity pointing with `mrpFeedback` + `rwMotorTorque`; optional gravity-gradient torque, external disturbance torque and navigation noise. | Attitude and rate errors, wheel speeds and torques; settling time, steady-state error, peak wheel speed/momentum, saturation. |
| `diagnostic` | No physics: burns CPU for `work_s`, optionally fails or crashes the process at a given probability. | Used by the fault-injection and load experiments; can be disabled with `BSK_ALLOW_DIAGNOSTIC_TEMPLATE=false`. |

Each run writes `telemetry.parquet` (full time series with units in the schema
metadata), `preview.json` (downsampled series for the browser), `plots/summary.png`, and
`vizard.bin` when `simulation.vizard` is true. `GET /api/v1/templates/{name}` returns the
JSON Schema, defaults and limits for a template. A scenario is a JSON object; omitted
fields take the template defaults:

```json
{
  "template": "attitude_rw",
  "control": {"pointing_mode": "nadir", "K": 3.5, "P": 30.0},
  "reaction_wheels": {"configuration": "pyramid4", "model": "Honeywell_HR16"},
  "disturbances": {"gravity_gradient": true},
  "simulation": {"duration_s": 900, "step_s": 0.1, "log_interval_s": 1.0, "vizard": true}
}
```

`tests/correctness` checks the templates against Basilisk's own example scenarios
(the `attitude_rw` template reproduces Basilisk's `scenarioAttitudeFeedbackRW` to 1e-8)
and against theory: Kepler's period, two-body energy conservation, the J2 secular RAAN
rate, the analytic drag decay rate, and closed-loop convergence in every pointing mode.

## Sweeps and Monte Carlo campaigns

A sweep is a base scenario plus either grid parameters or random dispersions, addressed
by dotted path (list elements by index):

```json
{
  "name": "J2 nodal regression vs inclination",
  "kind": "grid",
  "base": {"template": "orbit", "environment": {"j2": true}},
  "parameters": [{"path": "orbit.inc_deg", "start": 0, "stop": 180, "num": 19}]
}
```

```json
{
  "kind": "monte_carlo", "num_runs": 200, "seed": 2026,
  "base": {"template": "attitude_rw", "control": {"pointing_mode": "nadir"}},
  "dispersions": [
    {"path": "spacecraft.inertia_kgm2.0", "distribution": "normal", "std": 0.05, "relative": true},
    {"path": "initial_attitude.omega_BN_B_deg_s.0", "distribution": "uniform", "low": -1, "high": 1}
  ]
}
```

Grid parameters combine as a Cartesian product (`values: [...]` or `start/stop/num`).
Every Monte Carlo run seed derives from the master seed and the run index, so a campaign
is reproducible and any single run can be re-run on its own. Every expanded run is
validated before anything is queued; `POST /sweeps?dry_run=true` (`bskcloud sweep --dry-run`)
returns the expansion without submitting. When the last run of a sweep reaches a terminal state, an aggregation job
writes `summary.json` (per-metric statistics, failures) and `results.csv` (one row per
run: overrides + metrics). More examples are in `examples/`.

## REST API

All endpoints are under `/api/v1` and need an `X-API-Key` header.

| Method and path | Purpose |
|---|---|
| `GET /templates`, `GET /templates/{name}` | Templates, JSON Schema, defaults, limits |
| `POST /validate` | Validate a scenario without submitting |
| `POST /simulations` | Submit one run → `202 {job_id}` |
| `GET /jobs`, `GET /jobs/{id}` | List / live status (Redis, falling back to PostgreSQL) |
| `GET /jobs/{id}/results` | Metrics and signed download links (`409` until done) |
| `GET /jobs/{id}/scenario`, `POST /jobs/{id}/rerun` | Exact scenario and seed of a run; re-run it |
| `DELETE /jobs/{id}` | Cancel a queued or running job |
| `POST /sweeps` | Submit a grid / Monte Carlo sweep (`?dry_run=true` to expand only) |
| `GET /sweeps`, `GET /sweeps/{id}` | List / progress (done, failed, running, queued) |
| `GET /sweeps/{id}/jobs`, `GET /sweeps/{id}/results` | Per-run status; aggregate summary and CSV links |
| `GET /sweeps/{id}/spec`, `GET /sweeps/{id}/attempts` | Original request; attempt history (exactly-once audit) |
| `DELETE /sweeps/{id}` | Cancel every unfinished run |
| `POST /scenarios`, `GET /scenarios`, `DELETE /scenarios/{id}` | Saved scenarios |
| `GET /me` | Your limits and current usage |
| `GET /system/stats` | Queue depth and rates, live workers (job counts for admins) |
| `POST /admin/users`, `POST /admin/users/{name}/disable` | User management (admin role) |

`/healthz` and `/readyz` are unauthenticated liveness and readiness probes.

## Python client and CLI

```python
import json

from bskcloud.client import Client

with Client("http://localhost:8000", api_key="demo-key") as c:
    job = c.run({"template": "orbit", "environment": {"j2": True, "drag": True}})   # submit + wait
    print(job["metrics"])
    c.download_results(job["job_id"], "results/orbit")

    sweep = c.submit_sweep(json.load(open("examples/sweep_grid_gains.json")))
    c.wait_sweep(sweep["sweep_id"])
    c.download_sweep_results(sweep["sweep_id"], "results/gains")
```

The client retries `429`/`5xx` and transport errors, honouring `Retry-After`. The
`bskcloud` CLI wraps it: `templates`, `template`, `validate`, `submit`, `status`, `wait`,
`results`, `cancel`, `rerun`, `jobs`, `sweep`, `sweep-status`, `sweep-wait`,
`sweep-results`, `sweep-cancel`, `sweeps`, `me`, `stats` (`bskcloud <command> -h` for options;
`--set path=value` overrides scenario fields).

Operators use `bskcloud-admin` inside the API container:

```bash
docker compose exec api bskcloud-admin create-user alice --max-runs-per-sweep 500 --max-active-jobs 2000
```

```bash
docker compose exec api bskcloud-admin dlq --limit 20
```

## Users, quotas and abuse limits

Every request carries an API key (stored as a SHA-256 hash). Limits apply per user, with
deployment-wide defaults that an admin can override per user:

| Limit | Setting (default) | Response |
|---|---|---|
| Runs in one sweep | `BSK_MAX_RUNS_PER_SWEEP` (1000) | `422` before anything is queued |
| Queued + running jobs per user | `BSK_MAX_ACTIVE_JOBS_PER_USER` (2000) | `429` |
| API requests per minute per key | `BSK_RATE_LIMIT_PER_MINUTE` (600) | `429` with `Retry-After` |
| Submissions per minute per key | `BSK_SUBMIT_RATE_LIMIT_PER_MINUTE` (60) | `429` with `Retry-After` |
| Simulated time and integration steps per run | `BSK_MAX_DURATION_S`, `BSK_MAX_INTEGRATION_STEPS` | `422` |
| Request body size | `BSK_MAX_REQUEST_BYTES` (1 MB) | `413` |
| Wall-clock time per attempt | `BSK_JOB_TIMEOUT_S` (3600) | attempt killed, retried, then dead-lettered |

All runs of a sweep are expanded and validated up front, so a malformed sweep is
rejected as a whole instead of producing thousands of failing jobs, and a job that
fails three times goes to the dead-letter queue instead of looping. Sweep runs are
published at lower priority than single runs, so a large campaign does not starve
interactive use.

## Reliability: exactly-once results on at-least-once delivery

RabbitMQ delivers at least once. Workers crash, pods are evicted and acks get lost, so
the same job can arrive more than once. Results are still recorded exactly once:

1. **Submission (transactional outbox).** Jobs are inserted in one PostgreSQL
   transaction, then published with publisher confirms, then stamped `published_at`.
   If the API dies in between, the reconciler republishes unstamped jobs.
2. **Attempt accounting.** The worker increments the job's Redis attempt counter
   *before* running it. A job that kills its worker outright (segfault, OOM) still uses
   up attempts; after `BSK_MAX_ATTEMPTS` (3) it is marked `FAILED` and rejected to the
   dead-letter queue. Every attempt is recorded in `job_attempts`; one whose worker died
   is marked `lost` when the redelivery starts.
3. **Ack after commit.** Outputs go to deterministic object keys (`jobs/<id>/...`,
   so a retry overwrites them rather than leaking files). The result is committed with a
   conditional `UPDATE jobs SET status='DONE' WHERE status NOT IN (terminal)` and an
   insert into `results` keyed by `job_id`, and only then is the message acked. A
   duplicate delivery finds the job already `DONE` and is acked without running again.
4. **Idempotent fan-in counters.** Sweep progress is not a Redis `INCR`. A Lua script
   `SADD`s the job id into the sweep's done/failed/cancelled set and returns whether it
   was new; progress is the sets' cardinality, so a job counted twice is still counted
   once. The worker whose `SADD` completes the sets queues the aggregation; a duplicate
   re-queues it only if the sweep was never summarized. Keys share a `{sweep_id}` hash
   tag to stay on one Redis Cluster slot.
5. **Repair loop.** The reconciler re-queues aggregation for sweeps whose runs are all
   terminal but were never summarized, and rebuilds the Redis sets from PostgreSQL if
   Redis lost them. Aggregation itself is idempotent (it overwrites the same files).
6. **Graceful scale-down.** On SIGTERM a worker stops consuming, finishes its current
   job and exits (`terminationGracePeriodSeconds` is 600 s on Kubernetes); a second signal aborts
   the job and requeues it without charging an attempt. AMQP heartbeats keep flowing
   while the simulation runs in the child process.

`tests/unit/test_processor.py` replays these cases (lost ack, duplicate deliveries,
poison jobs, timeouts, cancellation, shutdown) and `experiments/fault_injection.py`
kills real workers mid-sweep, then checks that result rows == `DONE` jobs == runs and
that the Redis counters match PostgreSQL.

## Configuration

Every setting in `bskcloud/config.py` is read from a `BSK_`-prefixed environment
variable. The ones you are most likely to change:

| Variable | Default | Meaning |
|---|---|---|
| `BSK_DATABASE_URL`, `BSK_REDIS_URL`, `BSK_AMQP_URL` | localhost | Service connections |
| `BSK_RABBITMQ_MANAGEMENT_URL` | unset | Enables accurate queue statistics (ready, in flight, rates) |
| `BSK_STORAGE_BACKEND` | `local` | `local`, `s3` or `gcs`, plus `BSK_STORAGE_BUCKET` and `BSK_S3_*` / `BSK_GCS_SIGNING_SERVICE_ACCOUNT` |
| `BSK_SIGNED_URL_TTL_S` | 900 | Lifetime of download links |
| `BSK_ADMIN_API_KEY`, `BSK_DEMO_API_KEY` | unset | Bootstrap users created at API startup |
| `BSK_SECRET_KEY` | dev value | HMAC key for local-storage links; set in production |
| `BSK_MAX_ATTEMPTS`, `BSK_JOB_TIMEOUT_S` | 3, 3600 | Retry budget and per-attempt wall clock |
| `BSK_WORKER_ISOLATION` | `process` | `process` (child per job, default) or `inline` |
| `BSK_WORKER_START_METHOD` | `auto` | Fork server on Linux: Basilisk, matplotlib and the storage client are loaded once and every job starts from a warm copy in ~15 ms |
| `BSK_RENDER_PLOTS` | true | Write `plots/summary.png` for each run |

## Deployment

**Kubernetes manifests** live in `deploy/k8s`: a `base` (API, worker, reconciler,
RabbitMQ, Redis, KEDA `ScaledObject`, config) and two overlays:

- `overlays/local` adds in-cluster PostgreSQL and S3 for kind or minikube:
  `make k8s-local` (needs KEDA installed).
- `overlays/gke` uses Cloud SQL (Auth Proxy sidecar), GCS through Workload Identity,
  Spot VMs for workers and a LoadBalancer for the API.

**GKE**:

```bash
cp deploy/gke/env.example deploy/gke/env    # then set PROJECT_ID, REGION, ...
```

```bash
make gke-setup     # Artifact Registry, GKE, Cloud SQL, GCS bucket, service accounts, KEDA
```

```bash
make gke-deploy    # build + push images, create secrets, apply the overlay
```

`deploy/gke/teardown.sh` removes everything. Workers request 1 vCPU each, and KEDA
scales them 0 → 16 on the length of `sim.jobs` (polling every 5 s, scale-down after 90 s
idle). The cluster autoscaler adds nodes as worker pods become pending.

## Development and tests

```bash
make install            # editable install with worker + dev extras (needs Python 3.10+, bsk wheel)
```

```bash
make test               # unit + correctness (fakeredis and SQLite; no services needed)
```

```bash
make up && make test-integration    # end-to-end against the Compose stack
```

`make proto` recompiles `proto/bskcloud/v1/simjob.proto`. The package ships a
descriptor and builds message classes from it at runtime, so generated code never
mismatches the installed protobuf runtime.

## Experiments

Scripts in `experiments/` measure the system; each writes JSON to `experiments/results/`
and `make analyze` turns the latest results into plots and `summary.md`.

| Script | Measures |
|---|---|
| `serial_baseline.py` | The same sweep run in one process, no queue or storage: the speedup reference |
| `run_scaling.py` | Makespan, throughput, speedup and efficiency for 1/2/4/8/16 workers |
| `latency_report.py` | Where a run's time goes: queue wait, Basilisk integration, outputs, upload, commit |
| `fault_injection.py` | Kills workers (or restarts RabbitMQ, flushes Redis) mid-sweep; checks exactly-once invariants |
| `autoscale_watch.py` | Queue depth vs worker replicas over time on GKE, including scale-to-zero |
| `locustfile.py` | API latency and throughput under concurrent users |

They target Compose by default and Kubernetes with `BSK_BACKEND=k8s` (worker counts are
pinned through the KEDA `paused-replicas` annotation). `make experiments` runs the local
suite: baseline, scaling for 1/2/4 workers, fault injection, load, analysis.

## Repository layout

```
bskcloud/            Python package
  api/               FastAPI app, routes, auth and quota dependencies
  scenarios/         Pydantic scenario models and sweep expansion
  sim/               Basilisk templates and output writers
  worker/            consumer loop, job processor, process executor
  client/            Python client and the bskcloud CLI
  db/                SQLAlchemy models and queries
  state.py           Redis state and Lua scripts
  queue.py           RabbitMQ topology and publishing
  storage.py         local / S3 / GCS storage with signed URLs
  aggregation.py     sweep fan-in
  reconciler.py      repair loop
proto/               protobuf schema for queue messages
web/                 HTML/JS + Plotly front end
docker/, docker-compose.yml, config/
deploy/k8s/          Kustomize base and overlays (local, gke) with KEDA
deploy/gke/          GKE setup / deploy / teardown scripts
examples/            scenarios and sweeps
experiments/         scaling, latency, fault-injection, autoscaling, load scripts
tests/               unit, correctness (vs Basilisk examples), integration
```
