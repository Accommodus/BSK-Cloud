"""Python client and CLI, run against the in-process API."""

import json

import pytest

from bskcloud.client import APIError, Client
from bskcloud.client import cli
from tests.conftest import DEMO_KEY, drain

DIAG = {"template": "diagnostic", "work_s": 0.01, "output_kb": 2}


@pytest.fixture
def api(client):
    return Client("http://testserver", DEMO_KEY, http=client, max_retries=0)


def test_submit_wait_results_download(api, services, processor, tmp_path):
    job = api.submit(DIAG, seed=3, name="t")
    drain(services, processor)
    st = api.wait(job["job_id"], timeout=5, poll=0.01)
    assert st["status"] == "DONE"
    res = api.results(job["job_id"])
    assert res["seed"] == 3
    paths = api.download_results(job["job_id"], tmp_path)
    assert paths and all(p.exists() and p.stat().st_size > 0 for p in paths)


def test_errors_raise(api):
    with pytest.raises(APIError) as exc:
        api.submit({"template": "orbit", "orbit": {"sma_km": 10}})
    assert exc.value.status_code == 422
    with pytest.raises(APIError) as exc:
        api.job("00000000-0000-0000-0000-000000000000")
    assert exc.value.status_code == 404


def test_download_refuses_paths_outside_destination(api, tmp_path):
    with pytest.raises(ValueError, match="outside"):
        api.download({"name": "../evil.txt", "url": "/files/x"}, tmp_path)


def test_sweep_helpers(api, services, processor, tmp_path):
    sw = api.submit_sweep({"kind": "monte_carlo", "num_runs": 5, "base": DIAG})
    drain(services, processor)
    assert api.wait_sweep(sw["sweep_id"], timeout=5, poll=0.01)["status"] == "DONE"
    assert len(list(api.iter_sweep_jobs(sw["sweep_id"], page=2))) == 5
    names = {p.name for p in api.download_sweep_results(sw["sweep_id"], tmp_path)}
    assert names == {"summary.json", "results.csv"}


@pytest.fixture
def run_cli(client, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Client", lambda url, key: Client("http://testserver", DEMO_KEY, http=client))

    def run(*argv):
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err
    return run


def test_cli(run_cli, services, processor, tmp_path):
    code, out, _ = run_cli("templates")
    assert code == 0 and "attitude_rw" in out
    f = tmp_path / "s.json"
    f.write_text(json.dumps(DIAG))
    code, out, _ = run_cli("submit", str(f), "--set", "work_s=0.02", "--seed", "4")
    job_id = out.strip()
    assert code == 0 and len(job_id) == 36
    drain(services, processor)
    code, out, _ = run_cli("--json", "results", job_id, "--download", str(tmp_path / "out"))
    res = json.loads(out)
    assert code == 0 and res["metrics"]["work_s"] == 0.02 and res["seed"] == 4
    assert (tmp_path / "out").exists()
    code, out, _ = run_cli("jobs")
    assert job_id in out


def test_cli_validate_and_errors(run_cli, tmp_path):
    f = tmp_path / "bad.json"
    f.write_text(json.dumps({"template": "orbit", "orbit": {"sma_km": 6000}}))
    code, out, _ = run_cli("validate", str(f))
    assert code == 1 and "perigee" in out
    code, _, err = run_cli("submit", str(f))
    assert code == 2 and "error 422" in err


def test_cli_sweep_dry_run(run_cli, tmp_path):
    f = tmp_path / "sw.json"
    f.write_text(json.dumps({"kind": "grid", "base": DIAG, "parameters": [{"path": "work_s", "values": [0.01, 0.02]}]}))
    code, out, _ = run_cli("sweep", str(f), "--dry-run")
    assert code == 0 and out.startswith("2 runs")
