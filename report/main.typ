// BSK-Cloud final report.
// Build:  make report    (or, in report/: python -c "import typst; typst.compile('main.typ', output='main.pdf')")

// ----------------------------------------------------------------------------- theme
#let doc-title = "BSK-Cloud: Spacecraft Simulation as a Service"
#set document(title: doc-title, author: "Cannon Whitney")
#set page(paper: "us-letter", margin: 1in, numbering: "1", number-align: center)
#set text(font: "New Computer Modern", size: 11pt, lang: "en")
#set par(justify: true, leading: 0.62em, spacing: 1.15em)
#set heading(numbering: "1.1")
#show heading.where(level: 1): set text(size: 13pt)
#show heading.where(level: 2): set text(size: 11.5pt)
#show heading: set block(above: 1.6em, below: 0.9em)
#show raw: set text(font: "DejaVu Sans Mono", size: 0.82em)
#set figure(gap: 0.9em)
#show figure.caption: set text(size: 9.5pt)
#show figure.where(kind: table): set figure.caption(position: top)
#set table(stroke: none, inset: (x: 5pt, y: 3.6pt))
#show table: set text(size: 10pt)
#show table: set par(justify: false)
#show table.cell.where(y: 0): set text(weight: "bold")
#set list(indent: 0.6em)
#set enum(indent: 0.6em)
#show link: set text(fill: rgb("#1a4f9c"))

// Rules for simple three-line tables.
#let toprule = table.hline(stroke: 0.7pt)
#let midrule = table.hline(stroke: 0.4pt)
#let bottomrule = table.hline(stroke: 0.7pt)

// ----------------------------------------------------------------------------- diagram helpers
// Coordinates are in centimetres from the top-left corner of the canvas.
#let u = 1cm
#let node(x, y, w, h, name, sub: none, dash: none) = place(top + left, dx: (x - w / 2) * u, dy: (y - h / 2) * u,
  rect(width: w * u, height: h * u, radius: 2pt, stroke: (thickness: 0.7pt, dash: dash), inset: 2pt,
    align(center + horizon)[#text(size: 8.5pt, weight: "bold", name)#if sub != none [ \ #text(size: 7.5pt, sub)]]))
#let arrowhead(x1, y1, x2, y2, size: 0.2) = {
  let a = calc.atan2(x2 - x1, y2 - y1)
  let corner(t) = ((x2 - size * calc.cos(a + t)) * u, (y2 - size * calc.sin(a + t)) * u)
  place(top + left, polygon(fill: black, stroke: none, (x2 * u, y2 * u), corner(26deg), corner(-26deg)))
}
#let arrow(..pts, dash: none) = {
  let p = pts.pos()
  for i in range(p.len() - 1) {
    place(top + left, line(start: (p.at(i).at(0) * u, p.at(i).at(1) * u),
                           end: (p.at(i + 1).at(0) * u, p.at(i + 1).at(1) * u),
                           stroke: (thickness: 0.7pt, dash: dash)))
  }
  arrowhead(p.at(-2).at(0), p.at(-2).at(1), p.at(-1).at(0), p.at(-1).at(1))
}
#let step(x, y, label) = context {
  let b = box(fill: white, stroke: 0.6pt, radius: 5pt, inset: (x: 3pt, y: 2pt), text(size: 7pt, weight: "bold", label))
  let s = measure(b)
  place(top + left, dx: x * u - s.width / 2, dy: y * u - s.height / 2, b)
}

// ----------------------------------------------------------------------------- title
#align(center)[
  #text(size: 18pt, weight: "bold")[BSK-Cloud]
  #v(0.1em)
  #text(size: 12.5pt)[Spacecraft Simulation as a Service, built on Basilisk]
  #v(0.7em)
  Cannon Whitney (individual project)
  #v(0.1em)
  #text(size: 10pt)[Final Project Report #h(0.4em) · #h(0.4em) December 2026 #h(0.4em) · #h(0.4em)
    #link("https://github.com/Accommodus/BSK-Cloud")[github.com/Accommodus/BSK-Cloud]]
]
#v(0.8em)

#pad(x: 2.2em)[
  #set text(size: 10pt)
  #set par(spacing: 0.8em)
  *Abstract.* BSK-Cloud is a web service that runs Basilisk spacecraft simulations on a pool of
  containerized workers. A user describes a scenario or a parameter sweep through a web form, a REST API or a
  Python client. The service validates it, fans it out as jobs over RabbitMQ, runs each job in an isolated
  child process and returns interactive plots, Parquet telemetry, Vizard replay files and per-sweep
  statistics. PostgreSQL, Redis and object storage each hold the kind of state they suit. Delivery is
  at-least-once, but results are exactly-once: an upload, commit, acknowledge order, conditional writes,
  set-based completion counting and a reconciler make every repeated delivery harmless. On one 4-core host a
  200-run Monte Carlo sweep takes 55 s with four workers, against 208 s with one worker and 137 s for the
  same runs in a single Python process. In 140 runs disrupted by worker kills, broker restarts and Redis
  wipes, every job produced exactly one result.
]

// ----------------------------------------------------------------------------- body
= Introduction

Basilisk is the open-source astrodynamics framework developed by the AVS Lab at CU Boulder
@basilisk2020 @basiliskdocs. It is fast and capable, but using it means installing the framework,
writing a Python script for every scenario and running simulations one at a time on a local
machine. That is a barrier for a student or a CubeSat team, and it becomes the bottleneck of any
design study, where mission analysis routinely calls for hundreds of Monte Carlo runs.

BSK-Cloud turns Basilisk into a web service. A user describes a scenario (orbit, spacecraft mass
properties, reaction wheels, pointing mode, disturbances, duration) through a web form, the REST API
or a Python client. The service validates it, runs it on a pool of containerized workers and returns
interactive plots, Parquet telemetry, a summary figure and a file that Basilisk's Vizard visualizer
can replay in 3D. A single request can also describe a parameter grid or a Monte Carlo study, which
the service fans out into independent jobs and summarizes when the last one finishes.

The point of the project is less the physics, which Basilisk already handles, than the distributed
system around it: decoupling a request-facing API from long-running compute with a message queue,
choosing the right store for each kind of state, scaling workers with demand, and surviving failures
without losing or duplicating work. The project had four goals:

+ *Submit and view.* Submit a scenario from a template, view orbit, attitude-error and wheel-speed
  plots in the browser, and download telemetry and the Vizard file.
+ *Fan-out.* Split a sweep of up to several hundred runs into jobs, run them in parallel and
  summarize them when the last one finishes.
