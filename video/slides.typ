// BSK-Cloud presentation slides (16:9).
// Build:  make slides   (or, in video/: python -c "import typst; typst.compile('slides.typ', output='slides.pdf')")

#set document(title: "BSK-Cloud: Spacecraft Simulation as a Service", author: "Cannon Whitney")
#set page(width: 33.867cm, height: 19.05cm, margin: (x: 1.8cm, top: 1.5cm, bottom: 1.2cm),
  footer: context [
    #set text(size: 11pt, fill: luma(130))
    BSK-Cloud · Cannon Whitney #h(1fr) #counter(page).display()
  ])
#set text(font: "Inter", size: 22pt, fill: rgb("#191919"))
#set par(leading: 0.6em)
#set list(spacing: 0.75em, indent: 0.4em)
#set enum(spacing: 0.7em, indent: 0.4em)
#show raw: set text(font: "DejaVu Sans Mono", size: 0.85em)
#show strong: set text(fill: rgb("#1a4f9c"))
#set table(stroke: none, inset: (x: 8pt, y: 5pt))
#show table.cell.where(y: 0): set text(weight: "bold")

#let accent = rgb("#1a4f9c")
#let slide(title, body) = {
  pagebreak(weak: true)
  text(size: 30pt, weight: "bold")[#title]
  v(-0.3em)
  line(length: 100%, stroke: 1pt + accent)
  v(0.4em)
  body
}
#let note(body) = text(size: 15pt, fill: luma(110), body)

// diagram helpers (same as the report)
#let u = 1cm
#let node(x, y, w, h, name, sub: none, dash: none) = place(top + left, dx: (x - w / 2) * u, dy: (y - h / 2) * u,
  rect(width: w * u, height: h * u, radius: 3pt, stroke: (thickness: 1pt, dash: dash), inset: 3pt,
    align(center + horizon)[#text(size: 14pt, weight: "bold", name)#if sub != none [ \ #text(size: 11pt, sub)]]))
#let arrowhead(x1, y1, x2, y2, size: 0.3) = {
  let a = calc.atan2(x2 - x1, y2 - y1)
  let corner(t) = ((x2 - size * calc.cos(a + t)) * u, (y2 - size * calc.sin(a + t)) * u)
  place(top + left, polygon(fill: black, stroke: none, (x2 * u, y2 * u), corner(26deg), corner(-26deg)))
}
#let arrow(..pts, dash: none) = {
  let p = pts.pos()
  for i in range(p.len() - 1) {
    place(top + left, line(start: (p.at(i).at(0) * u, p.at(i).at(1) * u),
      end: (p.at(i + 1).at(0) * u, p.at(i + 1).at(1) * u), stroke: (thickness: 1pt, dash: dash)))
  }
  arrowhead(p.at(-2).at(0), p.at(-2).at(1), p.at(-1).at(0), p.at(-1).at(1))
}
#let step(x, y, label) = context {
  let b = box(fill: white, stroke: 0.9pt, radius: 7pt, inset: (x: 4pt, y: 3pt), text(size: 11pt, weight: "bold", label))
  let s = measure(b)
  place(top + left, dx: x * u - s.width / 2, dy: y * u - s.height / 2, b)
}

// ----------------------------------------------------------------------------- 1 title
#page(footer: none)[
  #v(3.2cm)
  #text(size: 48pt, weight: "bold")[BSK-Cloud]
  #v(0.2em)
  #text(size: 26pt)[Spacecraft simulation as a service, built on Basilisk]
  #v(1.2em)
  #line(length: 40%, stroke: 1.5pt + accent)
  #v(0.6em)
  #text(size: 22pt)[*Cannon Whitney* (individual project)]
  #v(0.2em)
  #text(size: 18pt, fill: luma(90))[Final project · December 2026 · github.com/Accommodus/BSK-Cloud]
]

