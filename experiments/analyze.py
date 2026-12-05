"""Turn experiment results into figures and a summary table.

Reads ``experiments/results/*-latest.json`` (and Locust CSVs when present) and
writes figures to ``experiments/results/plots/`` (PNG and SVG, sized for a
6.5 in wide page) plus ``experiments/results/summary.md``.

    python experiments/analyze.py [--host-cpus 4]

``--host-cpus`` marks the core count of a single-host (Compose) run on the
scaling plots, where more workers than cores can no longer speed things up.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from common import RESULTS  # noqa: E402

PLOTS = RESULTS / "plots"

# Reference palette (light mode): categorical slots in fixed order, chart chrome and inks.
SERIES = ["#257de0", "#f47230"]  # blue, orange (orange < 3:1 on white -> always direct-labelled)
INK, INK_2, GRID, AXIS, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica"],
    "font.size": 8.5,
    "axes.edgecolor": AXIS,
    "axes.labelcolor": INK_2,
    "axes.titlecolor": INK,
    "axes.titlesize": 9.5,
    "axes.titleweight": "bold",
    "axes.titlelocation": "left",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "axes.axisbelow": True,
    "grid.color": GRID,
    "grid.linewidth": 0.7,
    "xtick.color": INK_2,
    "ytick.color": INK_2,
    "lines.linewidth": 2.0,
    "lines.markersize": 6,
    "figure.facecolor": SURFACE,
    "axes.facecolor": SURFACE,
    "savefig.dpi": 220,
    "savefig.bbox": "tight",
    "svg.fonttype": "path",
})


def latest(name: str) -> dict | None:
    p = RESULTS / f"{name}-latest.json"
    return json.loads(p.read_text()) if p.exists() else None


def label_end(ax, x, y, text, color=INK_2, dx=6, dy=0, ha="left") -> None:
    ax.annotate(text, (x, y), xytext=(dx, dy), textcoords="offset points", color=color, fontsize=8, va="center",
                ha=ha)


def save(fig, name: str) -> Path:
    PLOTS.mkdir(parents=True, exist_ok=True)
    path = PLOTS / f"{name}.png"
    fig.savefig(path)
    fig.savefig(PLOTS / f"{name}.svg")
    plt.close(fig)
    print(f"wrote {path} (+ .svg)", file=sys.stderr)
    return path


def workers_axis(ax, n: list[int], host_cpus: int | None, label_cores: bool = False) -> None:
    ax.set_xscale("log", base=2)
    ax.set_xticks(n, [str(x) for x in n])
    ax.minorticks_off()
    ax.set_xlabel("workers")
    if host_cpus and min(n) < host_cpus < max(n) * 1.01:
        ax.axvline(host_cpus, color=AXIS, linewidth=1, linestyle=":")
        if label_cores:
            ax.annotate(f"{host_cpus} host cores", (host_cpus, 1), xycoords=("data", "axes fraction"),
                        xytext=(3, -2), textcoords="offset points", fontsize=7.5, color=INK_2, va="top")


# --------------------------------------------------------------------------- scaling


def plot_scaling(d: dict, lines: list[str], host_cpus: int | None) -> None:
    s = d["summary"]
    n = [r["workers"] for r in s]
    by_n: dict[int, list[dict]] = {}
    for r in d["runs"]:
        by_n.setdefault(r["workers"], []).append(r)
    mk = [r["makespan_s"] for r in s]
    lo = [m - min(x["makespan_s"] for x in by_n[k]) for m, k in zip(mk, n)]
    hi = [max(x["makespan_s"] for x in by_n[k]) - m for m, k in zip(mk, n)]

    fig, axes = plt.subplots(2, 2, figsize=(7.0, 4.9), gridspec_kw={"hspace": 0.62, "wspace": 0.3})
    a1, a2, a3, a4 = axes.flat
    a1.errorbar(n, mk, yerr=[lo, hi], color=SERIES[0], marker="o", capsize=3, elinewidth=1)
    a1.set(title="Makespan", ylabel="seconds", ylim=(0, max(mk) * 1.12))
    a2.plot(n, n, color=AXIS, linestyle="--", linewidth=1.1)
    label_end(a2, n[-1], n[-1], "ideal", dx=-6, ha="right", dy=4)
    a2.plot(n, [r["speedup"] for r in s], color=SERIES[0], marker="o")
    label_end(a2, n[-1], s[-1]["speedup"], f"{s[-1]['speedup']:.1f}×", color=INK, dx=-8, dy=-8, ha="right")
    a2.set(title="Speedup vs serial", ylabel="×")
    a3.plot(n, [r["efficiency"] for r in s], color=SERIES[0], marker="o")
    a3.set(title="Parallel efficiency", ylabel="speedup / workers", ylim=(0, 1.05))
    p50 = [statistics.fmean(x["p50_queue_wait_s"] for x in by_n[k]) for k in n]
    p95 = [statistics.fmean(x["p95_queue_wait_s"] for x in by_n[k]) for k in n]
    a4.plot(n, p95, color=SERIES[1], marker="o", label="p95")
    a4.plot(n, p50, color=SERIES[0], marker="o", label="median")
    label_end(a4, n[-1], p95[-1], "p95", color=INK, dx=-6, dy=7, ha="right")
    label_end(a4, n[-1], p50[-1], "median", color=INK, dx=-6, dy=-7, ha="right")
    a4.legend(frameon=False, fontsize=7.5, loc="upper right")
    a4.set(title="Queue wait per run", ylabel="seconds", ylim=(0, max(p95) * 1.15))
    for i, ax in enumerate(axes.flat):
        workers_axis(ax, n, host_cpus, label_cores=(i == 0))
    save(fig, "scaling")
    runs = d["runs"][0]["runs"]
    lines += ["## Scaling", "", f"{runs} runs of {Path(d['sweep_file']).stem} on {d['backend']}; "
              f"reference: {d['reference']} = {d['reference_s']:.1f} s", "",
              "| workers | makespan (s) | min–max (s) | runs/s | speedup | efficiency | queue wait p50 (s) |",
              "|---:|---:|---:|---:|---:|---:|---:|"]
    for r, k, q in zip(s, n, p50):
        ms = [x["makespan_s"] for x in by_n[k]]
        lines.append(f"| {k} | {r['makespan_s']:.1f} | {min(ms):.1f}–{max(ms):.1f} | {r['throughput_runs_per_s']:.2f} | "
                     f"{r['speedup']:.2f} | {r['efficiency']:.2f} | {q:.1f} |")
    lines.append("")


# --------------------------------------------------------------------------- latency


def plot_latency(d: dict, lines: list[str]) -> None:
    st = d["stats"]
    p50 = lambda k: (st.get(k) or {}).get("p50") or 0.0  # noqa: E731
    parts = [
        ("Basilisk integration", p50("sim_time_s")),
        ("build + outputs", max(0.0, p50("run_time_s") - p50("sim_time_s"))),
        ("upload", p50("upload_time_s")),
        ("commit + status", p50("commit_s")),
    ]
    fig, ax = plt.subplots(figsize=(6.5, 1.9))
    y = list(range(len(parts)))[::-1]
    ax.barh(y, [v for _, v in parts], color=SERIES[0], height=0.55)
    ax.set_yticks(y, [k for k, _ in parts])
    for yi, (_, v) in zip(y, parts):
        label_end(ax, v, yi, f"{v * 1000:.0f} ms", color=INK, dx=4)
    n = (st.get("run_time_s") or {}).get("n")
    ax.set(title=f"Per-run service time (median of {n} runs)", xlabel="seconds")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, max(v for _, v in parts) * 1.2 or 1)
    save(fig, "latency_breakdown")
    lines += ["## Latency breakdown", "", f"Sweep {d.get('sweep_id')}", "",
              "| component | n | mean (s) | p50 (s) | p95 (s) | p99 (s) |", "|---|---:|---:|---:|---:|---:|"]
    lines += [f"| {k} | {v['n']} | {v['mean']:.3f} | {v['p50']:.3f} | {v['p95']:.3f} | {v['p99']:.3f} |"
              for k, v in st.items() if v.get("n")]
    lines.append("")


# --------------------------------------------------------------------------- fault injection


def plot_faults(d: dict, lines: list[str], name: str) -> None:
    tl = d["timeline"]
    fig, ax = plt.subplots(figsize=(6.5, 2.5))
    ax.plot([p["t"] for p in tl], [p["done"] for p in tl], color=SERIES[0])
    top = d["attempts"]["total_runs"]
    for i, ev in enumerate(d["events"]):
        ax.axvline(ev["t"], color=AXIS, linewidth=1, linestyle=":")
        ax.annotate(ev["fault"], (ev["t"], top * 1.1), xytext=(2, -10 * (i % 2)), textcoords="offset points",
                    fontsize=7, color=INK_2, va="top")
    ax.set(title=f"Runs completed while injecting {len(d['events'])} faults", xlabel="seconds since submission",
           ylabel="runs done", ylim=(0, top * 1.12))
    save(fig, name)
    a = d["attempts"]
    lines += [f"## Fault injection ({name})", "", f"Sweep {d['sweep_id']}: {d['runs']} runs, faults "
              f"{', '.join(d['faults'])}, {len(d['events'])} injected, finished in {d['elapsed_s']:.0f} s.", "",
              f"Attempt outcomes: {a['attempt_outcomes']}; redelivered attempts: {a['redelivered_attempts']}; "
              f"result rows: {a['results']}; jobs by status: {a['job_status']}.", ""]
    lines += [f"- {'PASS' if v else 'FAIL'} {k}" for k, v in d["checks"].items()]
    lines.append("")


# --------------------------------------------------------------------------- autoscaling


def plot_autoscaling(d: dict, lines: list[str]) -> None:
    sm = d["samples"]
    t = [s["t"] for s in sm]
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(6.5, 4.0), sharex=True)
    depth = [(s.get("ready") or 0) + (s.get("unacked") or 0) for s in sm]
    a1.plot(t, depth, color=SERIES[0])
    a1.set(title="Queue depth (ready + in flight)", ylabel="messages")
    a2.step(t, [s["replicas"] for s in sm], where="post", color=SERIES[0])
    a2.set(title="Worker replicas", xlabel="seconds since submission", ylabel="pods")
    if d.get("sweep_finished_s"):
        for ax in (a1, a2):
            ax.axvline(d["sweep_finished_s"], color=AXIS, linewidth=1, linestyle=":")
        label_end(a1, d["sweep_finished_s"], max(depth) * 0.9 if depth else 0, "sweep done", dx=4)
    save(fig, "autoscaling")
    lines += ["## Autoscaling", "", f"Max replicas {d['max_replicas']}; first scale-up after "
              f"{d['time_to_first_scale_up_s']} s; sweep finished at {d['sweep_finished_s']} s; "
              f"back to zero at {d['scaled_to_zero_s']} s.", ""]


# --------------------------------------------------------------------------- API load (Locust)


def locust_rows(prefix: str) -> dict[str, dict]:
    p = RESULTS / f"{prefix}_stats.csv"
    if not p.exists():
        return {}
    return {r["Name"]: r for r in csv.DictReader(p.open())}


def plot_locust(path: Path, lines: list[str]) -> None:
    rows = [r for r in csv.DictReader(path.open()) if r.get("Name") == "Aggregated"]
    if not rows:
        return
    t0 = float(rows[0]["Timestamp"])
    t = [float(r["Timestamp"]) - t0 for r in rows]
    num = lambda r, k: float(r[k]) if r.get(k) not in (None, "", "N/A") else float("nan")  # noqa: E731
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(6.5, 4.0), sharex=True)
    for i, (col, name) in enumerate((("50%", "p50"), ("95%", "p95"))):
        ys = [num(r, col) for r in rows]
        a1.plot(t, ys, color=SERIES[i], label=name)
        label_end(a1, t[-1], ys[-1], name, color=INK)
    a1.legend(loc="upper right", frameon=False, fontsize=8)
    # Log scale: a start-up spike would otherwise flatten both percentiles onto the baseline.
    a1.set(title="API response time", ylabel="ms (log scale)", yscale="log")
    a2.plot(t, [num(r, "Requests/s") for r in rows], color=SERIES[0])
    a2.set(title="Throughput", xlabel="seconds", ylabel="requests/s")
    save(fig, "api_load")
    last = rows[-1]
    lines += ["## API load (Locust, mixed reads and submissions)", "",
              f"Final: {last.get('User Count')} users, {num(last, 'Requests/s'):.0f} req/s, "
              f"p50 {num(last, '50%'):.0f} ms, p95 {num(last, '95%'):.0f} ms, "
              f"failures/s {num(last, 'Failures/s'):.2f}.", ""]


def summarize_under_load(lines: list[str]) -> None:
    alone, loaded = latest("scaling"), latest("scaling_under_load")
    idle, busy = locust_rows("locust_idle"), locust_rows("locust_under_load")
    if not (loaded and idle and busy):
        return
    lines += ["## Status polling during a sweep (read-only Locust users)", "",
              "| load test | endpoint | requests | failures | req/s | p50 (ms) | p95 (ms) | p99 (ms) |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for label, rows in (("idle system", idle), ("during sweep", busy)):
        for name in ("/api/v1/jobs/[id]", "Aggregated"):
            r = rows.get(name)
            if r:
                lines.append(f"| {label} | {name} | {r['Request Count']} | {r['Failure Count']} | "
                             f"{float(r['Requests/s']):.1f} | {r['50%']} | {r['95%']} | {r['99%']} |")
    n = loaded["summary"][0]["workers"]
    base = [r["makespan_s"] for r in (alone or {}).get("runs", []) if r["workers"] == n]
    text = f"Sweep makespan with {n} workers: {loaded['summary'][0]['makespan_s']:.1f} s under polling load"
    if base:
        each = ", ".join(f"{m:.1f}" for m in base)
        text += f" vs {statistics.fmean(base):.1f} s without (runs: {each})"
    lines += ["", text + ".", ""]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--host-cpus", type=int, help="mark this core count on the scaling plots (single-host runs)")
    a = p.parse_args()
    lines = ["# BSK-Cloud experiment results", ""]
    d = latest("scaling")
    if d:
        plot_scaling(d, lines, a.host_cpus)
    d = latest("latency")
    if d:
        plot_latency(d, lines)
    for name in ("fault_injection", "fault_injection_mixed"):
        d = latest(name)
        if d:
            plot_faults(d, lines, name)
    d = latest("autoscaling")
    if d:
        plot_autoscaling(d, lines)
    summarize_under_load(lines)
    locust = RESULTS / "locust_stats_history.csv"
    if locust.exists():
        plot_locust(locust, lines)
    (RESULTS / "summary.md").write_text("\n".join(lines) + "\n")
    print(f"wrote {RESULTS / 'summary.md'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
