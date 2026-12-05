"""``bskcloud`` command-line client.

    export BSK_API_URL=http://localhost:8000 BSK_API_KEY=...
    bskcloud templates
    bskcloud submit examples/attitude_nadir.json --set control.K=5 --wait --download out/
    bskcloud sweep examples/sweep_mc_attitude.json --wait --download out/
    bskcloud jobs --status FAILED
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import APIError, Client, WaitTimeout


def _load(path: str) -> dict[str, Any]:
    text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path}: not valid JSON ({exc})") from None


def _parse_set(items: list[str]) -> dict[str, Any]:
    """``--set orbit.inc_deg=98`` -> {"orbit.inc_deg": 98} (JSON values, else strings)."""
    out: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"--set expects path=value, got {item!r}")
        k, v = item.split("=", 1)
        try:
            out[k.strip()] = json.loads(v)
        except json.JSONDecodeError:
            out[k.strip()] = v
    return out


def _print(obj: Any, as_json: bool) -> None:
    if as_json or not isinstance(obj, (dict, list)):
        print(json.dumps(obj, indent=2, default=str) if not isinstance(obj, str) else obj)
        return
    print(json.dumps(obj, indent=2, default=str))


def _table(rows: list[dict[str, Any]], cols: list[str]) -> None:
    if not rows:
        print("(none)")
        return
    data = [[("" if r.get(c) is None else str(r.get(c))) for c in cols] for r in rows]
    widths = [max(len(c), *(len(d[i]) for d in data)) for i, c in enumerate(cols)]
    print("  ".join(c.upper().ljust(w) for c, w in zip(cols, widths)))
    for d in data:
        print("  ".join(v.ljust(w) for v, w in zip(d, widths)))


def _progress_line(st: dict[str, Any]) -> None:
    if "total" in st:  # sweep
        msg = (f"\r{st['status']:<11} {st['done']}/{st['total']} done, {st['failed']} failed, "
               f"{st['running']} running ({100 * st['progress']:.0f}%)")
    else:
        msg = f"\r{st['status']:<9} {100 * (st.get('progress') or 0):5.1f}%  attempt {st.get('attempt') or '-'}"
    sys.stderr.write(msg.ljust(70))
    sys.stderr.flush()


def _metrics_table(metrics: dict[str, Any]) -> None:
    flat = {k: v for k, v in metrics.items() if not isinstance(v, (dict, list))}
    w = max((len(k) for k in flat), default=0)
    for k, v in flat.items():
        print(f"  {k.ljust(w)}  {v:.6g}" if isinstance(v, float) else f"  {k.ljust(w)}  {v}")


def cmd_templates(c: Client, a: argparse.Namespace) -> int:
    ts = c.templates()
    if a.json:
        _print(ts, True)
    else:
        _table(ts, ["name", "description"])
    return 0


def cmd_template(c: Client, a: argparse.Namespace) -> int:
    t = c.template(a.name)
    _print(t if a.schema else t["defaults"], True)
    return 0


def cmd_validate(c: Client, a: argparse.Namespace) -> int:
    res = c.validate(_load(a.file))
    if a.json:
        _print(res, True)
    elif res["valid"]:
        print("valid")
        for k, v in res.get("derived", {}).items():
            print(f"  {k}: {v}")
    else:
        print("invalid:")
        for e in res["errors"]:
            print(f"  {e.get('loc')}: {e.get('msg')}")
    return 0 if res["valid"] else 1


def _finish_job(c: Client, job_id: str, a: argparse.Namespace) -> int:
    st = c.wait(job_id, timeout=a.timeout, on_update=None if a.json else _progress_line)
    if not a.json:
        sys.stderr.write("\n")
    if st["status"] != "DONE":
        _print(st, a.json) if a.json else print(f"job {job_id} {st['status']}: {st.get('error') or ''}")
        return 1
    res = c.results(job_id)
    if a.json:
        _print(res, True)
    else:
        print(f"job {job_id} DONE in {res['timings'].get('run_time_s') or 0:.2f}s "
              f"(queue wait {res['timings'].get('queue_wait_s') or 0:.2f}s, attempts {res['attempts']})")
        _metrics_table(res["metrics"])
    if getattr(a, "download", None):
        for p in c.download_results(job_id, a.download):
            print(f"  saved {p}", file=sys.stderr)
    return 0


def cmd_submit(c: Client, a: argparse.Namespace) -> int:
    doc = _load(a.file)
    overrides = _parse_set(a.set)
    if "scenario" in doc or "scenario_id" in doc:  # a full SimulationRequest body
        body = dict(doc)
        body["overrides"] = {**body.get("overrides", {}), **overrides}
        if a.seed is not None:
            body["seed"] = a.seed
        if a.name:
            body["name"] = a.name
        job = c.post("simulations", body)
    else:
        job = c.submit(doc, overrides=overrides, seed=a.seed, name=a.name)
    if not a.wait:
        _print(job, True) if a.json else print(job["job_id"])
        return 0
    if not a.json:
        print(f"submitted {job['job_id']}", file=sys.stderr)
    return _finish_job(c, job["job_id"], a)


def cmd_status(c: Client, a: argparse.Namespace) -> int:
    _print(c.job(a.job_id), True)
    return 0


def cmd_wait(c: Client, a: argparse.Namespace) -> int:
    return _finish_job(c, a.job_id, a)


def cmd_results(c: Client, a: argparse.Namespace) -> int:
    res = c.results(a.job_id)
    if a.json:
        _print(res, True)
    else:
        print(f"{res['name']} ({res['template']}), seed {res['seed']}, attempts {res['attempts']}")
        _metrics_table(res["metrics"])
        print("files:")
        for f in res["files"]:
            print(f"  {f['name']:<24} {f['kind']:<10} {f['size']:>10} B")
    if a.download:
        for p in c.download_results(a.job_id, a.download):
            print(f"  saved {p}", file=sys.stderr)
    return 0


def cmd_cancel(c: Client, a: argparse.Namespace) -> int:
    _print(c.cancel(a.job_id), True)
    return 0


def cmd_rerun(c: Client, a: argparse.Namespace) -> int:
    job = c.rerun(a.job_id)
    _print(job, True) if a.json else print(job["job_id"])
    return 0


def cmd_jobs(c: Client, a: argparse.Namespace) -> int:
    p = c.jobs(status=a.status, include_sweeps=a.all, limit=a.limit)
    if a.json:
        _print(p, True)
    else:
        _table(p["items"], ["job_id", "name", "template", "status", "attempts", "run_time_s", "created_at"])
        print(f"({len(p['items'])} of {p['total']})")
    return 0


def _finish_sweep(c: Client, sweep_id: str, a: argparse.Namespace) -> int:
    st = c.wait_sweep(sweep_id, timeout=a.timeout, on_update=None if a.json else _progress_line)
    if not a.json:
        sys.stderr.write("\n")
    res = c.sweep_results(sweep_id) if st["status"] in ("DONE", "CANCELLED") else None
    if a.json:
        _print({"status": st, "results": res}, True)
    else:
        print(f"sweep {sweep_id} {st['status']}: {st['done']} done, {st['failed']} failed, "
              f"{st['cancelled']} cancelled of {st['total']}")
        _print_summary(res)
    if getattr(a, "download", None) and res:
        for p in c.download_sweep_results(sweep_id, a.download):
            print(f"  saved {p}", file=sys.stderr)
    return 0 if st["status"] == "DONE" and st["failed"] == 0 else 1


def _print_summary(res: Any) -> None:
    summary = (res or {}).get("summary") or {}
    metrics = summary.get("metrics") or {}
    rows = [{"metric": k, **{s: (f"{v[s]:.5g}" if isinstance(v.get(s), float) else v.get(s))
                             for s in ("count", "mean", "std", "min", "p50", "p95", "max")}}
            for k, v in metrics.items() if isinstance(v, dict) and "mean" in v]
    if rows:
        _table(rows, ["metric", "count", "mean", "std", "min", "p50", "p95", "max"])
    for k, v in (summary.get("fractions") or {}).items():
        print(f"fraction {k}: {v:.3f}")


def cmd_sweep(c: Client, a: argparse.Namespace) -> int:
    spec = _load(a.file)
    if a.runs is not None:
        spec["num_runs"] = a.runs
    if a.seed is not None:
        spec["seed"] = a.seed
    res = c.submit_sweep(spec, dry_run=a.dry_run)
    if a.dry_run:
        if a.json:
            _print(res, True)
        else:
            shown = res["runs"][:10]
            print(f"{res['total_runs']} runs (first {len(shown)}):")
            for r in shown:
                print(f"  #{r['run_index']:<5} seed {r['seed']:<11} {json.dumps(r['overrides'])}")
        return 0
    if not a.wait:
        _print(res, True) if a.json else print(res["sweep_id"])
        return 0
    if not a.json:
        print(f"submitted sweep {res['sweep_id']} ({res['total_runs']} runs)", file=sys.stderr)
    return _finish_sweep(c, res["sweep_id"], a)


def cmd_sweep_status(c: Client, a: argparse.Namespace) -> int:
    _print(c.sweep(a.sweep_id), True)
    return 0


def cmd_sweep_wait(c: Client, a: argparse.Namespace) -> int:
    return _finish_sweep(c, a.sweep_id, a)


def cmd_sweep_results(c: Client, a: argparse.Namespace) -> int:
    res = c.sweep_results(a.sweep_id)
    if a.json:
        _print(res, True)
    else:
        _print_summary(res)
    if a.download:
        for p in c.download_sweep_results(a.sweep_id, a.download):
            print(f"  saved {p}", file=sys.stderr)
    return 0


def cmd_sweep_cancel(c: Client, a: argparse.Namespace) -> int:
    _print(c.cancel_sweep(a.sweep_id), True)
    return 0


def cmd_sweeps(c: Client, a: argparse.Namespace) -> int:
    p = c.sweeps(limit=a.limit)
    if a.json:
        _print(p, True)
    else:
        _table(p["items"], ["sweep_id", "name", "kind", "template", "status", "total_runs", "done", "failed"])
    return 0


def cmd_me(c: Client, a: argparse.Namespace) -> int:
    _print(c.me(), True)
    return 0


def cmd_stats(c: Client, a: argparse.Namespace) -> int:
    _print(c.stats(), True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bskcloud", description="BSK-Cloud command-line client")
    p.add_argument("--url", help="API base URL (env BSK_API_URL, default http://localhost:8000)")
    p.add_argument("--api-key", help="API key (env BSK_API_KEY)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn, help_: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    add("templates", cmd_templates, "list scenario templates")
    sp = add("template", cmd_template, "print a template's default scenario")
    sp.add_argument("name")
    sp.add_argument("--schema", action="store_true", help="print the JSON schema and limits too")
    sp = add("validate", cmd_validate, "validate a scenario file without submitting it")
    sp.add_argument("file", help="scenario JSON ('-' for stdin)")

    sp = add("submit", cmd_submit, "submit one simulation")
    sp.add_argument("file", help="scenario JSON, or a full request body with 'scenario'/'scenario_id'")
    sp.add_argument("--set", action="append", metavar="PATH=VALUE", help="override a field, e.g. orbit.inc_deg=98")
    sp.add_argument("--seed", type=int)
    sp.add_argument("--name")
    sp.add_argument("--wait", action="store_true", help="wait for completion and print metrics")
    sp.add_argument("--download", metavar="DIR", help="with --wait: download output files")
    sp.add_argument("--timeout", type=float, default=3600)

    for name, fn, h in (("status", cmd_status, "show job status"), ("cancel", cmd_cancel, "cancel a job"),
                        ("rerun", cmd_rerun, "submit a copy of a job")):
        add(name, fn, h).add_argument("job_id")
    sp = add("wait", cmd_wait, "wait for a job")
    sp.add_argument("job_id")
    sp.add_argument("--download", metavar="DIR")
    sp.add_argument("--timeout", type=float, default=3600)
    sp = add("results", cmd_results, "show a finished job's metrics and files")
    sp.add_argument("job_id")
    sp.add_argument("--download", metavar="DIR")
    sp = add("jobs", cmd_jobs, "list your jobs")
    sp.add_argument("--status")
    sp.add_argument("--all", action="store_true", help="include jobs that belong to sweeps")
    sp.add_argument("--limit", type=int, default=50)

    sp = add("sweep", cmd_sweep, "submit a parameter sweep or Monte Carlo campaign")
    sp.add_argument("file", help="sweep JSON")
    sp.add_argument("--runs", type=int, help="override num_runs (Monte Carlo)")
    sp.add_argument("--seed", type=int, help="override the master seed")
    sp.add_argument("--dry-run", action="store_true", help="expand and validate only")
    sp.add_argument("--wait", action="store_true")
    sp.add_argument("--download", metavar="DIR")
    sp.add_argument("--timeout", type=float, default=6 * 3600)
    for name, fn, h in (("sweep-status", cmd_sweep_status, "show sweep progress"),
                        ("sweep-cancel", cmd_sweep_cancel, "cancel a sweep's remaining runs")):
        add(name, fn, h).add_argument("sweep_id")
    sp = add("sweep-wait", cmd_sweep_wait, "wait for a sweep to be aggregated")
    sp.add_argument("sweep_id")
    sp.add_argument("--download", metavar="DIR")
    sp.add_argument("--timeout", type=float, default=6 * 3600)
    sp = add("sweep-results", cmd_sweep_results, "show a sweep's aggregate statistics")
    sp.add_argument("sweep_id")
    sp.add_argument("--download", metavar="DIR", help="download summary.json and results.csv")
    sp = add("sweeps", cmd_sweeps, "list your sweeps")
    sp.add_argument("--limit", type=int, default=50)

    add("me", cmd_me, "show your account and limits")
    add("stats", cmd_stats, "queue depths, workers and job counts")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        with Client(args.url, args.api_key) as client:
            return args.fn(client, args)
    except APIError as exc:
        print(f"error {exc.status_code}: {json.dumps(exc.detail) if not isinstance(exc.detail, str) else exc.detail}",
              file=sys.stderr)
        return 2
    except WaitTimeout as exc:
        print(f"timeout: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # output piped into head etc.
        sys.stderr.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