+ *Scale.* Throughput grows with the number of workers.
+ *Fault tolerance.* Killing workers mid-simulation never loses a job and never produces duplicate
  results.

All four goals were met on a Docker Compose deployment of the full stack on one 4-vCPU virtual machine
(@sec-eval). The web UI runs scenarios and sweeps end to end; 200-run sweeps fan out and are summarized;
throughput grows almost linearly with the number of workers up to the host's four cores; and
fault-injection runs with worker kills, broker restarts and Redis wipes ended with exactly one result per
job. Every number in this report was measured on that machine.

= Architecture

== Components

@fig-arch shows the system and @tab-components lists its parts. The design follows the proposal; the
main additions are a reconciler process, per-user quotas and an attempt history, all motivated in
@sec-reliability.

#figure(
  box(width: 16cm, height: 7.8cm, {
    // state stores
    place(top + left, dx: 4.4 * u, dy: 4.3 * u,
      rect(width: 7.3 * u, height: 2.5 * u, radius: 3pt, stroke: (thickness: 0.6pt, dash: "dashed")))
    place(top + left, dx: 4.55 * u, dy: 4.38 * u, text(size: 7.5pt, style: "italic")[state])
    node(6.1, 5.65, 3.0, 1.3, "PostgreSQL", sub: "jobs · results · attempts")
    node(10.0, 5.65, 3.0, 1.3, "Redis", sub: "status · completion sets")
    // job path
    node(1.6, 2.5, 3.0, 1.5, "Clients", sub: [web UI · CLI \ Python client])
    node(5.9, 2.5, 3.0, 1.5, "API", sub: [FastAPI · Pydantic \ quotas · sweeps])
    node(10.2, 2.5, 3.0, 1.5, "RabbitMQ", sub: [work queues \ dead-letter queues])
    node(14.5, 2.5, 3.0, 1.5, [Workers × _N_], sub: [Basilisk image \ 1 vCPU each])
    node(14.5, 5.55, 3.0, 1.5, "Object storage", sub: [S3 API \ signed URLs])
    node(10.2, 0.55, 2.6, 0.9, "Reconciler", sub: "repair loop", dash: "dashed")
    arrow((3.1, 2.5), (4.4, 2.5))
    arrow((7.4, 2.5), (8.7, 2.5))
    arrow((11.7, 2.5), (13.0, 2.5))
    arrow((5.9, 3.25), (5.9, 4.3))
    arrow((13.4, 3.25), (11.7, 4.6))
    arrow((14.5, 3.25), (14.5, 4.8))
    arrow((14.5, 6.3), (14.5, 7.5), (1.6, 7.5), (1.6, 3.25))
    arrow((10.2, 1.0), (10.2, 1.75), dash: "dashed")
    step(3.75, 2.5, "1")
    step(5.9, 3.78, "2")
    step(8.05, 2.5, "3")
    step(12.35, 2.5, "4")
    step(12.55, 3.92, "5, 7")
    step(14.5, 4.02, "6")
    step(8.0, 7.5, "8")
  }),
  caption: [Architecture. Solid arrows are the job path, numbered as in @sec-path. Steps 2, 5 and 7
    write both state stores. Dashed: the reconciler republishes lost messages and repairs sweep
    state.],
) <fig-arch>

#figure(
  placement: auto,
  table(
    columns: (auto, auto, 1fr),
    align: (left, left, left),
    toprule,
    [Component], [Technology], [Role],
    midrule,
    [Simulation engine], [Basilisk 2.12 (`bsk`)], [Orbit and attitude dynamics, reaction wheels, flight-software modules, Vizard files],
    [REST API], [FastAPI @fastapi, Pydantic], [Validation, sweep expansion, quotas, job creation, status, signed links, web UI],
    [Encoding], [Protobuf @protobuf, JSON, Parquet], [Queue messages, public API, telemetry time series],
    [Message queue], [RabbitMQ 3.13], [Durable work queues, priorities, acknowledgements, dead-letter queues],
    [Workers], [Docker image with Basilisk], [Run one job at a time in a child process, upload outputs, commit results],
    [Database], [PostgreSQL 16], [Users, sweeps, jobs, results and every attempt],
    [Key-value store], [Redis 7], [Live status, sweep completion sets, attempt counters, rate limits],
    [Object storage], [S3-compatible (SeaweedFS)], [Outputs, served by signed URLs],
    [Orchestration], [Docker Compose], [Runs the whole stack, with the number of workers set at start-up],
    [Front end], [HTML/JS, Plotly], [Scenario builder, run and sweep pages, interactive plots],
    bottomrule,
  ),
  caption: [Components as built.],
) <tab-components>

The project uses seven of the nine datacenter building blocks listed in the assignment: an API, message
encoding, a message queue, a database, a key-value store, containers, and a storage service. Each
carries a different kind of state. PostgreSQL holds what must survive anything (who submitted what,
which results exist). Redis holds what changes many times per second and is read constantly (status,
progress, counters), so polling never touches the database. Object storage holds large write-once
files that clients download directly. RabbitMQ holds the work that has not been done yet.
@sec-choices explains each choice and its trade-offs.

== Data path <sec-path>

The numbered steps match @fig-arch.

+ *Submit.* A client sends `POST /simulations` (one run) or `POST /sweeps` (a base scenario plus
  grid parameters or Monte Carlo dispersions) as JSON with an API key. Pydantic validates every field;
  a sweep is expanded and every resulting run validated before anything is queued, and per-user limits
  are checked (@sec-quotas).
+ *Record.* The API seeds each job's status as `QUEUED` in Redis and inserts the sweep and one job row
  per run into PostgreSQL in a single transaction.
+ *Publish.* For each job the API publishes a protobuf `SimJob` message (job and sweep IDs, template,
  validated parameters, random seed, output prefix, submission time) as a persistent message with
  publisher confirms, then stamps the rows' `published_at` column. Single runs get a higher message
  priority than sweep runs, so one large study does not starve interactive users.
+ *Consume.* Workers hold at most one unacknowledged message (prefetch 1) @rabbitprefetch, so a busy
  worker never hoards jobs. Before running a job the worker increments its attempt counter in Redis.
+ *Run.* The worker forks a child process from a warm fork server, builds the Basilisk simulation from
  the template and parameters, and runs it under a wall-clock timeout, writing `RUNNING` and progress
  to Redis. The parent keeps servicing AMQP heartbeats while it waits.
