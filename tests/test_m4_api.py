"""M4 tests: FastAPI control plane (idempotent submit, status/events/budget, artifact download)."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from agentrun.api import create_app
from agentrun.llm_client import LLMResponse, ScriptedToolClient
from agentrun.models import SandboxLimits, ToolCall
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

    # 4. Benchmark status serves latest 51-task SWE-bench A/B/C report
    r_bench = client.get("/benchmark-status")
    assert r_bench.status_code == 200
    assert r_bench.json()["available"] is True
    assert r_bench.json()["kind"] == "swebench_abc"


def test_auto_coding_worker_executes_dispatched_job_to_succeeded(tmp_path: Path) -> None:
    data_dir = tmp_path / "auto_data"
    repo_dir = REPO_ROOT / "examples" / "coding_paginator" / "repo"
    hidden_dir = REPO_ROOT / "examples" / "coding_paginator" / "hidden_tests"
    scripted = ScriptedToolClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="auto_edit_1",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": "    start = page * page_size",
                            "new_text": "    start = (page - 1) * page_size",
                        },
                    )
                ],
                total_tokens=120,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="auto_fin_2",
                        tool_name="finish",
                        arguments={"summary": "Fixed 1-indexed pagination offset."},
                    )
                ],
                total_tokens=60,
            ),
        ]
    )
    app = create_app(
        data_dir=data_dir,
        auto_worker=True,
        llm_client=scripted,
        poll_interval=0.1,
    )
    with TestClient(app) as client:
        h = client.get("/health").json()
        assert h["auto_worker"]["enabled"] is True

        resp = client.post(
            "/coding-runs",
            json={
                "repo_dir": str(repo_dir),
                "hidden_tests_dir": str(hidden_dir),
                "goal": "Fix pagination offset bug",
            },
            headers={"Idempotency-Key": "auto-worker-test-001"},
        )
        assert resp.status_code == 201
        run_id = resp.json()["run_id"]

        deadline = time.monotonic() + 25.0
        final_body = {}
        while time.monotonic() < deadline:
            final_body = client.get(f"/runs/{run_id}").json()
            if final_body["status"] in ("succeeded", "failed", "budget_exceeded"):
                break
            time.sleep(0.25)

        assert final_body.get("status") == "succeeded", final_body
        assert final_body["lease_epoch"] >= 1
        r_patch = client.get(f"/runs/{run_id}/artifacts/solution.patch")
        assert r_patch.status_code == 200
        assert "(page - 1) * page_size" in r_patch.text


def test_cancel_run_endpoint_bumps_fencing_epoch_and_records_event(tmp_path: Path) -> None:
    data_dir = tmp_path / "cancel_data"
    repo_dir = REPO_ROOT / "examples" / "coding_paginator" / "repo"
    app = create_app(data_dir=data_dir)
    client = TestClient(app)

    r_sub = client.post(
        "/coding-runs",
        json={"repo_dir": str(repo_dir), "goal": "Cancel me"},
        headers={"Idempotency-Key": "cancel-me-001"},
    )
    assert r_sub.status_code == 201
    run_id = r_sub.json()["run_id"]

    r_cancel = client.post(f"/runs/{run_id}/cancel")
    assert r_cancel.status_code == 200
    body = r_cancel.json()
    assert body["cancelled"] is True
    assert body["status"] == "failed"
    assert body["lease_epoch"] == 1
    assert body["reaped_containers"] == []

    # Second cancel on already-terminal run is a clean idempotent no-op
    r_again = client.post(f"/runs/{run_id}/cancel")
    assert r_again.status_code == 200
    assert r_again.json()["cancelled"] is False

    evs = [e["event_type"] for e in client.get(f"/runs/{run_id}/events").json()["events"]]
    assert "run_cancelled" in evs

    # Delete run removes SQLite rows and cleans up cleanly
    r_del = client.delete(f"/runs/{run_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert client.get(f"/runs/{run_id}").status_code == 404


def test_health_exposes_sandbox_image_and_codeatlas_url(tmp_path: Path) -> None:
    app = create_app(
        data_dir=tmp_path / "img_ca_data",
        sandbox_image="agentrun-swebench:latest",
        codeatlas_url="http://127.0.0.1:8001/",
    )
    client = TestClient(app)
    h = client.get("/health").json()
    assert h["auto_worker"]["sandbox_image"] == "agentrun-swebench:latest"
    assert h["auto_worker"]["codeatlas_url"] == "http://127.0.0.1:8001"