// ----------------------------------------------------------------------------- 2 idea
#slide[The idea][
  - *Basilisk*: open-source astrodynamics framework from CU Boulder's AVS Lab
  - Today: install it, write a Python script per scenario, run simulations one at a time
  - Design studies need *hundreds of Monte Carlo runs*
  #v(0.6em)
  *BSK-Cloud* turns Basilisk into a web service:
  - Describe a scenario (orbit, spacecraft, reaction wheels, pointing mode) in a web form, REST API or Python client
  - The service runs it on a pool of containerized workers
  - Get back interactive plots, Parquet telemetry, a Vizard 3D replay file
  - One request can fan out into a whole parameter sweep or Monte Carlo study
]

// ----------------------------------------------------------------------------- 3 goals
#slide[Goals and what I accomplished][
  #table(columns: (auto, 1fr), align: (left, left),
    [Goal], [Result],
    table.hline(stroke: 0.6pt),
    [Submit and view], [Web UI and API run scenarios end to end: plots, telemetry, Vizard file],
    [Fan-out], [200-run Monte Carlo sweeps split into jobs, run in parallel, summarized],
    [Scale], [3.77× faster with 4 workers than 1, on a 4-core machine],
    [Fault tolerance], [Worker kills, broker restarts, Redis wipes: every job exactly one result],
  )
  #v(0.6em)
  The focus is the *distributed system* around the simulator: a queue between API and compute, the right
  store for each kind of state, and surviving failures without losing or duplicating work.
]

// ----------------------------------------------------------------------------- 4 components
#slide[Software and hardware components][
  #set text(size: 18pt)
  #table(columns: (auto, auto, 1fr), align: (left, left, left),
    [Building block], [Technology], [Role],
    table.hline(stroke: 0.6pt),
    [Simulation], [Basilisk 2.12], [Orbit and attitude dynamics, wheels, flight software],
    [API], [FastAPI + Pydantic], [Validation, sweep expansion, quotas, status, signed links, web UI],
    [Encoding], [Protobuf, JSON, Parquet], [Queue messages, public API, telemetry files],
    [Message queue], [RabbitMQ 3.13], [Durable work queues, acks, priorities, dead-letter queues],
    [Database], [PostgreSQL 16], [Users, sweeps, jobs, results, every attempt],
    [Key-value store], [Redis 7], [Live status, sweep completion sets, counters, rate limits],
    [Storage service], [S3 API (SeaweedFS)], [Output files, downloaded with signed URLs],
    [Containers], [Docker + Compose], [API, workers, reconciler and all stores],
    [Hardware], [1 VM: 4 vCPU, 15 GB], [Each worker container limited to 1 CPU, 1.5 GB],
  )
]

// ----------------------------------------------------------------------------- 5 architecture
#slide[Architecture][
  #align(center, box(width: 26cm, height: 12.4cm, {
    place(top + left, dx: 7.0 * u, dy: 7.0 * u,
      rect(width: 12 * u, height: 4.0 * u, radius: 4pt, stroke: (thickness: 0.9pt, dash: "dashed")))
    place(top + left, dx: 7.2 * u, dy: 7.1 * u, text(size: 12pt, style: "italic")[state])
    node(9.9, 9.2, 5.0, 2.0, "PostgreSQL", sub: "jobs · results · attempts")
    node(16.1, 9.2, 5.0, 2.0, "Redis", sub: "status · completion sets")
    node(2.6, 4.0, 4.6, 2.3, "Clients", sub: [web UI · CLI \ Python client])
    node(9.5, 4.0, 4.6, 2.3, "API", sub: [FastAPI · Pydantic \ quotas · sweeps])
    node(16.4, 4.0, 4.6, 2.3, "RabbitMQ", sub: [work queues \ dead-letter queues])
    node(23.3, 4.0, 4.6, 2.3, [Workers × _N_], sub: [Basilisk image \ 1 vCPU each])
    node(23.3, 9.0, 4.6, 2.3, "Object storage", sub: [S3 API \ signed URLs])
    node(16.4, 0.9, 4.0, 1.5, "Reconciler", sub: "repair loop", dash: "dashed")
    arrow((4.9, 4.0), (7.2, 4.0))
    arrow((11.8, 4.0), (14.1, 4.0))
    arrow((18.7, 4.0), (21.0, 4.0))
    arrow((9.5, 5.15), (9.5, 7.0))
    arrow((21.6, 5.15), (19.0, 7.5))
    arrow((23.3, 5.15), (23.3, 7.85))
    arrow((23.3, 10.15), (23.3, 12.0), (2.6, 12.0), (2.6, 5.15))
    arrow((16.4, 1.65), (16.4, 2.85), dash: "dashed")
    step(6.05, 4.0, "1")
    step(9.5, 6.1, "2")
    step(12.95, 4.0, "3")
    step(19.85, 4.0, "4")
    step(20.3, 6.3, "5, 7")
    step(23.3, 6.5, "6")
    step(12.9, 12.0, "8")
  }))
]