+ *Upload.* Telemetry, preview, summary plot and Vizard file go to `jobs/<job_id>/` in object storage.
+ *Commit, then acknowledge.* The worker records the result in PostgreSQL, adds the job to its sweep's
  completion set in Redis and only then acknowledges the message. The worker that completes a sweep
  publishes an `AggregateJob`; any worker consumes it and writes `summary.json` (per-metric statistics)
  and `results.csv` (one row per run).
+ *Download.* `GET /jobs/{id}/results` returns metrics from PostgreSQL and short-lived signed URLs.
  The browser fetches the preview directly from the bucket and draws it with Plotly, so large files
  never pass through the API.

== Component choices <sec-choices>

This section takes each component in turn: what it does, why I chose it over the alternatives, what it
costs, and which other components it talks to.

*Basilisk (simulation engine).* _Purpose:_ the orbit and attitude dynamics, reaction-wheel models and
flight-software modules behind every run. _Why:_ it is open source, written in C++ with a Python
interface, ships tested modules for exactly the scenarios the service offers, and writes Vizard files
for 3D playback. _Trade-offs:_ it is a large native dependency, so it lives only in the worker image, and a
simulation that crashes takes its whole process down, which is why each job runs in its own child process. _Interactions:_ called only by workers, from the template code.

*FastAPI and Pydantic (REST API).* _Purpose:_ the single entry point for clients: validation, sweep
expansion, quotas, job creation, status and download links. _Why:_ Pydantic models describe each
template's parameters once and give both request validation and a JSON Schema, which the web UI turns
into its form; FastAPI adds OpenAPI documentation, and the Python ecosystem matches Basilisk's. _Trade-offs:_
Python is slower than Go or Java for request handling, which does not matter here because the API does
no simulation work (status reads take 4–5 ms, @sec-api). An RPC framework such as gRPC was not
used because browsers and scripts call the API directly. _Interactions:_ writes jobs to PostgreSQL,
seeds status in Redis, publishes to RabbitMQ and signs object-storage URLs.

*Protobuf, JSON and Parquet (encoding).* _Purpose:_ protobuf encodes the `SimJob` and `AggregateJob`
queue messages, JSON is the public API format, and Parquet stores telemetry. _Why:_ protobuf gives a
typed, versioned, compact contract between the API and workers, and Basilisk already uses it for Vizard
files; JSON is what browsers and scripts expect; Parquet is columnar and compressed, keeps units in its
schema and loads directly into pandas. _Trade-offs:_ protobuf needs generated code and couples versions,
which I avoided by shipping the compiled schema descriptor (@sec-learned); messages are not
human-readable in the broker's UI. _Interactions:_ API to RabbitMQ to workers (protobuf), clients to API
(JSON), workers to object storage to clients (Parquet).

*RabbitMQ (message queue).* _Purpose:_ holds the work that has not been done and hands it to workers one
job at a time. _Why:_ per-message acknowledgements with redelivery, prefetch limits, message priorities
and dead-letter exchanges are exactly the features a job queue needs, and its queue length can drive an
autoscaler. Redis lists would lose jobs whose worker dies; Kafka's partitioned log suits event streams
better than individually acknowledged long jobs; Cloud Pub/Sub would tie local development to Google
Cloud. _Trade-offs:_ delivery is at-least-once, so duplicates must be handled (@sec-reliability); it is
one more stateful service to run, and a single node is a single point of failure, although queues and
messages survive its restart. _Interactions:_ the API and the reconciler publish; workers consume and
publish aggregation jobs.

*Workers in Docker containers.* _Purpose:_ run simulations, upload outputs, commit results and aggregate
sweeps. _Why:_ a container image freezes Basilisk and its Python stack, so every worker is identical and
the pool scales by starting more copies; one CPU per container makes throughput predictable. Each job
runs in a child process from a warm fork server so a crash or hang kills only that job. _Trade-offs:_ the
fresh child adds about 0.1 s per run (@sec-overhead), and images are large because of Basilisk.
_Interactions:_ consume from RabbitMQ, write status to Redis, write results and attempts to PostgreSQL,
upload to object storage.

*PostgreSQL (database).* _Purpose:_ the durable record of users, API keys, sweeps, jobs, results and every
attempt. _Why:_ transactions and conditional updates are what makes the result commit exactly-once
(`UPDATE ... WHERE status NOT IN (terminal)`, primary key on the result), and relational queries suit
sweep summaries and the attempt history. A document store would make these guarantees harder.
_Trade-offs:_ every run costs a few writes (about 0.04 s including the Redis update and acknowledgement),
and a single primary limits write throughput at very large scale. _Interactions:_ written by the API and
workers, read by the API, and used by the reconciler to rebuild Redis state.

*Redis (key-value store).* _Purpose:_ fast-changing state: job status and progress, sweep completion sets,
attempt counters, rate-limit buckets and the worker registry. _Why:_ in-memory reads and writes take well
under a millisecond, so clients can poll without loading the database, and Lua scripts make "add this job
to the done set and tell me if the sweep is complete" a single atomic step. _Trade-offs:_ data can be lost
on restart, so nothing in Redis is the only copy: status falls back to PostgreSQL and the reconciler
rebuilds the sets, which the fault-injection experiment exercised by flushing Redis twice.
_Interactions:_ written by the API and workers, read by the API and the web UI's polling.

*Object storage (S3 API, SeaweedFS).* _Purpose:_ the output files of every run and sweep. _Why:_ files of
megabytes do not belong in a database or a message, object storage is cheap and scales without limit, and
signed URLs let browsers download directly so large files never pass through the API. The S3 API runs the
same against SeaweedFS locally and cloud stores. _Trade-offs:_ no transactions, so outputs go to
deterministic keys and a retry overwrites them; signed URLs must be signed for the host the browser uses.
_Interactions:_ workers upload, the API signs URLs, clients download.

*Reconciler.* _Purpose:_ a small loop that repairs what the other components can leave behind: jobs
committed but never published, sweeps whose aggregation was lost, and Redis state after a wipe. _Why:_ a
transactional outbox is simpler than a distributed transaction across PostgreSQL and RabbitMQ.
_Trade-offs:_ repairs happen on a timer (30 s for unpublished jobs), not instantly. _Interactions:_ reads
PostgreSQL, publishes to RabbitMQ and rewrites Redis.

*Docker Compose (orchestration).* _Purpose:_ starts the whole stack with one command and sets the number
of workers. _Why:_ the same images run on a laptop or a VM, and health checks order start-up. _Trade-offs:_
everything runs on one machine, so the services compete for CPU (@sec-api), and the worker count is fixed
at start-up.

