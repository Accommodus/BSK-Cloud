"""Process isolation: a crashing or hanging simulation cannot take the worker down."""

import sys
import time

import pytest

from bskcloud.messages import SimJobMsg
from bskcloud.worker.executor import ProcessExecutor

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses fork")


@pytest.fixture
def executor(settings):
    settings.redis_url = "redis://127.0.0.1:1/0"  # unreachable on purpose: progress updates are best-effort
    return ProcessExecutor(settings)


def msg(**params):
    return SimJobMsg(job_id="00000000-0000-0000-0000-000000000001", template="diagnostic",
                     params={"template": "diagnostic", "work_s": 0.05, **params}, seed=1,
                     output_prefix="jobs/test/")


def test_ok(executor, services):
    out = executor.run(msg(output_kb=2), 1, time.sleep)
    assert out.kind == "ok", out.error
    assert out.result["files"] and out.result["metrics"]["work_s"] == 0.05
    for f in out.result["files"]:
        assert services.storage.exists(f["key"])


def test_hard_crash_is_contained(executor):
    out = executor.run(msg(crash_probability=1.0), 1, time.sleep)
    assert out.kind == "crashed" and out.exit_code == 17


def test_exception_is_reported(executor):
    out = executor.run(msg(fail_probability=1.0), 1, time.sleep)
    assert out.kind == "error" and "InjectedFailure" in out.error


def test_invalid_parameters_are_reported(executor):
    out = executor.run(msg(work_s=-1), 1, time.sleep)
    assert out.kind == "error" and "ValidationError" in out.error


def test_timeout_kills_the_child(executor, settings):
    settings.job_timeout_s = 0.5
    t0 = time.monotonic()
    out = executor.run(msg(work_s=30), 1, time.sleep)
    assert out.kind == "timeout" and time.monotonic() - t0 < 5


def test_abort_on_shutdown(executor):
    calls = {"n": 0}

    def wait(s):
        calls["n"] += 1
        if calls["n"] == 2:
            executor.abort = True
        time.sleep(s)

    out = executor.run(msg(work_s=30), 1, wait)
    assert out.kind == "aborted"


@pytest.mark.basilisk
def test_preloaded_worker_can_fork_parquet_writing_jobs(tmp_path):
    """Regression: warming the output writers before fork must not deadlock children.

    Runs in a fresh interpreter, exactly like a worker: preload, then fork a job
    that writes Parquet (pyarrow's thread pool must not be started in the parent).
    """
    import subprocess
    import textwrap

    script = textwrap.dedent(f"""
        import time
        from bskcloud.config import Settings
        from bskcloud.messages import SimJobMsg
        from bskcloud.worker.executor import ProcessExecutor
        from bskcloud.worker.main import _preload_basilisk
        assert _preload_basilisk()
        s = Settings(storage_backend="local", storage_local_dir="{tmp_path / 'store'}", job_timeout_s=60,
                     redis_url="redis://127.0.0.1:1/0", scratch_dir="{tmp_path}")
        msg = SimJobMsg(job_id="00000000-0000-0000-0000-0000000000aa", template="orbit", seed=1,
                        params={{"template": "orbit", "simulation": {{"duration_s": 600, "step_s": 10,
                                "log_interval_s": 10, "vizard": False}}}}, output_prefix="jobs/x/")
        ex = ProcessExecutor(s)
        for _ in range(2):
            out = ex.run(msg, 1, time.sleep)
            assert out.kind == "ok", out.error
        print("ok")
    """)
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0 and "ok" in res.stdout, res.stderr[-2000:]
