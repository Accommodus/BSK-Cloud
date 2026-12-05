"""Turn experiment results into figures and a summary table.

Reads ``experiments/results/*-latest.json`` (and Locust's CSV history when
present) and writes PNGs to ``experiments/results/plots/`` plus
``experiments/results/summary.md``.

    python experiments/analyze.py
"""

from __future__ import annotations

import csv
import json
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
    "font.size": 10,
    "axes.edgecolor": AXIS,
    "axes.labelcolor": INK_2,
    "axes.titlecolor": INK,
    "axes.titlesize": 11,
    "axes.titleweight": "bold",
    "axes.titlelocation": "left",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "axes.axisbelow": True,
    "grid.color": GRID,
    "grid.linewidth": 0.8,
    "xtick.color": INK_2,
    "ytick.color": INK_2,
    "lines.linewidth": 2.0,
    "lines.markersize": 7,
    "figure.facecolor": SURFACE,
    "axes.facecolor": SURFACE,
    "savefig.dpi": 200,
    "savefig.bbox": "tight",
})


def latest(name: str) -> dict | None:
    p = RESULTS / f"{name}-latest.json"
    return json.loads(p.read_text()) if p.exists() else None


def label_end(ax, x, y, text, color=INK_2, dx=6, dy=0, ha="left") -> None:
    ax.annotate(text, (x, y), xytext=(dx, dy), textcoords="offset points", color=color, fontsize=9, va="center",
                ha=ha)


def save(fig, name: str) -> Path:
    PLOTS.mkdir(parents=True, exist_ok=True)
    path = PLOTS / f"{name}.png"
    fig.savefig(path)
    plt.close(fig)
    print(f"wrote {path}", file=sys.stderr)
    return path


# --------------------------------------------------------------------------- scaling


def plot_scaling(d: dict, lines: list[str]) -> None:
    s = d["summary"]
    n = [r["workers"] for r in s]
    fig, (a1, a2, a3) = plt.subplots(1, 3, figsize=(13, 3.8), gridspec_kw={"wspace": 0.32})
    a1.plot(n, [r["makespan_s"] for r in s], color=SERIES[0], marker="o")
    a1.set(title="Makespan", xlabel="workers", ylabel="seconds")
    a2.plot(n, n, color=AXIS, linestyle="--", linewidth=1.2)
    label_end(a2, n[-1], n[-1], "ideal", dx=-8, ha="right")
    a2.plot(n, [r["speedup"] for r in s], color=SERIES[0], marker="o")
    label_end(a2, n[-1], s[-1]["speedup"], f"{s[-1]['speedup']:.1f}x", color=INK, dx=-10, ha="right")
    a2.set(title="Speedup", xlabel="workers", ylabel=f"x vs {d['reference'].split(' (')[0]}")
    a3.plot(n, [r["efficiency"] for r in s], color=SERIES[0], marker="o")
    a3.set(title="Parallel efficiency", xlabel="workers", ylabel="speedup / workers", ylim=(0, 1.1))
    for ax in (a1, a2, a3):
        ax.set_xscale("log", base=2)
        ax.set_xticks(n, [str(x) for x in n])
        ax.minorticks_off()
    fig.suptitle(f"Scaling ({d['backend']}, {d['runs'][0]['runs']} runs of {Path(d['sweep_file']).stem})",
                 x=0.01, ha="left", color=INK_2, fontsize=9, y=1.02)
    save(fig, "scaling")
    lines += ["## Scaling", "", f"Reference: {d['reference']} = {d['reference_s']:.1f} s", "",
              "| workers | makespan (s) | runs/s | speedup | efficiency |", "|---:|---:|---:|---:|---:|"]
    lines += [f"| {r['workers']} | {r['makespan_s']:.1f} | {r['throughput_runs_per_s']:.2f} | {r['speedup']:.2f} | "
              f"{r['efficiency']:.2f} |" for r in s]
    lines.append("")


# --------------------------------------------------------------------------- latency


