"""API load test with Locust.

The API should stay responsive while workers are busy: validation and
submission are cheap (no simulation happens in the API), status reads are
served from Redis.

    # use a dedicated key with high limits, and raise the per-key submit limit on the API
    bskcloud-admin create-user loadtest --rate-limit 1000000 --max-active-jobs 1000000
    BSK_SUBMIT_RATE_LIMIT_PER_MINUTE=1000000 docker compose up -d api

    BSK_API_KEY=<key> locust -f experiments/locustfile.py --host http://localhost:8000 \\
        --headless -u 200 -r 20 -t 3m --csv experiments/results/locust

Rate-limited answers (429) are reported as failures so they stay visible.

``BSK_LOAD_READ_ONLY=1`` turns off submissions: users only poll status, list
jobs and fetch results of existing runs. Run it during a sweep to check that
polling traffic does not slow the workers down.
"""

from __future__ import annotations

import os
import random

from locust import HttpUser, between, task

API_KEY = os.environ.get("BSK_API_KEY", "demo-key")
READ_ONLY = os.environ.get("BSK_LOAD_READ_ONLY", "").lower() in ("1", "true", "yes")
DIAG = {"template": "diagnostic", "work_s": float(os.environ.get("BSK_LOAD_WORK_S", "0.05")), "output_kb": 1}
ATTITUDE = {"template": "attitude_rw", "control": {"pointing_mode": "nadir"},
            "simulation": {"duration_s": 300, "step_s": 0.1, "log_interval_s": 1, "vizard": False}}


class ApiUser(HttpUser):
    """Mix of reads (most traffic) and submissions, like the web UI."""

    wait_time = between(0.5, 2.0)

    def on_start(self) -> None:
        self.client.headers["X-API-Key"] = API_KEY
        self.job_ids: list[str] = []
        if READ_ONLY:  # poll runs that already exist
            r = self.client.get("/api/v1/jobs?limit=20", name="/api/v1/jobs")
            if r.status_code == 200:
                self.job_ids = [j["job_id"] for j in r.json().get("items", [])]

    @task(5)
    def poll_status(self) -> None:
        if not self.job_ids:
            return None if READ_ONLY else self.submit()
        job_id = random.choice(self.job_ids)
        self.client.get(f"/api/v1/jobs/{job_id}", name="/api/v1/jobs/[id]")

    @task(2)
    def list_jobs(self) -> None:
        self.client.get("/api/v1/jobs?limit=20", name="/api/v1/jobs")

    @task(2)
    def templates(self) -> None:
        self.client.get("/api/v1/templates")

    @task(2)
    def validate(self) -> None:
        self.client.post("/api/v1/validate", json=ATTITUDE)

    @task(1)
    def submit(self) -> None:
        if READ_ONLY:
            return self.poll_status()
        with self.client.post("/api/v1/simulations", json={"scenario": DIAG}, catch_response=True) as r:
            if r.status_code == 202:
                self.job_ids = (self.job_ids + [r.json()["job_id"]])[-20:]
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}")

    @task(1)
    def results(self) -> None:
        if self.job_ids:
            # 409 until the run finishes: an expected answer, not an error.
            with self.client.get(f"/api/v1/jobs/{self.job_ids[0]}/results", name="/api/v1/jobs/[id]/results",
                                 catch_response=True) as r:
                if r.status_code in (200, 409):
                    r.success()
