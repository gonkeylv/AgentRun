"""M3 tests: multi-worker lease scheduling, expired-lease takeover, and persistent hard budgets."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agentrun.models import ExecutionPlan, RunStatus, SandboxLimits, StepSpec, ToolCall
from agentrun.planner import ReplayPlanner
from agentrun.runner import DurableRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"


def _spawn_worker_process(
    *,
    data_dir: Path,
    worker_id: str,
    lease_seconds: float = 15.0,
    fault_point: str | None = None,
    fault_step: str | None = None,
    max_runs: int | None = None,
) -> subprocess.Popen[str]:
    cmd = [
        sys.executable,
        "-m",
        "agentrun.cli",
        "worker",
        "--data-dir",
        str(data_dir),
        "--worker-id",
        worker_id,
        "--lease-seconds",
        str(lease_seconds),
        "--poll-interval",
        "0.1",
        "--until-idle",
        "--mode",
        "replay",
        "--plan",
        str(SAMPLE_PLAN),
    ]
    if fault_point:
        cmd.extend(["--fault-point", fault_point])
    if fault_step:
        cmd.extend(["--fault-step", fault_step])
    if max_runs is not None:
        cmd.extend(["--max-runs", str(max_runs)])
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_multi_worker_processes_consume_queue_with_zero_duplicates(tmp_path: Path) -> None:
    data_dir = tmp_path / "pool_data"
    out_root = tmp_path / "pool_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    run_ids: list[str] = []
    for idx in range(6):
        rec, created = store.submit_run(
            goal=f"Batch task {idx}",
            input_file=SAMPLE_CSV,
            output_dir=out_root / f"run_{idx}",
            work_root=data_dir / "workspaces",
            request_key=f"batch-key-{idx}",
        )
        assert created is True
        run_ids.append(rec.run_id)

    w1 = _spawn_worker_process(data_dir=data_dir, worker_id="worker-a")
    w2 = _spawn_worker_process(data_dir=data_dir, worker_id="worker-b")

    out1, err1 = w1.communicate(timeout=120)
    out2, err2 = w2.communicate(timeout=120)
    assert w1.returncode == 0, err1
    assert w2.returncode == 0, err2

    s1 = json.loads(out1)
    s2 = json.loads(out2)
    assert s1["completed_runs"] + s2["completed_runs"] == 6
    assert s1["completed_runs"] >= 1
    assert s2["completed_runs"] >= 1
    assert set(s1["run_ids"]).isdisjoint(set(s2["run_ids"]))

    for rid in run_ids:
        rec = store.get_run(rid)
        assert rec is not None and rec.status == RunStatus.SUCCEEDED
        assert rec.lease_owner is None
        pub_events = [e for e in store.list_events(rid) if e.event_type == "artifacts_published"]
        assert len(pub_events) == 1
        assert [s.attempt_count for s in store.list_steps(rid)] == [1, 1, 1]
        assert (Path(rec.output_dir) / "summary.md").is_file()

    assert DockerSandbox().list_managed_containers() == []


def test_expired_lease_takeover_by_second_worker_after_real_crash(tmp_path: Path) -> None:
    data_dir = tmp_path / "takeover_data"
    out_dir = tmp_path / "takeover_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    rec, _ = store.submit_run(
        goal="Lease takeover test",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="lease-takeover-1",
    )

    # Worker 1 claims with short 2s lease and crashes right after committing step 1
    w1 = _spawn_worker_process(
        data_dir=data_dir,
        worker_id="worker-crashed",
        lease_seconds=2.0,
        fault_point="after_step_commit_before_next_step",
        fault_step="step_1_inspect",
        max_runs=1,
    )
    _, _ = w1.communicate(timeout=60)
    assert w1.returncode == 137

    mid = store.get_run(rec.run_id)
    assert mid is not None
    assert mid.status == RunStatus.RUNNING
    assert mid.lease_owner == "worker-crashed"

    # Worker 2 waits for the 2s lease to expire, reclaims it, and finishes steps 2 & 3
    w2 = _spawn_worker_process(
        data_dir=data_dir,
        worker_id="worker-rescuer",
        lease_seconds=15.0,
    )
    out2, err2 = w2.communicate(timeout=60)
    assert w2.returncode == 0, err2
    summary2 = json.loads(out2)
    assert summary2["run_ids"] == [rec.run_id]

    final = store.get_run(rec.run_id)
    assert final is not None and final.status == RunStatus.SUCCEEDED

    reclaim_events = [e for e in store.list_events(rec.run_id) if e.event_type == "lease_reclaimed"]
    assert len(reclaim_events) == 1
    assert reclaim_events[0].payload["previous_owner"] == "worker-crashed"
    assert reclaim_events[0].payload["worker_id"] == "worker-rescuer"

    assert [s.attempt_count for s in store.list_steps(rec.run_id)] == [1, 1, 1]
    assert (out_dir / "summary.md").is_file()
    assert DockerSandbox().list_managed_containers(run_id=rec.run_id) == []


def test_hard_budget_max_calls_stops_cleanly_and_persists_across_crash(tmp_path: Path) -> None:
    data_dir = tmp_path / "budget_calls_data"
    out_dir = tmp_path / "budget_calls_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    rec, _ = store.submit_run(
        goal="Max calls budget test",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="budget-calls-1",
        max_calls=2,
    )

    # Subprocess 1 completes step 1 (used_calls=1) then dies abruptly via os._exit(137)
    p1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentrun.cli",
            "resume",
            "--data-dir",
            str(data_dir),
            "--run-id",
            rec.run_id,
            "--mode",
            "replay",
            "--plan",
            str(SAMPLE_PLAN),
            "--fault-point",
            "after_step_commit_before_next_step",
            "--fault-step",
            "step_1_inspect",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert p1.returncode == 137
    budget_mid = store.get_budget(rec.run_id)
    assert budget_mid is not None and budget_mid.used_calls == 1

    # Subprocess 2 resumes: skips step 1, runs step 2 (used_calls=2), hits limit on step 3
    p2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentrun.cli",
            "resume",
            "--data-dir",
            str(data_dir),
            "--run-id",
            rec.run_id,
            "--mode",
            "replay",
            "--plan",
            str(SAMPLE_PLAN),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert p2.returncode == 1
    res_json = json.loads(p2.stdout)
    assert res_json["status"] == RunStatus.BUDGET_EXCEEDED.value

    budget_final = store.get_budget(rec.run_id)
    assert budget_final is not None and budget_final.used_calls == 2

    # Committed intermediate artifacts & HANDOFF.md preserved; final summary.md not published
    assert (out_dir / "partial" / "checks.json").is_file()
    assert (out_dir / "partial" / "report.json").is_file()
    assert not (out_dir / "summary.md").exists()
    handoff = (out_dir / "HANDOFF.md").read_text(encoding="utf-8")
    assert "MAX_CALLS_EXCEEDED" in handoff
    assert "step_3_summarize" in handoff

    # Re-executing does not launch any new container or reset budget
    runner = DurableRunner(
        store=store,
        sandbox=DockerSandbox(),
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=data_dir / "workspaces",
    )
    again = runner.execute_run(rec.run_id)
    assert again.status == RunStatus.BUDGET_EXCEEDED
    assert store.get_budget(rec.run_id).used_calls == 2  # type: ignore[union-attr]
    assert DockerSandbox().list_managed_containers(run_id=rec.run_id) == []


def test_hard_budget_max_tokens_stop_loss(tmp_path: Path) -> None:
    data_dir = tmp_path / "budget_tok_data"
    out_dir = tmp_path / "budget_tok_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    runner = DurableRunner(
        store=store,
        sandbox=DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0)),
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=data_dir / "workspaces",
        step_token_cost=100,
    )
    run_id, _ = runner.submit(
        input_csv=SAMPLE_CSV,
        goal="Token budget stop-loss test",
        output_dir=out_dir,
        request_key="budget-tok-1",
        max_calls=10,
        max_tokens=150,
    )
    res = runner.execute_run(run_id)
    assert res.status == RunStatus.BUDGET_EXCEEDED
    assert "MAX_TOKENS_EXCEEDED" in (res.error or "")

    budget = store.get_budget(run_id)
    assert budget is not None
    assert budget.used_tokens == 100
    assert (out_dir / "partial" / "checks.json").is_file()
    assert (out_dir / "HANDOFF.md").is_file()
    assert DockerSandbox().list_managed_containers(run_id=run_id) == []


def test_hard_budget_deadline_kills_running_container_with_zero_leaks(tmp_path: Path) -> None:
    data_dir = tmp_path / "budget_dl_data"
    out_dir = tmp_path / "budget_dl_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    slow_plan = ExecutionPlan(
        planner_name="slow-test",
        model_name="slow-v1",
        goal="Sleep beyond deadline",
        steps=[
            StepSpec(
                step_id="step_sleep",
                description="Sleep 30 seconds",
                tool_call=ToolCall(
                    call_id="call_sleep",
                    tool_name="run_python",
                    arguments={"code": "import time; time.sleep(30)"},
                ),
                expected_artifacts=["never.json"],
            )
        ],
    )
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=30.0))
    runner = DurableRunner(
        store=store,
        sandbox=sandbox,
        planner=ReplayPlanner(plan=slow_plan),
        work_root=data_dir / "workspaces",
    )
    run_id, _ = runner.submit(
        input_csv=SAMPLE_CSV,
        goal="Deadline stop-loss test",
        output_dir=out_dir,
        request_key="budget-dl-1",
        deadline_seconds=2.5,
    )
    res = runner.execute_run(run_id)
    assert res.status == RunStatus.BUDGET_EXCEEDED
    assert "DEADLINE_EXCEEDED" in (res.error or "")
    assert (out_dir / "HANDOFF.md").is_file()
    assert sandbox.list_managed_containers(run_id=run_id) == []