def plot_latency(d: dict, lines: list[str]) -> None:
    st = d["stats"]
    p50 = lambda k: (st.get(k) or {}).get("p50") or 0.0  # noqa: E731
    parts = [
        ("queue wait", p50("queue_wait_s")),
        ("Basilisk integration", p50("sim_time_s")),
        ("build + outputs", max(0.0, p50("run_time_s") - p50("sim_time_s"))),
        ("upload", p50("upload_time_s")),
        ("commit + status", p50("commit_s")),
    ]
    fig, ax = plt.subplots(figsize=(7.5, 3.2))
    y = list(range(len(parts)))[::-1]
    ax.barh(y, [v for _, v in parts], color=SERIES[0], height=0.55)
    ax.set_yticks(y, [k for k, _ in parts])
    for yi, (_, v) in zip(y, parts):
        label_end(ax, v, yi, f"{v * 1000:.0f} ms" if v < 1 else f"{v:.2f} s", color=INK, dx=4)
    ax.set(title="Where a run's time goes (median)", xlabel="seconds")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, max(v for _, v in parts) * 1.25 or 1)
    save(fig, "latency_breakdown")
    lines += ["## Latency breakdown", "", "| component | n | mean (s) | p50 (s) | p95 (s) | p99 (s) |",
              "|---|---:|---:|---:|---:|---:|"]
    lines += [f"| {k} | {v['n']} | {v['mean']:.3f} | {v['p50']:.3f} | {v['p95']:.3f} | {v['p99']:.3f} |"
              for k, v in st.items() if v.get("n")]
    lines.append("")


# --------------------------------------------------------------------------- fault injection


def plot_faults(d: dict, lines: list[str]) -> None:
    tl = d["timeline"]
    fig, ax = plt.subplots(figsize=(8, 3.4))
    ax.plot([p["t"] for p in tl], [p["done"] for p in tl], color=SERIES[0])
    top = max(p["done"] for p in tl) or 1
    for i, ev in enumerate(d["events"]):
        ax.axvline(ev["t"], color=AXIS, linewidth=1, linestyle=":")
        ax.annotate(ev["fault"], (ev["t"], top), xytext=(2, -2 - 10 * (i % 2)), textcoords="offset points",
                    fontsize=8, color=INK_2, rotation=0, va="top")
    ax.set(title=f"Progress while injecting {len(d['events'])} faults", xlabel="seconds since submission",
           ylabel="runs done", ylim=(0, top * 1.12))
    save(fig, "fault_injection")
    a = d["attempts"]
    lines += ["## Fault injection", "", f"Sweep {d['sweep_id']}: {d['runs']} runs, faults {', '.join(d['faults'])}, "
              f"{len(d['events'])} injected, finished in {d['elapsed_s']:.0f} s.", "",
              f"Attempt outcomes: {a['attempt_outcomes']}; redelivered attempts: {a['redelivered_attempts']}; "
              f"result rows: {a['results']}.", ""]
    lines += [f"- {'PASS' if v else 'FAIL'} {k}" for k, v in d["checks"].items()]
    lines.append("")


# --------------------------------------------------------------------------- autoscaling


def plot_autoscaling(d: dict, lines: list[str]) -> None:
    sm = d["samples"]
    t = [s["t"] for s in sm]
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 5), sharex=True)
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


# --------------------------------------------------------------------------- locust


def plot_locust(path: Path, lines: list[str]) -> None:
    rows = [r for r in csv.DictReader(path.open()) if r.get("Name") == "Aggregated"]
    if not rows:
        return
    t0 = float(rows[0]["Timestamp"])
    t = [float(r["Timestamp"]) - t0 for r in rows]
    num = lambda r, k: float(r[k]) if r.get(k) not in (None, "", "N/A") else float("nan")  # noqa: E731
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 5), sharex=True)
    for i, (col, name) in enumerate((("50%", "p50"), ("95%", "p95"))):
        ys = [num(r, col) for r in rows]
        a1.plot(t, ys, color=SERIES[i], label=name)
        label_end(a1, t[-1], ys[-1], name, color=INK)
    a1.legend(loc="upper right", frameon=False, fontsize=9)
    # Log scale: a start-up spike would otherwise flatten both percentiles onto the baseline.
    a1.set(title="API response time", ylabel="ms (log scale)", yscale="log")
    a2.plot(t, [num(r, "Requests/s") for r in rows], color=SERIES[0])
    a2.set(title="Throughput", xlabel="seconds", ylabel="requests/s")
    save(fig, "api_load")
    last = rows[-1]
    lines += ["## API load (Locust)", "", f"Final: {last.get('User Count')} users, {num(last, 'Requests/s'):.0f} req/s, "
              f"p50 {num(last, '50%'):.0f} ms, p95 {num(last, '95%'):.0f} ms, "
              f"failures/s {num(last, 'Failures/s'):.2f}.", ""]


def main() -> int:
    lines = ["# BSK-Cloud experiment results", ""]
    for name, fn in (("scaling", plot_scaling), ("latency", plot_latency), ("fault_injection", plot_faults),
                     ("autoscaling", plot_autoscaling)):
        d = latest(name)
        if d:
            fn(d, lines)
    locust = RESULTS / "locust_stats_history.csv"
    if locust.exists():
        plot_locust(locust, lines)
    (RESULTS / "summary.md").write_text("\n".join(lines) + "\n")
    print(f"wrote {RESULTS / 'summary.md'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