*Web front end (HTML, JavaScript, Plotly).* _Purpose:_ scenario builder, run and sweep pages, interactive
plots and a system page with queue depth and workers. _Why:_ a single static page needs no build step and
is served by the API; Plotly gives zoomable plots from the preview files. _Trade-offs:_ progress is polled
rather than pushed. _Interactions:_ calls the API and fetches outputs from object storage.

*Hardware.* All development and measurements used one virtual machine with 4 vCPUs (Intel Xeon,
2.30 GHz) and 15 GB of memory. Each worker container is limited to one CPU and 1.5 GB; the other services
share the remaining capacity.

= Implementation

The code is a single Python package (`bskcloud`) with entry points for the API, the worker, the
reconciler, the client CLI and an admin CLI, plus a static web front end. It is about 6,500 lines of
Python and 700 of JavaScript, with 1,600 lines of tests and 1,000 of experiment scripts.

== Simulation templates

A template is a Pydantic model describing its parameters, defaults and limits, and a function that
builds and runs the Basilisk simulation and writes outputs. Two physical templates are implemented:

- *`orbit`*: point-mass Earth gravity, optional J2 and atmospheric drag (exponential atmosphere with
  a drag effector), stopping early on re-entry. Outputs altitude, osculating elements and ground
  track; metrics include final elements, change in RAAN and semi-major axis, altitude range and
  re-entry time.
- *`attitude_rw`*: a rigid spacecraft with three orthogonal or four pyramid reaction wheels (five
  catalogue wheel models), inertial, nadir or velocity pointing using Basilisk's `mrpFeedback` and
  `rwMotorTorque` flight-software modules, optional gravity-gradient and constant disturbance torques,
  and navigation noise. Metrics include settling time, final and RMS pointing error, peak wheel speed
  and momentum, and saturation flags.

A third template, `diagnostic`, burns a requested amount of CPU and can fail or crash the process with
a given probability. It exists to drive the fault-injection and load experiments with a controlled
workload and can be disabled in production.

Every run writes `telemetry.parquet` (all logged signals, with units in the schema metadata),
`preview.json` (downsampled series for the browser), `plots/summary.png` and, if requested,
`vizard.bin`. `GET /templates/{name}` publishes each template's JSON Schema, which the web UI uses to
generate its form, so adding a template needs no front-end change.

== Sweeps and reproducibility

A sweep is a base scenario plus either grid parameters (a Cartesian product of value lists or ranges)
or dispersions (normal or uniform, absolute or relative to the base value), each addressed by a dotted
path such as `spacecraft.inertia_kgm2.0`. Every run's seed is derived from the sweep's master seed and
the run index, and the job stores its exact scenario and seed, so any single Monte Carlo sample can be
re-run on its own (`POST /jobs/{id}/rerun`) with identical inputs.

== Workers

A worker consumes one message at a time and runs each job in a child process, so a segmentation fault
or memory blow-up in Basilisk kills only the child, and a hung job can be stopped by its wall-clock
timeout. Children come from a fork server that has already imported Basilisk, matplotlib, pyarrow and
the storage client @pymultiprocessing, so a child starts in about 15 ms instead of re-importing them for
every job. On `SIGTERM` (for example when the stack is scaled down) a worker stops consuming, finishes its current
job and exits; a second signal aborts the job and requeues it without charging an attempt.

== Front end, client and tools

The web UI is a single page of plain JavaScript with Plotly: a template-driven scenario builder,
sweep definition, live run and sweep pages, sweep statistics with histograms and parameter scatter
plots, and a system page showing queue depth and workers. The Python client wraps the API with
retries on `429` and `5xx` responses (honouring `Retry-After`), and the `bskcloud` CLI exposes it for
scripts. `bskcloud-admin` creates users and keys and inspects the dead-letter queue.

== Deployment

The whole stack (PostgreSQL, Redis, RabbitMQ, an S3-compatible store, API, workers, reconciler) runs
under Docker Compose, which was used for all development and every measurement in this report. The
number of workers is a start-up parameter (`make up WORKERS=n`), and each worker container is limited to
one CPU and 1.5 GB of memory.

= Exactly-once results on at-least-once delivery <sec-reliability>

RabbitMQ guarantees at-least-once delivery when consumers acknowledge after processing
@rabbitconfirms: a message whose consumer dies before acknowledging is redelivered. Workers die,
containers are stopped and acknowledgements get lost, so the same job can and does arrive more than once.
The design goal is that the _effect_ of a job, one result row and one count toward its sweep, happens
exactly once anyway @kleppmann2017. Five mechanisms provide this.

*Ordering.* A worker uploads outputs, then commits the result, then acknowledges. Outputs go to
deterministic keys under `jobs/<job_id>/`, so a retry overwrites rather than leaks files.

*Conditional commit.* The result is recorded with
`UPDATE jobs SET status = 'DONE' WHERE id = :id AND status NOT IN (terminal states)` and an insert
into `results`, whose primary key is the job ID. Only the attempt whose update changes a row records
the result; a redelivered job that is already `DONE` is acknowledged without running.

*Attempt accounting.* The Redis attempt counter is incremented _before_ a job runs. A job that kills
its worker outright (segmentation fault, out-of-memory kill) never reports an outcome, but it still uses
up attempts; after three it is marked `FAILED` and rejected to the dead-letter queue @rabbitdlx instead
of looping. Every attempt is recorded in `job_attempts`; one whose worker died is closed as `lost`
when the redelivery starts.

*Idempotent fan-in.* The proposal counted completed jobs with `INCR`, which is not idempotent: a
redelivered job would be counted twice and could trigger aggregation early. Instead a Lua script
@redislua adds the job ID to the sweep's done, failed or cancelled set and returns whether it was new
and how many distinct jobs have finished. Adding a member twice is a no-op, so a duplicate can never
inflate progress. The worker whose addition completes the sets publishes the aggregation job.

*Repair loop.* The reconciler covers the windows the other mechanisms leave open. If the API dies
between committing jobs and publishing them, the rows stay unpublished and are republished after 30 s
(a transactional outbox @outbox). If the worker that completed a sweep dies before publishing the
aggregation, the reconciler finds sweeps whose jobs are all terminal but that have no summary. If
Redis loses its data, status reads fall back to PostgreSQL and the reconciler rebuilds the completion
sets. Every repair is idempotent, so republishing a job that was in fact delivered is harmless.

@tab-failures walks through the failure cases and what keeps each one safe.

