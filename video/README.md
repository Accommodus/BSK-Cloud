# Video presentation kit

Everything for the 4–7 minute project video (presentation + required live demo).

| File | What it is |
|---|---|
| `BSK-Cloud.pptx` | **The deck to present**: 14 slides (16:9), opens in PowerPoint, Keynote or Google Slides. The script is in each slide's speaker notes. |
| `build_deck.js` | Generator for the pptx (pptxgenjs). Not needed unless you want to change it. |
| `slides.pdf` | The older, plainer Typst version of the same slides (same text). |
| `slides.typ` | Source of `slides.pdf`. Rebuild with `make slides`. |
| `script.md` | Word-for-word script with slide cues and timings (~6:30 total). |
| this file | Recording plan, environment setup and demo commands. |

The slides cover every item the assignment asks for: title and participant (1), goals and what was
accomplished (3), software and hardware components (4), architecture diagram (5), component
interactions (6–7), testing and debugging (8–9), the working system, its workload and bottlenecks
(10–13).

## Rubric map

| Rubric item | Points | Where |
|---|---:|---|
| Introduces the team members | 5 | slide 1: say your name and that it is an individual project |
| Overview of the project | 15 | slides 2–3 |
| Components and their interactions | 25 | slides 4–7 (spend the most time here) |
| Testing and debugging | 15 | slides 8–9 |
| Shows off the working system | 15 | demo + slides 11–13 |

## 1. Set up the environment (do this before recording)

You need Docker (with Compose v2), `make`, `git` and Python 3.10 or newer. On Windows, use WSL2.
The first image build installs Basilisk and can take a while, so start it early.

```bash
git clone https://github.com/Accommodus/BSK-Cloud.git
cd BSK-Cloud
```

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

```bash
make build
```

```bash
make up WORKERS=4
```

Check that everything is up (7 services; `worker` listed 4 times):

```bash
docker compose ps
```

```bash
export BSK_API_URL=http://localhost:8000 BSK_API_KEY=demo-key
```

Open these browser tabs:

- Web UI: http://localhost:8000 (API key `demo-key`)
- RabbitMQ console: http://localhost:15672 (user `bsk`, password `bsk`), **Queues** tab

Do one warm-up run so nothing is slow on camera:

```bash
bskcloud submit examples/attitude_nadir.json --wait
```

## 2. Demo commands (in recording order)

Keep one terminal (with the venv active and the two variables exported) and the browser side by side.

**a. Show the running system** (~10 s)

```bash
docker compose ps
```

**b. Single run from the web UI** (~40 s): pick the `attitude_rw` template, set the pointing mode to
`nadir`, submit. Watch the status go QUEUED → RUNNING → DONE, then show the pointing-error and
wheel-speed plots and the download links (telemetry, Vizard file).

**c. Launch a 200-run Monte Carlo sweep** (~10 s)

```bash
bskcloud sweep examples/sweep_mc_attitude.json --runs 200
```

**d. Watch it run** (~40 s): in the RabbitMQ tab, the `sim.jobs` queue fills to ~200 and drains;
in the web UI open the sweep page (progress bar, done count) and the system page (queue depth,
4 live workers). When it finishes (about a minute), show the sweep statistics (histograms, scatter
plots) and the `summary.json` / `results.csv` links.

**e. Fault tolerance** (~40 s on camera; the run takes ~80 s, so cut or speed up the middle)

```bash
make faults
```

It submits 60 jobs, `SIGKILL`s a busy worker five times, waits for the sweep to finish and prints
four checks. End on the four `PASS` lines and the attempt counts (`lost` attempts were redelivered;
60 jobs, 60 results).

Optional extras if you have time: `docker compose logs worker --tail 20` to show the structured JSON
logs, and http://localhost:8000/docs for the interactive API.

## 3. Recording tips

- Record the slides and the demo as one screen recording (OBS, Zoom "record to computer", QuickTime,
  or the Windows Game Bar), or record them separately and join them.
- Target 6–6½ minutes; the hard limits are 4 and 7. Read at a steady pace: the script is about 6 minutes of speech, and the demo waits add more. If a practice run goes over 7 minutes, shorten the slide 6 and slide 7 narration or speed up the waits in the demo.
- Upload to YouTube as **Unlisted** (or Public), open the link in a private window or ask a friend to
  confirm it plays, then paste the link and the repo link as comments on the submission.

## 4. If something goes wrong

- `make up` fails on ports 5432/6379/5672/8000/9000: another service is using them; stop it or
  run `make down` first.
- Status stays QUEUED: `docker compose logs worker --tail 50`; workers print "simulation runtime
  ready" when they can take jobs.
- `bskcloud: command not found`: activate the venv (`source .venv/bin/activate`).
- Start over with an empty system: `docker compose down -v`, then `make up WORKERS=4`.
