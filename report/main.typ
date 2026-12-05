// BSK-Cloud final report.
// Build:  make report    (or: python -c "import typst; typst.compile('report/main.typ', output='report/main.pdf')")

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

// Marks results that still need the Google Kubernetes Engine run.
#let pending(body) = block(width: 100%, inset: (left: 8pt, y: 5pt), stroke: (left: 1.5pt + luma(140)))[
  #text(size: 10pt)[_Pending (GKE run)._ #body]
]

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
  Cannon Whitney
  #v(0.1em)
  #text(size: 10pt)[Final Project Report #h(0.4em) · #h(0.4em) December 2026 #h(0.4em) · #h(0.4em)
    #link("https://github.com/Accommodus/BSK-Cloud")[github.com/Accommodus/BSK-Cloud]]
]
#v(0.8em)

#pad(x: 2.2em)[
  #set text(size: 10pt)
  #set par(spacing: 0.8em)
  *Abstract.* «ABSTRACT»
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
without losing or duplicating work. The proposal set four goals:

+ *Submit and view.* Submit a scenario from a template, view orbit, attitude-error and wheel-speed
  plots in the browser, and download telemetry and the Vizard file.
+ *Fan-out.* Split a sweep of up to several hundred runs into jobs, run them in parallel and
  summarize them when the last one finishes.
+ *Scale.* Throughput grows with the number of workers, and workers scale automatically with queue
  depth.
+ *Fault tolerance.* Killing workers mid-simulation never loses a job and never produces duplicate
  results.

«INTRO_OUTCOME»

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
    node(14.5, 5.55, 3.0, 1.5, "Object storage", sub: [GCS or S3 \ signed URLs])
    node(10.2, 0.55, 2.6, 0.9, "Reconciler", sub: "repair loop", dash: "dashed")
    node(14.5, 0.55, 3.0, 0.9, "KEDA", sub: "scales on queue depth", dash: "dashed")
    arrow((3.1, 2.5), (4.4, 2.5))
    arrow((7.4, 2.5), (8.7, 2.5))
    arrow((11.7, 2.5), (13.0, 2.5))
    arrow((5.9, 3.25), (5.9, 4.3))
    arrow((13.4, 3.25), (11.7, 4.6))
    arrow((14.5, 3.25), (14.5, 4.8))
    arrow((14.5, 6.3), (14.5, 7.5), (1.6, 7.5), (1.6, 3.25))
    arrow((14.5, 1.0), (14.5, 1.75), dash: "dashed")
    arrow((11.7, 1.95), (13.0, 0.75), dash: "dashed")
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
    write both state stores. Dashed: KEDA reads the queue depth and scales the workers; the
    reconciler republishes lost messages and repairs sweep state.],
) <fig-arch>

#figure(
  table(
    columns: (auto, auto, 1fr),
    align: (left, left, left),
    toprule,
    [Component], [Technology], [Role],
    midrule,
    [Simulation engine], [Basilisk 2.12 (`bsk`)], [Orbit and attitude dynamics, reaction wheels, flight-software modules, Vizard files],
    [REST API], [FastAPI, Pydantic], [Validation, sweep expansion, quotas, job creation, status, signed links, web UI],
    [Encoding], [Protobuf, JSON, Parquet], [Queue messages, public API, telemetry time series],
    [Message queue], [RabbitMQ 3.13], [Durable work queues, priorities, acknowledgements, dead-letter queues],
    [Workers], [Docker image with Basilisk], [Run one job at a time in a child process, upload outputs, commit results],
    [Database], [PostgreSQL 16], [Users, sweeps, jobs, results and every attempt],
    [Key-value store], [Redis 7], [Live status, sweep completion sets, attempt counters, rate limits],
    [Object storage], [GCS / S3 (SeaweedFS locally)], [Outputs, served by signed URLs],
    [Orchestration], [Docker Compose; GKE + KEDA], [Local stack; Kubernetes manifests with queue-driven autoscaling],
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
every job. On `SIGTERM` (scale-down, pod deletion) a worker stops consuming, finishes its current
job and exits; a second signal aborts the job and requeues it without charging an attempt.

== Front end, client and tools

The web UI is a single page of plain JavaScript with Plotly: a template-driven scenario builder,
sweep definition, live run and sweep pages, sweep statistics with histograms and parameter scatter
plots, and a system page showing queue depth and workers. The Python client wraps the API with
retries on `429` and `5xx` responses (honouring `Retry-After`), and the `bskcloud` CLI exposes it for
scripts. `bskcloud-admin` creates users and keys and inspects the dead-letter queue.

== Deployment

The whole stack (PostgreSQL, Redis, RabbitMQ, an S3-compatible store, API, workers, reconciler) runs
under Docker Compose, which was used for all development and every measurement in this report. For
Google Cloud, Kustomize manifests describe the API (with a horizontal pod autoscaler), workers,
reconciler, RabbitMQ and Redis; a KEDA `ScaledObject` scales workers from 0 to 16 replicas on queue
length @kedarabbit; and an overlay adds Cloud SQL through the Auth Proxy, GCS through Workload Identity
and Spot VMs for workers. Scripts create the infrastructure (Artifact Registry, GKE cluster, Cloud SQL,
bucket, service accounts, KEDA), build and deploy the images, and tear everything down.

= Exactly-once results on at-least-once delivery <sec-reliability>

RabbitMQ guarantees at-least-once delivery when consumers acknowledge after processing
@rabbitconfirms: a message whose consumer dies before acknowledging is redelivered. Workers die,
pods are evicted and acknowledgements get lost, so the same job can and does arrive more than once.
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
    [RabbitMQ restarts], [Queues and messages are durable; workers reconnect with backoff and unacknowledged messages return to the queue.],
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

«TESTING»

= Evaluation <sec-eval>

«EVALUATION»

= Discussion

== What I learned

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
is about 150 ms of a roughly 1 s run; writing plots and Parquet takes most of the rest. Preloading
pandas and warming matplotlib's text-layout and math-text caches in the fork server cut output time
per run from about 0.9 s to 0.6 s. Even so, a single worker is slower than running the same sweep in one process, because each
run also pays for queueing, a child process, uploads and a database commit (@sec-eval). The service
wins through parallelism, and its overhead would matter less for longer simulations.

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
- Locally, SeaweedFS replaced MinIO as the S3-compatible store, because no MinIO image could be pulled.
- A `diagnostic` template, a Python client, a CLI and an admin CLI were added.

== Limitations and future work

All measurements in this report come from Docker Compose on one 4-vCPU host, where workers share cores,
memory bandwidth and disk with each other and with the API, databases, broker and object store. The
GKE manifests and scripts are written, but the cluster experiments (8 and 16 workers on separate
nodes, autoscaling, and pod deletion on Kubernetes) have not been run yet. The workload is also short;
longer simulations would shift the balance between Basilisk time and per-job overhead.

The next steps are the GKE runs, then the proposal's stretch goals: running workers on Spot VMs and
measuring how preemption affects completion time and cost, and comparing Cloud Pub/Sub with RabbitMQ.
On the service side, small runs could be batched into one message to amortize per-job overhead, and
progress could be pushed to the browser instead of polled. A reviewer asked what other simulations
the service could run. Because a template is just a Pydantic model and a run function, natural
additions are formation flying, ground-station access and attitude-filter studies, for which Basilisk
already has modules and example scenarios.

= Conclusion

«CONCLUSION»

// ----------------------------------------------------------------------------- references
#bibliography("refs.bib", title: "References", style: "ieee")