#figure(
  table(
    columns: (auto, 1fr),
    align: (left, left),
    toprule,
    [Failure], [What happens],
    midrule,
    [Worker killed mid-run], [The connection drops, RabbitMQ redelivers the message, the next attempt closes the old one as `lost` and overwrites its partial outputs.],
    [Worker dies after commit, before ack], [The redelivery finds the job `DONE` and is acknowledged without running; the completion set ignores the repeat.],
    [Same job delivered twice at once], [Both may run; the conditional update lets exactly one record its result.],
    [Job crashes every worker that runs it], [The attempt counter, charged before running, stops it after three attempts: `FAILED`, dead-lettered.],
    [Job hangs], [The wall-clock timeout kills the child; the attempt is retried, then dead-lettered.],
    [API dies after commit, before publish], [The reconciler republishes rows with no `published_at` (outbox).],
    [Aggregation never published], [The reconciler re-queues it for sweeps whose jobs are all terminal.],
    [Redis loses its data], [Status falls back to PostgreSQL; the reconciler rebuilds sweep sets from it.],
    [RabbitMQ restarts], [Queues and messages are durable and unacknowledged messages return to the queue. Workers reconnect with backoff or, in a case found by fault injection, exit and are restarted by Docker (@sec-faults).],
    [Scale-down (`SIGTERM`)], [The worker finishes its current job before exiting; prefetched messages are returned.],
    bottomrule,
  ),
  caption: [Failure cases and how each keeps results exactly-once.],
) <tab-failures>

== Quotas and abuse limits <sec-quotas>

A peer reviewer pointed out that unbounded access to the sweeps endpoint is a risk: one bad request
could enqueue thousands of failing jobs. Every request now carries an API key (stored as a SHA-256
hash), and each user has limits with deployment-wide defaults that an administrator can override:
runs per sweep (`422` before anything is queued), queued plus running jobs (`429`), requests and
submissions per minute (`429` with `Retry-After`), plus deployment limits on simulated duration and
integration steps per run, request size, and wall-clock time per attempt. Because a sweep is expanded
and validated as a whole before it is queued, a malformed sweep is rejected outright, and a job that
fails three times is dead-lettered instead of retried forever.

The other reviewer asked how duplicate jobs would be kept from inflating the Redis completion counters
when workers fail and tasks are retried. That question changed the design: the counters became sets,
as described above, and the fault-injection experiment checks the result directly.

= Testing and correctness <sec-testing>

The project has 128 automated tests in three suites (`make test-unit`, `make test-correctness`,
`make test-integration`), and all of them pass.

*Unit tests (110)* run the API, the worker's message handling, the reconciler and the Redis scripts in one
process against SQLite, fakeredis, an in-memory queue and local storage, so they need no running services.
Besides validation, sweep expansion, authentication, quotas and the client's retry logic, most of them
exercise the delivery cases of @tab-failures directly. A result whose acknowledgement is lost is not
re-run when it is redelivered; duplicate deliveries do not inflate the sweep counters; the conditional update
rejects a second writer; a job that crashes its worker is dead-lettered after three attempts; a killed
worker's attempt is closed as `lost`; a shutdown requeues the job without charging an attempt; and the
reconciler republishes jobs lost in a broker outage, rebuilds the counters after Redis loses its data and
recovers a lost aggregation message. Executor tests crash and time out real child processes, and a
regression test forks Parquet-writing jobs from a preloaded worker to guard against the deadlock described
in @sec-learned.

*Physics tests (10)* compare the templates with references that do not use BSK-Cloud
(@tab-correctness). Orbit runs are checked against closed-form results: Kepler propagation over two
periods of an orbit with $a = 8000$ km and $e = 0.1$; conservation of energy and semi-major axis over
6000 s; the secular nodal-regression rate caused by $J_2$, $dot(Omega) = -3/2 thin n J_2 (R slash p)^2 cos i$,
over one day at $a = 7078$ km and $i = 51.6 degree$; and the decay rate of a circular orbit at 400 km under
drag, $dot(a) = -rho sqrt(mu a) thin C_D A slash m$, over five orbits. The attitude template is checked against Basilisk's own
`scenarioAttitudeFeedbackRW` example, rebuilt in the test suite directly from Basilisk modules, and
reproduces its trajectories exactly. Two further tests check that a re-entering orbit stops early and that a
constant disturbance torque loads the wheels.

#figure(
  table(
    columns: (auto, auto, auto, auto),
    align: (left, left, left, left),
    toprule,
    [Check], [Reference], [Tolerance], [Measured],
    midrule,
    [Kepler orbit, 2 periods], [Kepler's equation], [position < 5 m], [max 0.76 m],
    [Energy, 6000 s], [constant], [relative < $10^(-8)$], [$2.6 times 10^(-11)$],
    [Semi-major axis, same run], [constant], [< 1 m], [0.18 mm],
    [$J_2$ nodal regression, 1 day], [$dot(Omega) = -4.299 degree$/day], [2 %], [$-4.316 degree$/day (0.4 %)],
    [Drag decay at 400 km, 5 orbits], [$dot(a) = -276.0$ m/day], [15 %], [$-276.2$ m/day (0.08 %)],
    [Attitude, 600 s, 601 samples], [Basilisk example], [MRP $10^(-8)$, wheels $10^(-4)$ rpm], [identical],
    [Closed loop, 3 modes, 900 s], [convergence], [< 0.1°, no saturation], [0.006°, 0.016°, 0.016°],
    bottomrule,
  ),
  caption: [Physics checks of the templates, which run the service's own template code. The closed-loop row
    lists inertial, nadir and velocity pointing.],
) <tab-correctness>

*Integration tests (8)* run through the Python client against the live Compose stack: health and
authentication, an attitude job end to end (including downloading its outputs through signed URLs and
reading the Parquet file), an orbit job with $J_2$, a sweep's fan-out and aggregation, a poison job that
ends up dead-lettered, transient failures that are retried, and the per-sweep run cap. I also drove the web
UI with a scripted headless browser (Playwright): submitting a run, defining a sweep, and opening the result,
sweep and system pages.

== Debugging

Every component writes structured JSON logs, and each line carries the job, sweep and worker IDs, so one
job can be followed from the API request through the worker to the commit with `make logs` and a
filter. The RabbitMQ management UI (port 15672) shows queue depth, unacknowledged and dead-lettered
messages; `bskcloud-admin dlq` prints dead-lettered jobs without removing them; `redis-cli` and `psql`
show live status and the database rows. The attempts endpoint (`GET /sweeps/{id}/attempts`) summarizes
every attempt of a sweep, which made the exactly-once invariants checkable instead of a matter of reading
logs. Because every job stores its scenario and seed, a failed run can be re-run alone with identical
inputs.

