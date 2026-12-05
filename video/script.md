# Video script (~6:30)

Read the plain text. Lines in *[brackets]* are cues, not to be read. Times are cumulative targets.

---

### Slide 1: Title *[0:00]*

Hi, I'm Cannon Whitney, and this is my individual final project: BSK-Cloud, spacecraft simulation as a
service, built on the Basilisk astrodynamics framework.

### Slide 2: The idea *[0:15]*

Basilisk is an open-source spacecraft simulation framework from the AVS Lab at CU Boulder. It's fast and
accurate, but using it means installing it, writing a Python script for every scenario, and running
simulations one at a time on your own machine. That's a real bottleneck for design studies, which often
need hundreds of Monte Carlo runs.

BSK-Cloud turns Basilisk into a web service. You describe a scenario, like an orbit, a spacecraft with
reaction wheels and a pointing mode, through a web form, a REST API or a Python client. The service runs
it on a pool of containerized workers and gives you back interactive plots, telemetry files and a 3D
replay file. One request can also describe a whole parameter sweep or Monte Carlo study, which fans out
into hundreds of parallel jobs.

### Slide 3: Goals *[0:55]*

I had four goals, and I met all of them: submit a scenario and view the results; fan a sweep out into
parallel jobs and summarize it; get faster with more workers; and survive failures without losing or
duplicating any result. The physics comes from Basilisk, so most of my work went into the distributed
system around it.

### Slide 4: Components *[1:15]*

Here are the components. FastAPI with Pydantic is the REST API. Messages are encoded with protobuf on
the queue, JSON for the public API, and Parquet for telemetry. RabbitMQ is the message queue.
PostgreSQL is the database, Redis is the key-value store, and an S3-compatible object store holds the
output files. Everything runs in Docker containers under Docker Compose. For hardware, I used one
virtual machine with four virtual CPUs and fifteen gigabytes of memory, with each worker limited to one
CPU.

Each store holds a different kind of state. PostgreSQL holds what must never be lost: jobs, results and
every attempt. Redis holds what changes constantly, like status and progress, so polling never hits the
database. Object storage holds the big files, and RabbitMQ holds the work that hasn't been done yet.

### Slide 5: Architecture *[2:00]*

This is the architecture. Clients talk only to the API. The API records jobs in the state stores and
publishes them to RabbitMQ. Workers pull jobs from the queue, run Basilisk, upload outputs to object
storage, and record results. Clients download files straight from storage with signed URLs, so big
files never go through the API. The dashed box at the top is a reconciler, a small repair loop I'll
come back to.

### Slide 6: Interactions *[2:20]*

Following one job: the API validates the request, including every run of a sweep, and checks the user's
quotas. It writes the job rows to PostgreSQL in one transaction, sets the status in Redis, and publishes
one protobuf message per run. Each worker takes one message at a time, runs the simulation in a child
process with a timeout, uploads the outputs, commits the result, and only then acknowledges the
message. The last job of a sweep triggers a summary job that computes statistics over all the runs.

### Slide 7: Exactly-once *[2:50]*

The key design problem: RabbitMQ delivers at least once. If a worker dies before acknowledging, the job
is delivered again, so duplicates really happen. To still get exactly one result per job, the worker
uploads, then commits, then acknowledges. The commit is a conditional update, so only one attempt can
mark a job done. Attempts are counted before running, so a job that keeps crashing workers ends up in a
dead-letter queue after three tries. A peer asked how retries would affect the Redis completion counters,
so I replaced the counter with a Redis set updated by a Lua script: adding the same job twice changes
nothing. The reconciler covers the remaining gaps, like a publish that never happened or Redis losing its
data. Another peer pointed out the risk of unbounded sweeps, so the API also has keys, quotas and rate
limits.

### Slide 8: Testing *[3:35]*

For testing, there are 128 automated tests, all passing. 110 unit tests run against in-memory fakes and
cover the tricky delivery cases: lost acknowledgements, duplicate deliveries, poison jobs, timeouts and
the reconciler's repairs. Ten physics tests check the simulations against independent references: an
orbit matches Kepler's equation to under a meter, drag and J2 rates match theory, and the attitude
template reproduces Basilisk's own example exactly. Eight integration tests run against the live stack.

### Slide 9: Debugging *[4:00]*

For debugging, every log line is JSON tagged with the job, sweep and worker IDs, so I can follow one job
end to end. I used the RabbitMQ console to watch queues, and an attempts endpoint shows every attempt of
a sweep. My fault-injection and timing scripts found real bugs: a forked child that deadlocked on its
first Parquet write, which led to a fork-server design; attempts of killed workers that stayed "running";
and output writing, not Basilisk, dominating the time of each run.

### Slide 10: Demo *[4:25]*

Now the demo.

*[Switch to the terminal.]* Here's the stack running under Docker Compose with four workers.
*[`docker compose ps`]*

*[Web UI.]* I'll pick the attitude template, choose nadir pointing and submit. It goes from queued to
running to done within a few seconds. Here are the pointing error and the reaction-wheel speeds, and
the links to download the telemetry and the Vizard file.

*[Terminal: `bskcloud sweep examples/sweep_mc_attitude.json --runs 200`]* Now a 200-run Monte Carlo
sweep with randomized inertia, initial rates and wheel speeds. *[RabbitMQ tab]* The queue jumps to 200
and the four workers drain it. *[Sweep page]* Progress updates live. *[When done]* And here are the
sweep statistics across all 200 runs.

*[Terminal: `make faults`]* Finally, fault tolerance. This submits 60 jobs and kills a busy worker five
times while they run. *[Cut to the end.]* Every job finished, the result count equals the job count, the
Redis counters match the database, and the sweep was summarized: all four checks pass.

### Slide 11: Scaling *[6:00]*

*[Back to slides.]* What workload can it handle? On this four-core machine, a 200-run sweep takes 208
seconds with one worker and 55 with four, almost linear. Eight workers on four cores doesn't help.

### Slide 12: Fault tolerance *[6:10]*

In a harder fault run, I also restarted RabbitMQ and wiped Redis twice. All 80 jobs still produced
exactly one result each.

### Slide 13: Bottlenecks *[6:15]*

The bottlenecks: CPU cores for the workers, and per-run overhead. Each simulation takes about 0.7
seconds and the service adds about 0.35, mostly writing output files. Sharing one machine also cost about
ten percent when fifty users were polling.

### Slide 14: Takeaways *[6:25]*

The main lesson: with at-least-once delivery, exactly-once results are the application's job. The code
and report are on GitHub. Thanks for watching.

*[End ~6:35.]*
