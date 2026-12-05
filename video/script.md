# Video script (~6:15)

Read the plain text. Lines in *[brackets]* are cues, not to be read. Times are cumulative targets.

---

### Slide 1: Title 

Hi, I'm Cannon Whitney, and this is BSK-Cloud—spacecraft simulation as a service, built on the Basilisk astrodynamics framework.

### Slide 2: The idea 

Basilisk, from CU Boulder's AVS Lab, is fast and accurate, but using it locally means writing a Python script per scenario and running simulations one at a time—a real bottleneck for Monte Carlo design studies.

BSK-Cloud turns Basilisk into a web service. You describe a scenario via a web form, REST API, or Python client, run it across containerized workers—even as a 200-run sweep—and get back interactive plots, Parquet telemetry, and a 3D Vizard replay.

### Slide 3: Goals 

I met all four goals: end-to-end simulation and visualization, parallel sweep fan-out, horizontal scaling, and fault tolerance without lost or duplicate results. Basilisk handles the physics; my focus is the distributed system around it.

### Slide 4: Components 

Everything runs under Docker Compose on one four-vCPU, 15-gigabyte VM, with each worker capped at one CPU. FastAPI serves the API, using JSON externally, protobuf on RabbitMQ, and Parquet for telemetry.

Each store fits its workload: PostgreSQL holds durable records—jobs, results, and attempts; Redis holds fast-changing status so polling skips the database; S3-compatible storage holds output files; and RabbitMQ queues pending work.

### Slide 5: Architecture 

Here's how the pieces connect. Clients talk only to the API, never to the queue or database, and download large files straight from object storage with signed URLs. At the top is a reconciler—a background repair loop I'll come back to.

### Slide 6: Interactions 

Tracing one job: the API validates every run, checks quotas, writes the sweep and jobs to PostgreSQL in one transaction, seeds Redis, and publishes one protobuf message per run. Workers pull one message at a time, run Basilisk in a child process with a timeout, upload outputs, commit the result, and only then acknowledge. The final job in a sweep triggers the summary statistics.

### Slide 7: Exactly-once 

Because RabbitMQ delivers at least once, a killed worker causes duplicate deliveries. To guarantee exactly one result, workers upload, commit, then acknowledge. The commit is a conditional update, so only one attempt can mark a job done, and attempts are counted up front—dead-lettering crash loops after three tries.

From peer feedback, I replaced Redis completion counters with an idempotent set updated via Lua, and added API keys, quotas, and rate limits against unbounded sweeps. The reconciler repairs any remaining gaps—unpublished jobs, missed summaries, or wiped Redis state.

### Slide 8: Testing 

All 128 automated tests pass. 110 unit tests use in-memory fakes to verify duplicate deliveries, lost acks, poison jobs, timeouts, and reconciler repairs. Ten physics tests check independent references—Kepler error under a meter, drag and J2 matching theory, and an exact match to Basilisk's attitude example. Eight integration tests run against the live stack.

### Slide 9: Debugging 

Every log line is structured JSON tagged with job, sweep, and worker IDs, paired with the RabbitMQ console and a per-sweep attempts endpoint. Fault-injection and timing scripts caught real bugs: a forked child deadlocking on Parquet writes—fixed with a fork server—killed attempts stuck as running, and output writing taking longer than Basilisk itself.

### Slide 10: Demo 

Now the demo.

*[Switch to terminal: `docker compose ps`]* Here's the stack running with four workers.

*[Web UI]* I'll submit the default inertial-pointing reaction-wheel attitude run. Within seconds it moves from queued to done, giving us pointing error, wheel speeds, and download links for telemetry and Vizard.

*[Terminal: `bskcloud sweep examples/sweep_mc_attitude.json --runs 200`]* Next, a 200-run Monte Carlo sweep randomizing inertia, initial rates, and wheel speeds. *[RabbitMQ tab]* The queue spikes to 200 and four workers drain it. *[Sweep page]* Progress updates live until the summary statistics appear.

*[Terminal: `make faults`]* Finally, fault tolerance: 60 jobs while killing a busy worker five times. *[Cut to the end]* Every job completes once, Redis matches Postgres, and the summary runs—all four checks pass.

### Slide 11: Scaling 

*[Back to slides.]* On this four-core VM, a 200-run sweep drops from 208 seconds on one worker to 55 on four—nearly linear. Eight workers on four cores adds no gain.

### Slide 12: Fault tolerance 

In a harder run, I also restarted RabbitMQ and wiped Redis twice across 80 jobs. All 80 still produced exactly one result.

### Slide 13: Bottlenecks 

The main bottlenecks are worker CPU cores and per-run overhead—about 0.35 seconds of output writing on top of a 0.7-second simulation. Sharing one host also cost about 10 percent throughput under 50 polling users.

### Slide 14: Takeaways 

The main takeaway: with at-least-once delivery, exactly-once results are the application's job. Code and report are on GitHub. Thanks for watching.

*[End ~6:15.]*