The experiments themselves found several bugs. Fault injection showed that attempts of killed workers
stayed `running` forever (now closed as `lost` when the job is redelivered, with a unit test), and that
workers exit instead of reconnecting when the broker restarts (@sec-faults). A forked child that hung on its
first Parquet write led to the fork-server design (@sec-learned). Timing each stage of a run showed that
output writing, not Basilisk, dominated, and led to preloading pandas and warming matplotlib in the fork
server. Walking through the UI with the scripted browser found a sweep page that stopped refreshing, and
reviewing its charts found a system page that put two scales on one axis; both were fixed.

= Evaluation <sec-eval>

The evaluation covers four experiments: scaling, where the time of a run goes, API latency under
load, and fault tolerance. @tab-success at the end of this section compares the results with the
criteria of success set in the proposal.

== Setup

All experiments ran on one virtual machine with 4 vCPUs (Intel Xeon, 2.30 GHz) and 15 GB of memory,
under Docker 29.9 and Compose 5.7. Each worker container is limited to one CPU and 1.5 GB. The API,
PostgreSQL, Redis, RabbitMQ, the object store, the reconciler and the load generators share the same host.

The workload is `examples/sweep_mc_attitude.json`, a 200-run Monte Carlo study of the `attitude_rw`
template: nadir pointing with gravity-gradient torque for 600 s of simulated time at a 0.1 s step, logged
every 2 s, with dispersed inertia (normal, 5 % per axis), initial body rates (uniform, ±1, ±1 and
±2 deg/s) and initial wheel speeds (normal, $sigma = 500$ rpm). Each run writes all outputs except the
Vizard file. The serial baseline (`experiments/serial_baseline.py`) runs the same 200 scenarios one after
another in a single Python process inside the worker image, with the same templates and output writers but
no queue, database or object storage. It takes 137.5 s, or 0.69 s per run.

== Scaling <sec-scaling>

Each worker count ran the full 200-run sweep twice, submitted all at once to an idle system
(@tab-scaling, @fig-scaling). The two repetitions differ by at most 2 %, and every run succeeded.

#figure(
  table(
    columns: (auto, auto, auto, auto, auto, auto, auto),
    align: (right, right, right, right, right, right, right),
    toprule,
    [Workers], [Makespan (s)], [Runs/s], [Speedup vs 1 worker], [Speedup vs serial], [Median queue wait (s)], [Mean run step (s)],
    midrule,
    [1], [208.5], [0.96], [1.00], [0.66], [103.2], [0.95],
    [2], [103.0], [1.94], [2.02], [1.33], [51.2], [0.94],
    [4], [55.3], [3.62], [3.77], [2.49], [27.1], [0.99],
    [8], [59.1], [3.38], [3.53], [2.33], [27.5], [2.12],
    bottomrule,
  ),
  caption: [Scaling of the 200-run sweep, means of two repetitions. The serial baseline takes 137.5 s.],
) <tab-scaling>

#figure(
  placement: auto,
  image("figures/scaling.svg", width: 92%),
  caption: [Scaling with the number of workers on a 4-vCPU host (dotted line). Points are means of two
    repetitions; error bars on the makespan span both and are smaller than the markers. Speedup is relative to
    the serial baseline (the dashed line is ideal scaling), and efficiency is that speedup divided by the
    number of workers.],
) <fig-scaling>

Throughput grows almost linearly with the number of workers up to the host's four cores: two workers are
2.02 times as fast as one and four are 3.77 times as fast, a parallel efficiency of 94 % relative to one
worker. Eight workers are slower than four. Eight single-threaded processes now share four cores, so the
mean run step more than doubles to 2.1 s, and the extra contention costs about 7 % of throughput. Four
workers is therefore the best setting on this host.

Against the serial baseline the picture is less flattering. One worker takes 52 % longer than the plain
loop (208.5 s against 137.5 s), so four workers are only 2.49 times as fast as the baseline. @sec-overhead
breaks this overhead down.

When a whole sweep is submitted at once, queue wait dominates the time from submission to result: the median
run waits 103 s with one worker and 27 s with four, halving with each doubling of the workers up to the
core count. The run itself takes about 1 s.

== Where the time goes <sec-overhead>

Every job records its queue wait, its run step (building the simulation, Basilisk's integration and
writing the outputs), the integration alone, the upload, and the commit, status update and acknowledgement.
To separate the cost of the process model from the rest of the service, a separate benchmark
(`experiments/child_overhead.py`, `make overhead`) ran the first 40 scenarios of the sweep inside the worker
image twice: once one after another in a single process, and once each in a fresh child of a fork server
preloaded exactly as a worker's is. @tab-overhead puts the two side by side with the service's own
timings.

#figure(
  table(
    columns: (auto, auto, auto, auto, auto),
    align: (left, right, right, right, right),
    toprule,
    [Mean per run (s)], [One process], [Fresh child], [Service, 1 worker], [Service, 4 workers],
    midrule,
    [Basilisk integration], [0.112], [0.117], [0.137], [0.138],
    [Build and write outputs], [0.634], [0.736], [0.803], [0.845],
    [Upload outputs], [–], [–], [0.042], [0.050],
    [Commit, status, acknowledge], [–], [–], [0.039], [0.045],
    midrule,
    [Total], [0.746], [0.853], [1.021], [1.078],
    bottomrule,
  ),
  caption: [Per-run time. The first two columns are the benchmark (40 scenarios, no queue, database or
    storage); the last two are the first repetition of the scaling experiment (200 runs each).],
) <tab-overhead>

Basilisk is the smallest part of a run: about 0.11 s of integration, against 0.63 s for writing the
Parquet telemetry, the browser preview and the summary plot. A fresh child adds 0.11 s per run (14 %),
most of it in output writing, presumably because whatever a long-lived process caches across runs has to be
rebuilt in every child. Inside the service the run step takes another 0.09 s. Part of that is visible in the
integration time, which includes a check of the job's cancellation flag in Redis before each of the 50
chunks the run is split into, a check the benchmark skips; the rest I did not break down further. Upload and
commit add 0.04 s each. With four workers every stage is a few percent slower again, because the workers
compete with each other and with the other services for the same cores.

Together these explain the roughly 0.35 s per run by which one worker trails the serial baseline: about a
third is process isolation, a third the service's own work in the run step and a third storage and
database round trips. The two single-process measurements, 0.69 s for all 200 scenarios and 0.75 s for the
first 40, differ by the choice of scenarios and by run-to-run noise. For this workload the overhead is
large because each simulation is short; for a run that simulates hours rather than minutes it would be
negligible.

== API under load <sec-api>