// ----------------------------------------------------------------------------- 6 data path
#slide[How the components interact][
  #set text(size: 19.5pt)
  + *Submit:* client sends a scenario or sweep as JSON with an API key; Pydantic validates every run, quotas checked
  + *Record:* API inserts sweep + job rows in PostgreSQL (one transaction), seeds `QUEUED` in Redis
  + *Publish:* one protobuf `SimJob` per run to RabbitMQ, persistent, publisher confirms; single runs get higher priority
  + *Consume:* each worker holds at most one message (prefetch 1)
  + *Run:* Basilisk runs in a child process from a warm fork server, with a timeout; progress to Redis
  + *Upload:* telemetry, preview, plot, Vizard file to object storage
  + *Commit, then acknowledge:* result to PostgreSQL, job added to the sweep's Redis set, then ack; the last job triggers the sweep summary
  + *Download:* browser gets metrics + signed URLs, fetches files straight from storage
]

// ----------------------------------------------------------------------------- 7 exactly once
#slide[Exactly-once results on at-least-once delivery][
  #set text(size: 19.5pt)
  RabbitMQ redelivers a job if its worker dies before acknowledging, so *duplicates happen*.
  #v(0.3em)
  - *Order:* upload → commit → acknowledge; outputs at keys derived from the job ID
  - *Conditional commit:* `UPDATE jobs SET status='DONE' WHERE ... NOT terminal`; result keyed by job ID
  - *Attempt counter* charged before running: a job that crashes workers is dead-lettered after 3 tries
  - *Idempotent fan-in:* sweep progress is a Redis *set* updated by a Lua script, not `INCR` (peer feedback)
  - *Reconciler:* republishes unpublished jobs (outbox), recovers lost aggregations, rebuilds Redis
  - *Quotas* (peer feedback): API keys, runs per sweep, active jobs, rate limits
]

// ----------------------------------------------------------------------------- 8 testing
#slide[Testing][
  #grid(columns: (1fr, 1fr), column-gutter: 1.2cm,
    [
      *128 automated tests, all passing*
      - *110 unit tests* against SQLite, fakeredis, an in-memory queue: duplicate deliveries, lost acks, poison jobs, timeouts, reconciler repairs
      - *10 physics tests* against independent references
      - *8 integration tests* against the running stack
      - Scripted browser walk-through of the UI (Playwright)
    ],
    [
      #set text(size: 16pt)
      #table(columns: (auto, auto), align: (left, right),
        [Physics check], [Measured],
        table.hline(stroke: 0.6pt),
        [Kepler orbit, 2 periods], [0.76 m error],
        [Energy drift], [$2.6 times 10^(-11)$],
        [$J_2$ nodal regression], [0.4 % off theory],
        [Drag decay at 400 km], [0.08 % off theory],
        [Attitude vs Basilisk example], [identical],
      )
    ],
  )
]

