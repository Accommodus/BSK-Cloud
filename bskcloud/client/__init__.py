"""Python client for the BSK-Cloud REST API.

    from bskcloud.client import Client

    c = Client("http://localhost:8000", api_key="...")
    job = c.submit({"template": "attitude_rw", "control": {"mode": "nadir"}})
    status = c.wait(job["job_id"])
    results = c.results(job["job_id"])
    c.download_results(job["job_id"], "out/")

Only depends on httpx (a core dependency), so it can be installed without
the server extras: ``pip install bskcloud``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import httpx

DEFAULT_URL = "http://localhost:8000"
API = "/api/v1"
JOB_TERMINAL = {"DONE", "FAILED", "CANCELLED"}
SWEEP_TERMINAL = {"DONE", "CANCELLED"}


class APIError(Exception):
    """A non-2xx answer from the API."""

    def __init__(self, status_code: int, detail: Any, method: str = "", path: str = ""):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"{method} {path} -> {status_code}: {detail}")


class WaitTimeout(TimeoutError):
    pass


class Client:
    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None, timeout: float = 30.0,
                 http: Optional[httpx.Client] = None, max_retries: int = 4):
        """``http`` lets tests pass a FastAPI TestClient (an httpx.Client)."""
        self.base_url = (base_url or os.environ.get("BSK_API_URL") or DEFAULT_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("BSK_API_KEY")
        self.max_retries = max_retries
        self._owns_http = http is None
        self.http = http or httpx.Client(base_url=self.base_url, timeout=timeout)

    # ------------------------------------------------------------------ plumbing

    def close(self) -> None:
        if self._owns_http:
            self.http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self.api_key} if self.api_key else {}

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Send a request; retries 429/502/503/504 and connection errors with backoff."""
        url = path if path.startswith("http") else (path if path.startswith("/") else f"{API}/{path}")
        delay = 0.5
        for attempt in range(self.max_retries + 1):
            try:
                r = self.http.request(method, url, headers=self._headers(), **kwargs)
            except httpx.TransportError:
                if attempt == self.max_retries:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 10)
                continue
            if r.status_code in (429, 502, 503, 504) and attempt < self.max_retries:
                retry_after = r.headers.get("Retry-After")
                time.sleep(float(retry_after) if retry_after and retry_after.isdigit() else delay)
                delay = min(delay * 2, 10)
                continue
            if r.status_code >= 400:
                try:
                    detail = r.json().get("detail", r.text)
                except ValueError:
                    detail = r.text
                raise APIError(r.status_code, detail, method, url)
            if r.status_code == 204 or not r.content:
                return None
            return r.json()
        raise AssertionError("unreachable")

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path: str, body: Any = None, **params: Any) -> Any:
        return self.request("POST", path, json=body, params={k: v for k, v in params.items() if v is not None})

    def delete(self, path: str) -> Any:
        return self.request("DELETE", path)

    # ------------------------------------------------------------------ templates

    def templates(self) -> list[dict[str, Any]]:
        return self.get("templates")

    def template(self, name: str) -> dict[str, Any]:
        return self.get(f"templates/{name}")

    def validate(self, scenario: dict[str, Any]) -> dict[str, Any]:
        return self.post("validate", scenario)

    # ------------------------------------------------------------------ single runs

    def submit(self, scenario: Optional[dict[str, Any]] = None, *, scenario_id: Optional[str] = None,
               overrides: Optional[dict[str, Any]] = None, seed: Optional[int] = None,
               name: Optional[str] = None) -> dict[str, Any]:
        body: dict[str, Any] = {"overrides": overrides or {}}
        if scenario is not None:
            body["scenario"] = scenario
        if scenario_id is not None:
            body["scenario_id"] = scenario_id
        if seed is not None:
            body["seed"] = seed
        if name is not None:
            body["name"] = name
        return self.post("simulations", body)

    def job(self, job_id: str) -> dict[str, Any]:
        return self.get(f"jobs/{job_id}")

    def results(self, job_id: str) -> dict[str, Any]:
        return self.get(f"jobs/{job_id}/results")

    def job_scenario(self, job_id: str) -> dict[str, Any]:
        return self.get(f"jobs/{job_id}/scenario")

    def rerun(self, job_id: str) -> dict[str, Any]:
        return self.post(f"jobs/{job_id}/rerun")

    def cancel(self, job_id: str) -> dict[str, Any]:
        return self.delete(f"jobs/{job_id}")

    def jobs(self, status: Optional[str] = None, include_sweeps: bool = False, limit: int = 50,
             offset: int = 0) -> dict[str, Any]:
        return self.get("jobs", status=status, include_sweeps=str(include_sweeps).lower(), limit=limit,
                        offset=offset)

    def wait(self, job_id: str, timeout: float = 3600, poll: float = 1.0,
             on_update: Optional[Callable[[dict[str, Any]], None]] = None) -> dict[str, Any]:
        """Poll until the job is DONE, FAILED or CANCELLED; returns the final status."""
        deadline = time.monotonic() + timeout
        while True:
            st = self.job(job_id)
            if on_update:
                on_update(st)
            if st["status"] in JOB_TERMINAL:
                return st
            if time.monotonic() > deadline:
                raise WaitTimeout(f"job {job_id} still {st['status']} after {timeout:.0f}s")
            time.sleep(poll)

    def run(self, scenario: dict[str, Any], timeout: float = 3600, **kwargs: Any) -> dict[str, Any]:
        """Submit, wait and return the results (raises APIError if the run failed)."""
        job = self.submit(scenario, **kwargs)
        st = self.wait(job["job_id"], timeout=timeout)
        if st["status"] != "DONE":
            raise APIError(409, f"job {job['job_id']} ended {st['status']}: {st.get('error')}")
        return self.results(job["job_id"])

    # ------------------------------------------------------------------ sweeps

    def submit_sweep(self, spec: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
        return self.post("sweeps", spec, dry_run=str(dry_run).lower())

    def sweep(self, sweep_id: str) -> dict[str, Any]:
        return self.get(f"sweeps/{sweep_id}")

    def sweep_jobs(self, sweep_id: str, status: Optional[str] = None, limit: int = 200,
                   offset: int = 0) -> dict[str, Any]:
        return self.get(f"sweeps/{sweep_id}/jobs", status=status, limit=limit, offset=offset)

    def iter_sweep_jobs(self, sweep_id: str, status: Optional[str] = None, page: int = 500) -> Iterator[dict]:
        offset = 0
        while True:
            p = self.sweep_jobs(sweep_id, status=status, limit=page, offset=offset)
            yield from p["items"]
            offset += len(p["items"])
            if not p["items"] or offset >= p["total"]:
                return

    def sweep_results(self, sweep_id: str) -> dict[str, Any]:
        return self.get(f"sweeps/{sweep_id}/results")

    def sweep_spec(self, sweep_id: str) -> dict[str, Any]:
        return self.get(f"sweeps/{sweep_id}/spec")

    def sweep_attempts(self, sweep_id: str) -> dict[str, Any]:
        """Delivery-log summary (retries, redeliveries, duplicates) for fault-tolerance checks."""
        return self.get(f"sweeps/{sweep_id}/attempts")

    def cancel_sweep(self, sweep_id: str) -> dict[str, Any]:
        return self.delete(f"sweeps/{sweep_id}")

    def sweeps(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        return self.get("sweeps", limit=limit, offset=offset)

    def wait_sweep(self, sweep_id: str, timeout: float = 6 * 3600, poll: float = 2.0,
                   on_update: Optional[Callable[[dict[str, Any]], None]] = None) -> dict[str, Any]:
        """Poll until the sweep is aggregated (DONE) or CANCELLED."""
        deadline = time.monotonic() + timeout
        while True:
            st = self.sweep(sweep_id)
            if on_update:
                on_update(st)
            if st["status"] in SWEEP_TERMINAL:
                return st
            if time.monotonic() > deadline:
                raise WaitTimeout(f"sweep {sweep_id} still {st['status']} after {timeout:.0f}s")
            time.sleep(poll)

    # ------------------------------------------------------------------ files

    def download(self, file: dict[str, Any] | str, dest: str | os.PathLike, name: Optional[str] = None) -> Path:
        """Download a signed file link (a FileLink dict or URL) into directory ``dest``."""
        url = file["url"] if isinstance(file, dict) else file
        fname = name or (file["name"] if isinstance(file, dict) else url.split("?")[0].rsplit("/", 1)[-1])
        out = Path(dest).resolve()
        path = (out / fname).resolve()
        if out != path and out not in path.parents:  # names like "../x" or "/etc/x" from a hostile server
            raise ValueError(f"refusing to write {fname!r} outside {out}")
        path.parent.mkdir(parents=True, exist_ok=True)  # names may contain folders, e.g. plots/summary.png
        if url.startswith(self.base_url + "/"):
            # Local storage backend: the API serves the file itself.
            stream = self.http.stream("GET", url[len(self.base_url):])
        elif url.startswith(("http://", "https://")):
            # Signed object-store URL (S3/GCS): the signature is the credential, no API key.
            stream = httpx.stream("GET", url, timeout=120, follow_redirects=True)
        else:
            stream = self.http.stream("GET", url)
        with stream as r:
            if r.status_code >= 400:
                raise APIError(r.status_code, r.read().decode(errors="replace")[:300], "GET", fname)
            tmp = path.with_suffix(path.suffix + ".part")
            with open(tmp, "wb") as fh:
                for chunk in r.iter_bytes():
                    fh.write(chunk)
            tmp.replace(path)
        return path

    def download_results(self, job_id: str, dest: str | os.PathLike,
                         kinds: Optional[set[str]] = None) -> list[Path]:
        res = self.results(job_id)
        return [self.download(f, dest) for f in res["files"] if kinds is None or f["kind"] in kinds]

    def download_sweep_results(self, sweep_id: str, dest: str | os.PathLike) -> list[Path]:
        res = self.sweep_results(sweep_id)
        return [self.download(f, dest) for f in res["files"]]

    # ------------------------------------------------------------------ account / system

    def me(self) -> dict[str, Any]:
        return self.get("me")

    def stats(self) -> dict[str, Any]:
        return self.get("system/stats")

    def create_user(self, name: str, role: str = "user", **limits: Any) -> dict[str, Any]:
        return self.post("admin/users", {"name": name, "role": role, **limits})

    def health(self) -> dict[str, Any]:
        return self.request("GET", "/readyz")


__all__ = ["Client", "APIError", "WaitTimeout", "JOB_TERMINAL", "SWEEP_TERMINAL"]