Status polling must stay fast while the workers are busy. Locust @locust simulated 50 read-only users,
each waiting 0.5–2 s between requests that mix status polls, job listings, result look-ups, template
fetches and validation, about 40 requests per second in total. They ran for 60 s on an idle system and then
for 140 s while a 200-run sweep ran on four workers (@tab-api).

#figure(
  table(
    columns: (auto, auto, auto, auto, auto, auto, auto),
    align: (left, right, right, right, right, right, right),
    toprule,
    table.header(
      table.cell(rowspan: 2, align: bottom)[Endpoint], table.cell(colspan: 3, align: center)[Idle system],
      table.cell(colspan: 3, align: center)[During sweep],
      [p50 (ms)], [p95 (ms)], [p99 (ms)], [p50 (ms)], [p95 (ms)], [p99 (ms)],
    ),
    midrule,
    [`GET /jobs/{id}` (status)], [4], [7], [15], [4], [10], [18],
    [`GET /jobs` (list of 20)], [9], [42], [93], [10], [28], [70],
    [`GET /jobs/{id}/results`], [8], [14], [23], [8], [20], [29],
    [`GET /templates`], [4], [5], [11], [4], [8], [12],
    [`POST /validate`], [4], [6], [10], [4], [8], [13],
    midrule,
    [All (2,393 and 5,596 requests)], [4], [12], [42], [5], [13], [31],
    bottomrule,
  ),
  caption: [API response times with 50 polling users, before and during a 200-run sweep. No request failed.],
) <tab-api>

Response times barely moved. The median stayed at 4–5 ms, the 95th percentile of status checks went from
7 to 10 ms, and no request failed, because status reads come from Redis rather than PostgreSQL and the API
does no simulation work. The sweep itself took 61.0 s instead of 55.3 s, 10 % longer, because the API,
Redis, PostgreSQL and the load generator took CPU time from the workers on the same four cores. An
earlier mixed
test with 20 users that also submitted simulations (15.5 requests per second) had a median of 4 ms and a
95th percentile of 17 ms, also without failures.

== Fault tolerance <sec-faults>

The fault-injection script (`experiments/fault_injection.py`) submits a sweep of `diagnostic` jobs, each
burning 3 s of CPU, and injects faults at fixed intervals while it runs. When the sweep is finished it
checks four invariants against the attempts endpoint, the database and Redis: every run is `DONE`, the
number of result rows equals the number of done jobs, the Redis counters match the database, and the
sweep's summary was written. Two configurations were run (@tab-faults, @fig-faults):

- *Worker kills:* 60 runs on three workers, five `SIGKILL`s of a busy worker about every 6.5 s; a killed
  worker comes back after 5 s.
- *Mixed:* 80 runs on four workers, six faults about every 8.5 s cycling through a worker kill, a broker
  restart and a Redis `FLUSHALL`.

#figure(
  table(
    columns: (auto, auto, auto),
    align: (left, center, center),
    toprule,
    [], [Worker kills], [Mixed],
    midrule,
    [Runs], [60], [80],
    [Worker kills / broker restarts / Redis flushes], [5 / 0 / 0], [2 / 2 / 2],
    [Time to finish (s)], [80], [86],
    [Attempts: succeeded / lost / duplicate], [60 / 4 / 0], [80 / 2 / 6],
    [Redelivered attempts], [4], [8],
    [Result rows], [60], [80],
    midrule,
    [Every run `DONE`], [pass], [pass],
    [Result rows equal done jobs], [pass], [pass],
    [Redis counters match database], [pass], [pass],
    [Sweep summary written], [pass], [pass],
    bottomrule,
  ),
  caption: [Fault injection. "Lost" attempts belong to killed workers; "duplicate" attempts are redeliveries of
    jobs that were already `DONE`, acknowledged without running.],
) <tab-faults>

#figure(
  placement: auto,
  grid(columns: 1, row-gutter: 0.5em,
    image("figures/fault_injection.svg", width: 86%),
    text(size: 9pt)[(a) Worker kills],
    v(0.3em),
    image("figures/fault_injection_mixed.svg", width: 86%),
    text(size: 9pt)[(b) Worker kills, broker restarts and Redis flushes],
  ),
  caption: [Completed runs over time while faults are injected (dotted lines).],
) <fig-faults>

In both runs every job finished with exactly one result. With worker kills only, four of the five kills
left an attempt behind that was closed as `lost` when its message was redelivered; the redelivered jobs ran
again and completed, and progress continued at a slightly lower rate while a worker was missing.

The mixed run exercised the other recovery paths. When the broker restarted, workers that had just
committed a result could not acknowledge it, so six messages were redelivered for jobs that were already
`DONE`; the workers recognized them and acknowledged them without running them again. Each broker restart
stopped progress for about 9 s (@fig-faults b). The broker takes a few seconds to come back, and the
workers recover by restarting: after the broker closes the connection, the client library raises an
exception that the worker's reconnect loop does not catch, so the worker exits and Docker restarts it,
which with the fork server's warm-up takes about 4 s. Recovery is correct but slower than it needs to be,
and the fix is a broader `except` clause in the worker's main loop. Both Redis flushes happened to fall
inside these pauses, so their own effect cannot be separated in this run; status reads fell back to
PostgreSQL in the meantime, and the counters matched the database at the end.

== Summary against the proposal

@tab-success compares each experiment with the criterion of success that the proposal set for it.

