"""M4 tests: FastAPI control plane (idempotent submit, status/events/budget, artifact download)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from agentrun.api import create_app
from agentrun.models import SandboxLimits
from agentrun.planner import ReplayPlanner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore
from agentrun.worker import Worker

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"


def test_api_idempotent_submit_worker_execution_and_artifact_download(tmp_path: Path) -> None:
    data_dir = tmp_path / "api_data"
    app = create_app(data_dir=data_dir)
    client = TestClient(app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["journal_mode"] == "wal"

    csv_text = SAMPLE_CSV.read_text(encoding="utf-8")
    headers = {"Idempotency-Key": "api-idem-key-001"}
    payload = {
        "goal": "Analyze uploaded orders CSV",
        "input_filename": "orders_sample.csv",
        "input_csv_content": csv_text,
        "max_calls": 10,
    }

    r1 = client.post("/runs", json=payload, headers=headers)
    assert r1.status_code == 201
    run_id = r1.json()["run_id"]
    assert r1.json()["created"] is True

    # Repeat request with identical Idempotency-Key returns same run_id (HTTP 200)
    r2 = client.post("/runs", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["run_id"] == run_id
    assert r2.json()["created"] is False

    # Worker consumes the API-submitted run in Docker sandbox
    store = SQLiteStore(data_dir / "agentrun.db")
    worker = Worker(
        store=store,
        sandbox=DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0)),
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=data_dir / "workspaces",
        worker_id="api-test-worker",
    )
    results = worker.run_until_idle(wait_for_active_leases=False)
    assert len(results) == 1
    assert results[0].run_id == run_id

    # Inspect status, events, budget, and download verified artifacts via API
    r_get = client.get(f"/runs/{run_id}")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["status"] == "succeeded"
    assert body["verification"]["passed"] is True
    assert body["budget"]["used_calls"] == 3
    assert len(body["artifacts"]) == 3

    r_events = client.get(f"/runs/{run_id}/events")
    assert r_events.status_code == 200
    ev_types = [e["event_type"] for e in r_events.json()["events"]]
    assert "run_created" in ev_types
    assert "artifacts_published" in ev_types
    assert "run_succeeded" in ev_types

    r_budget = client.get(f"/runs/{run_id}/budget")
    assert r_budget.status_code == 200
    assert r_budget.json()["used_calls"] == 3

    r_md = client.get(f"/runs/{run_id}/artifacts/summary.md")
    assert r_md.status_code == 200
    assert "24597.25" in r_md.text

    r_bad = client.get(f"/runs/{run_id}/artifacts/..secret.txt")
    assert r_bad.status_code == 400


def test_dashboard_html_and_idempotent_coding_run_dispatch(tmp_path: Path) -> None:
    data_dir = tmp_path / "dash_data"
    repo_dir = REPO_ROOT / "examples" / "coding_paginator" / "repo"
    hidden_dir = REPO_ROOT / "examples" / "coding_paginator" / "hidden_tests"
    app = create_app(data_dir=data_dir)
    client = TestClient(app)

    # 1. Self-contained Mini Codex Cloud dashboard serves cleanly at GET /
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "AgentRun Control Plane" in r_ui.text
    assert "/coding-runs" in r_ui.text

    # 2. Idempotent background coding job submission via POST /coding-runs
    headers = {"Idempotency-Key": "dash-coding-001"}
    payload = {
        "repo_dir": str(repo_dir),
        "hidden_tests_dir": str(hidden_dir),
        "goal": "Fix off-by-one bug in paginator.py",
        "max_tokens": 50000,
    }
    r1 = client.post("/coding-runs", json=payload, headers=headers)
    assert r1.status_code == 201
    crun_id = r1.json()["run_id"]
    assert r1.json()["created"] is True

    r2 = client.post("/coding-runs", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["run_id"] == crun_id
    assert r2.json()["created"] is False

    # 3. Verify coding_run_configured metadata + lease_epoch exposed via GET /runs/{id}
    r_get = client.get(f"/runs/{crun_id}")
    assert r_get.status_code == 200
    assert r_get.json()["lease_epoch"] == 0
    r_ev = client.get(f"/runs/{crun_id}/events")
    assert any(e["event_type"] == "coding_run_configured" for e in r_ev.json()["events"])

