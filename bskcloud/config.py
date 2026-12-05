"""Service configuration (12-factor: everything comes from BSK_* environment variables)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BSK_", env_file=".env", extra="ignore")

    # --- connections ---------------------------------------------------------
    database_url: str = "postgresql+psycopg://bsk:bsk@localhost:5432/bskcloud"
    redis_url: str = "redis://localhost:6379/0"
    amqp_url: str = "amqp://bsk:bsk@localhost:5672/%2F"
    # RabbitMQ management API, used only for queue statistics (optional).
    rabbitmq_management_url: Optional[str] = None

    # --- storage -------------------------------------------------------------
    storage_backend: Literal["local", "s3", "gcs"] = "local"
    storage_bucket: str = "bsk-cloud"
    storage_local_dir: str = "./data/storage"
    s3_endpoint_url: Optional[str] = None  # e.g. http://minio:9000 inside compose
    s3_public_endpoint_url: Optional[str] = None  # e.g. http://localhost:9000 for browser links
    s3_region: str = "us-east-1"
    s3_access_key: Optional[str] = None
    s3_secret_key: Optional[str] = None
    gcs_signing_service_account: Optional[str] = None  # needed for signed URLs under Workload Identity
    signed_url_ttl_s: int = 900
    public_base_url: str = "http://localhost:8000"  # used for local-storage download links

    # --- queue ---------------------------------------------------------------
    jobs_queue: str = "sim.jobs"
    aggregate_queue: str = "sim.aggregate"
    exchange: str = "bsk"
    dead_letter_exchange: str = "bsk.dlx"
    queue_max_priority: int = 10

    # --- security and limits (also see per-user overrides in the users table) -
    secret_key: str = "dev-secret-change-me"  # HMAC key for local signed URLs
    admin_api_key: Optional[str] = None  # bootstrap admin key, created at API startup
    demo_api_key: Optional[str] = None  # optional demo user for the web UI / experiments
    auth_disabled: bool = False  # development only: every request acts as the demo user
    max_runs_per_sweep: int = 1000
    max_active_jobs_per_user: int = 2000
    max_duration_s: float = 86400.0  # simulated seconds per job
    max_integration_steps: int = 5_000_000
    rate_limit_per_minute: int = 600  # API requests per key per minute
    submit_rate_limit_per_minute: int = 60  # job/sweep submissions per key per minute
    allow_diagnostic_template: bool = True
    max_request_bytes: int = 1_000_000

    # --- worker --------------------------------------------------------------
    worker_id: Optional[str] = None
    max_attempts: int = 3
    job_timeout_s: float = 3600.0  # wall clock per attempt; consumer_timeout must exceed this
    worker_isolation: Literal["process", "inline"] = "process"
    # How per-job children are created: forkserver (Linux default; children fork from a clean,
    # preloaded server process), fork (from the worker itself) or spawn (fresh interpreter, slow).
    worker_start_method: Literal["auto", "forkserver", "fork", "spawn"] = "auto"
    render_plots: bool = True
    preview_points: int = 2000
    worker_queues: str = "jobs,aggregate"
    worker_prefetch: int = 1
    status_ttl_s: int = 7 * 86400
    scratch_dir: Optional[str] = None

    # --- reconciler ----------------------------------------------------------
    reconcile_interval_s: float = 30.0
    unpublished_grace_s: float = 30.0

    # --- misc ----------------------------------------------------------------
    log_level: str = "INFO"
    log_json: bool = True
    cors_origins: str = "*"
    db_pool_size: int = 10
    db_create_tables: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