// ----------------------------------------------------------------------------- 9 debugging
#slide[Debugging][
  - *Structured JSON logs* tagged with job, sweep and worker IDs: follow one job end to end
  - *RabbitMQ management UI*: queue depth, unacked and dead-lettered messages
  - `redis-cli`, `psql`, `bskcloud-admin dlq`, and an *attempts endpoint* per sweep
  - *Fault-injection* and *timing* scripts as debugging tools
  #v(0.4em)
  Bugs they found:
  - Fork after threads: a child hung on its first Parquet write → *fork server*
  - Output writing, not Basilisk, dominated each run → preload and warm caches
  - Killed workers' attempts stayed "running" → closed as *lost* on redelivery
  - Workers crash (then restart) when the broker restarts → found by fault injection
]

// ----------------------------------------------------------------------------- 10 demo
#slide[Demo][
  #v(1.5cm)
  #align(center)[
    #text(size: 34pt, weight: "bold")[Live demo]
    #v(0.6em)
    #text(size: 22pt)[Stack on Docker Compose · 4 workers]
    #v(0.6em)
    #set text(size: 20pt)
    1 · submit a single run in the web UI #h(1.2em) 2 · launch a 200-run Monte Carlo sweep \
    3 · watch the queue drain #h(1.2em) 4 · kill workers mid-sweep and check the results
  ]
]

// ----------------------------------------------------------------------------- 11 scaling
#slide[Workload: scaling a 200-run sweep][
  #grid(columns: (1.35fr, 1fr), column-gutter: 0.8cm,
    image("figures/scaling.svg", width: 100%),
    [
      #set text(size: 17pt)
      #table(columns: (auto, auto, auto), align: (right, right, right),
        [Workers], [Time], [Runs/s],
        table.hline(stroke: 0.6pt),
        [1], [208 s], [0.96],
        [2], [103 s], [1.94],
        [4], [55 s], [3.62],
        [8], [59 s], [3.38],
      )
      #v(0.3em)
      - Near-linear up to the *4 cores*
      - 8 workers on 4 cores: no gain
      - One plain Python loop: 137 s
    ],
  )
]

// ----------------------------------------------------------------------------- 12 faults
#slide[Fault tolerance][
  #grid(columns: (1.4fr, 1fr), column-gutter: 0.8cm,
    image("figures/fault_injection_mixed.svg", width: 100%),
    [
      #set text(size: 17pt)
      80 runs, 4 workers, 6 faults:
      - 2 worker kills (`SIGKILL`)
      - 2 RabbitMQ restarts
      - 2 Redis `FLUSHALL`
      #v(0.3em)
      *Result:* 80 runs, 80 result rows, 8 redeliveries handled, counters match the database
      #v(0.3em)
      Also 60 runs with 5 worker kills: all checks pass
    ],
  )
]

// ----------------------------------------------------------------------------- 13 bottlenecks
#slide[What it handles, and the bottlenecks][
  On one 4-vCPU VM: *3.6 runs/s*, a 200-run sweep in *55 s*, status polls in *4–5 ms* during a sweep
  (50 users, \~40 requests/s, no failures)
  #v(0.4em)
  + *CPU cores for workers:* throughput stops at one worker per core
  + *Per-run overhead:* \~0.35 s on a 0.7 s simulation; writing outputs costs more than Basilisk
  + *Shared host:* API and stores took 10 % of sweep throughput under polling load
  + *Queue wait:* a 200-run sweep waits \~27 s median for a worker; single runs jump ahead by priority
  #v(0.3em)
  #note[Next limits at larger scale (not stress-tested): single RabbitMQ, Redis and PostgreSQL instances.]
]

// ----------------------------------------------------------------------------- 14 conclusion
#slide[Takeaways][
  - At-least-once delivery means exactly-once *results* are the application's job: ordering, conditional writes, sets instead of counters, a repair loop
  - Each store holds the state it suits: PostgreSQL durable, Redis fast and rebuildable, S3 for big files, RabbitMQ for pending work
  - Per-job overhead decides the economics of short jobs
  - Fault injection finds bugs that unit tests don't
  #v(1em)
  #align(center, text(size: 22pt)[*github.com/Accommodus/BSK-Cloud* · Thank you!])
]
