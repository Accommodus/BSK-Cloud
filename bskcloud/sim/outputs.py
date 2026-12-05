"""Output writers: Parquet telemetry, browser preview JSON, and summary plots."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np

from .base import OutputFile


def downsample_indices(n: int, max_points: int) -> np.ndarray:
    """Evenly spaced indices that always include the first and last sample."""
    if n <= max_points or max_points < 2:
        return np.arange(n)
    idx = np.unique(np.linspace(0, n - 1, max_points).round().astype(int))
    return idx


def _clean(values: np.ndarray) -> list:
    arr = np.asarray(values, dtype=float)
    out = np.where(np.isfinite(arr), arr, np.nan)
    # JSON has no NaN: encode as null.
    return [None if math.isnan(x) else float(f"{x:.7g}") for x in out.tolist()]


def write_parquet(columns: dict[str, np.ndarray], path: Path, metadata: Optional[dict[str, Any]] = None,
                  units: Optional[dict[str, str]] = None) -> OutputFile:
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pa.table({k: np.asarray(v) for k, v in columns.items()})
    meta = {b"bskcloud": json.dumps({"metadata": metadata or {}, "units": units or {}}).encode()}
    table = table.replace_schema_metadata({**(table.schema.metadata or {}), **meta})
    pq.write_table(table, path, compression="zstd")
    return OutputFile("telemetry.parquet", path, "application/vnd.apache.parquet", "telemetry")


def write_preview(path: Path, t: np.ndarray, series: dict[str, np.ndarray], units: dict[str, str],
                  groups: list[dict], max_points: int, extra: Optional[dict] = None) -> OutputFile:
    """Downsampled telemetry for the browser (Plotly) plus a plot layout description.

    ``groups`` entries look like
    ``{"title": "Pointing error", "type": "line", "y": ["pointing_error_deg"], "ylabel": "deg"}``;
    special types are ``"3d"`` (x/y/z keys) and ``"geo"`` (lat/lon keys).
    """
    idx = downsample_indices(len(t), max_points)
    payload = {
        "version": 1,
        "t": _clean(np.asarray(t)[idx]),
        "series": {k: _clean(np.asarray(v)[idx]) for k, v in series.items()},
        "units": units,
        "groups": groups,
        "downsampled": bool(len(idx) < len(t)),
        "num_samples": int(len(t)),
    }
    if extra:
        payload.update(extra)
    path.write_text(json.dumps(payload, separators=(",", ":")))
    return OutputFile("preview.json", path, "application/json", "preview")


def write_summary_plot(path: Path, title: str, t: np.ndarray, series: dict[str, np.ndarray],
                       groups: list[dict], units: dict[str, str]) -> Optional[OutputFile]:
    """A static PNG overview of the line-plot groups (for reports and quick looks)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    line_groups = [g for g in groups if g.get("type", "line") == "line"][:6]
    if not line_groups:
        return None
    n = len(line_groups)
    ncols = 2 if n > 1 else 1
    nrows = int(math.ceil(n / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(6.4 * ncols, 3.0 * nrows), squeeze=False)
    idx = downsample_indices(len(t), 4000)
    tt = np.asarray(t)[idx]
    xscale, xlabel = (1 / 60.0, "time [min]") if tt[-1] > 1200 else (1.0, "time [s]")
    for ax, g in zip(axes.flat, line_groups):
        for key in g["y"]:
            ax.plot(tt * xscale, np.asarray(series[key])[idx], lw=1.2, label=g.get("labels", {}).get(key, key))
        ax.set_title(g["title"], fontsize=10)
        ax.set_xlabel(xlabel, fontsize=8)
        ax.set_ylabel(g.get("ylabel", ""), fontsize=8)
        if g.get("log"):
            ax.set_yscale("log")
        ax.grid(alpha=0.3)
        ax.tick_params(labelsize=8)
        if len(g["y"]) > 1:
            ax.legend(fontsize=7, loc="best")
    for ax in list(axes.flat)[n:]:
        ax.axis("off")
    fig.suptitle(title, fontsize=11)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return OutputFile("plots/summary.png", path, "image/png", "plot")


def finite_or_none(x: Any) -> Any:
    """Make metrics JSON-safe (no NaN/inf, numpy scalars converted)."""
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        xf = float(x)
        return xf if math.isfinite(xf) else None
    return x


def clean_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    return {k: finite_or_none(v) for k, v in metrics.items()}


def vec_columns(prefix: str, arr: np.ndarray, suffixes: Iterable[str] = ("x", "y", "z"),
                scale: float = 1.0, unit_suffix: str = "") -> dict[str, np.ndarray]:
    arr = np.asarray(arr)
    return {f"{prefix}_{s}{unit_suffix}": arr[:, i] * scale for i, s in enumerate(suffixes)}


def warm_up() -> None:
    """Exercise the single-threaded output writers once (fonts, Agg renderer, JSON).

    Workers call this before forking per-job children so every child inherits
    initialized caches instead of paying the first-use cost on each run.

    Parquet is deliberately *not* written here: pyarrow starts a thread pool on
    first use, and a child forked from a process with running threads inherits
    the pool's locks but not its threads, so its first Parquet write deadlocks.
    Importing pyarrow (done by the worker) is safe; using it before fork is not.
    """
    import tempfile

    t = np.linspace(0.0, 10.0, 50)
    series = {"a": np.sin(t), "b": np.cos(t), "c": np.exp(-t) + 1e-6}
    # A log axis exercises the mathtext parser used for its tick labels.
    groups = [{"title": "warm-up", "type": "line", "y": ["a", "b"], "ylabel": "-"},
              {"title": "warm-up 2", "type": "line", "y": ["c"], "log": True}]
    with tempfile.TemporaryDirectory(prefix="bsk-warmup-") as d:
        write_preview(Path(d) / "p.json", t, series, {"a": "-", "b": "-"}, groups, max_points=20)
        write_summary_plot(Path(d) / "w.png", "warm-up", t, series, groups, {"a": "-", "b": "-", "c": "-"})