#figure(
  placement: auto,
  table(
    columns: (auto, 1fr, 1fr),
    align: (left, left, left),
    toprule,
    [Experiment], [Success criterion from the proposal], [Result],
    midrule,
    [Scaling], [Near-linear speedup until nodes are saturated], [Met up to the host's 4 cores: 3.77× with 4 workers, and no gain from 8],
    [], [Per-job overhead small relative to run time], [Not met for this workload: about 0.35 s of overhead on a 0.69 s run],
    [Latency breakdown], [Clear picture of where time goes; queue wait shrinks as workers scale up], [Met: @tab-overhead; median queue wait falls from 103 s to 27 s with 1 to 4 workers],
    [API under load], [Low p95 for status checks; polling does not affect job throughput], [Low p95: 10 ms for status checks during a sweep. Throughput: the sweep was 10~% slower, because the API and the workers share four cores],
    [Fault tolerance], [Every job finishes exactly once], [Met with worker kills, broker restarts and Redis flushes],
    bottomrule,
  ),
  caption: [Results against the proposal's definition of success.],
) <tab-success>

= Discussion

== What I learned <sec-learned>

*Delivery guarantees push work into the application.* RabbitMQ provides at-least-once delivery, not
exactly-once. Exactly-once _results_ had to be assembled from an ordering rule (upload, commit,
acknowledge), conditional writes, keys derived from the job ID and idempotent counting. The hard part
was not the main path but the pieces that look harmless, such as a counter or the decision of who
triggers aggregation, each of which has to behave correctly when it sees a message twice.

*Counting is a correctness problem.* `INCR` counts events, not jobs. Replacing the counter with a set
made the sweep's progress a property of _which_ jobs finished rather than how many messages were
processed, and turned "count each job once" from a protocol requirement into something the data
structure enforces.

*Forking a multithreaded process is unsafe.* The first worker forked each job directly from a warmed-up
worker process. A warm-up step that wrote a Parquet file started pyarrow's thread pool, and a child
forked afterwards inherited the pool's locks but not its threads, so its first Parquet write hung
forever. Moving to a fork server, a separate single-threaded process that preloads modules and forks
children on request @pymultiprocessing, fixed the hang. Its first version still imported the worker's
modules in every child (about 0.4 s each), because preloading only `__main__` did not pull them in;
naming the modules explicitly brought child start-up down to about 15 ms.

*Per-job overhead decides the economics.* For the attitude workload used here, Basilisk's integration
takes about 0.13 s of the roughly 1 s a run costs the service; building the simulation and writing Parquet,
the preview and the plot take most of the rest (@tab-overhead). Output writing was also where the fork
server hurt most: before I preloaded pandas and warmed matplotlib's text-layout and math-text caches in the
fork server, a child spent about 0.9 s per run on outputs in a spot check, against 0.72 s now and 0.63 s
in a long-lived process. Even so, one worker is about 50 % slower than a plain loop over the same
scenarios, because each run also pays for a fresh process, uploads and a database commit. The service wins
through parallelism, and its overhead would matter much less for longer simulations.

*Long jobs need heartbeats and aligned timeouts.* A worker must keep servicing AMQP heartbeats while
its child runs, or the broker closes the connection and redelivers a job that is still running. The
broker's consumer timeout (2 h) must exceed the job's wall-clock limit (1 h) for the same reason.

*Version coupling hides in generated code.* Protobuf code generated by `protoc` refuses to load with a
runtime older than the generator, and the API and worker images resolve different protobuf versions
through their other dependencies. Shipping the compiled schema descriptor and building the message
classes at import time removed that coupling.

*Signed URLs are bound to a host.* The host is part of a presigned URL's signature, so inside Docker
Compose the API must sign with the address the browser uses (`localhost:9000`), not the internal
service name the workers upload to.

== Changes from the proposal

- Sweep completion counters became sets updated by a Lua script, after peer feedback (@sec-reliability).
- API keys, per-user quotas and rate limits were added, after peer feedback (@sec-quotas).
- A transactional outbox and a reconciler cover lost publishes, lost aggregations and lost Redis state.
- Every attempt is recorded, and `GET /sweeps/{id}/attempts` reports attempts, redeliveries and result
  rows, which the fault-injection experiment uses to check its invariants.
- Jobs run in child processes from a fork server, under a wall-clock timeout.
- Single runs are published at a higher priority than sweep runs.
- The service was deployed and measured with Docker Compose on one 4-vCPU virtual machine instead of
  Google Kubernetes Engine, so worker counts were set by hand rather than autoscaled, and the scaling runs
  went up to 8 workers.
- SeaweedFS replaced MinIO as the S3-compatible store, because no MinIO image could be pulled.
- A `diagnostic` template, a Python client, a CLI and an admin CLI were added.

== Capabilities and bottlenecks

On the 4-vCPU test machine the service completes about 3.6 attitude runs per second with four workers,
runs a 200-run Monte Carlo sweep in 55 s, and answers status polls in 4–5 ms (median) while it does so.
Sweeps are limited per user (runs per sweep, active jobs, submissions per minute), and every run is
limited in simulated duration, integration steps and wall-clock time.

The measured bottlenecks, in order of their effect:

+ *CPU cores for workers.* Throughput stops growing at one worker per core; eight workers on four cores
  were 7 % slower than four (@sec-scaling).
+ *Per-run overhead.* For a 0.7 s simulation the service adds about 0.35 s: a fresh process, writing outputs
  in it, upload and commit (@sec-overhead). Output writing is the largest single cost, larger than Basilisk.
+ *Sharing the host.* The API, databases and load generator took 10 % of the sweep's throughput when 50
  users were polling (@sec-api).
+ *Queue wait for large sweeps.* A sweep submitted at once waits for free workers: a median of 27 s with
  four workers for 200 runs. Single runs are published at a higher priority, so they are not stuck behind it.

Beyond the scale tested here, the next limits would be the single RabbitMQ, Redis and PostgreSQL
instances, which every job touches several times. At the measured rate of a few jobs per second they are
far from busy, but they were not stress-tested.

== Limitations and future work

All measurements in this report come from Docker Compose on one 4-vCPU host, where workers share cores,
memory bandwidth and disk with each other and with the API, databases, broker and object store, so the
results show scaling only up to four workers. The workload is also short;
longer simulations would shift the balance between Basilisk time and per-job overhead. Workers survive a
broker restart only because Docker restarts them, as @sec-faults describes; catching the exception in the
worker's main loop would avoid the restart and its warm-up.

Natural next steps are running the workers on a multi-node cluster that scales them with queue depth,
running them on preemptible VMs to measure how preemption affects completion time and cost, and
comparing a managed queue such as Cloud Pub/Sub with RabbitMQ.
On the service side, small runs could be batched into one message to amortize per-job overhead, and
progress could be pushed to the browser instead of polled. A reviewer asked what other simulations
the service could run. Because a template is just a Pydantic model and a run function, natural
additions are formation flying, ground-station access and attitude-filter studies, for which Basilisk
already has modules and example scenarios.

= Conclusion

BSK-Cloud turns Basilisk into a service that a student can use from a browser: a scenario or a
200-run Monte Carlo study is a form or a JSON document, and the results come back as interactive plots,
telemetry files and sweep statistics. Most of the work went into the distributed system around the
simulator. RabbitMQ decouples the API from the workers, and PostgreSQL, Redis and object storage each hold
the state they suit. Exactly-once results on top of at-least-once delivery come from an ordering rule,
conditional writes, set-based counting and a repair loop, and the fault-injection runs show them holding
under worker kills, broker restarts and Redis wipes. On one 4-core host the service scales almost linearly
up to the core count, but each 0.7 s simulation carries about 0.35 s of per-run overhead, which batching
short runs would reduce.

// ----------------------------------------------------------------------------- references
#bibliography("refs.bib", title: "References", style: "ieee")
