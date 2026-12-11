"""M2 tests: SQLite WAL persistence, crash recovery, self-healing, and idempotency."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agentrun.models import RunStatus, SandboxLimits, StepStatus
from agentrun.planner import ReplayPlanner
from agentrun.runner import DurableRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore
from agentrun.transcript import Transcript

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"
ARTIFACTS = ("checks.json", "report.json", "summary.md")


def _read_artifact_bytes(output_dir: Path) -> dict[str, bytes]:
    return {name: (output_dir / name).read_bytes() for name in ARTIFACTS}


def _run_cli_resume(
    *,
    data_dir: Path,
    run_id: str,
    fault_point: str | None = None,
    fault_step: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "agentrun.cli",
        "resume",
        "--data-dir",
        str(data_dir),
        "--run-id",
        run_id,
        "--mode",
        "replay",
        "--plan",
        str(SAMPLE_PLAN),
    ]
    if fault_point:
        cmd.extend(["--fault-point", fault_point])
    if fault_step:
        cmd.extend(["--fault-step", fault_step])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)


def _baseline_artifacts(tmp_path: Path) -> dict[str, bytes]:
    data_dir = tmp_path / "baseline_data"
    out_dir = tmp_path / "baseline_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    runner = DurableRunner(
        store=store,
        sandbox=DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0)),
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=data_dir / "workspaces",
    )
    run_id, created = runner.submit(
        input_csv=SAMPLE_CSV,
        goal="Baseline durable run",
        output_dir=out_dir,
        request_key="baseline-req-1",
    )
    assert created is True
    res = runner.execute_run(run_id)
    assert res.status == RunStatus.SUCCEEDED, res.error
    return _read_artifact_bytes(out_dir)


def test_sqlite_wal_mode_and_schema(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "wal_check.db")
    assert store.journal_mode() == "wal"

    run, created = store.submit_run(
        goal="Schema smoke test",
        input_file=SAMPLE_CSV,
        output_dir=tmp_path / "out",
        work_root=tmp_path / "work",
        request_key="schema-key-1",
        max_calls=15,
    )
    assert created is True
    assert run.status == RunStatus.PENDING
    budget = store.get_budget(run.run_id)
    assert budget is not None
    assert budget.max_calls == 15
    assert budget.used_calls == 0


def test_idempotent_concurrent_submission_creates_single_run(tmp_path: Path) -> None:
    data_dir = tmp_path / "idem_data"
    out_dir = tmp_path / "idem_out"
    db_path = data_dir / "agentrun.db"
    SQLiteStore(db_path)

    def _submit_worker(_: int) -> tuple[str, bool]:
        worker_store = SQLiteStore(db_path)
        rec, created = worker_store.submit_run(
            goal="Idempotent orders analysis",
            input_file=SAMPLE_CSV,
            output_dir=out_dir,
            work_root=data_dir / "workspaces",
            request_key="req-orders-shared-key",
        )
        return rec.run_id, created

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_submit_worker, range(8)))

    run_ids = {rid for rid, _ in results}
    created_flags = [flag for _, flag in results]
    assert len(run_ids) == 1
    assert created_flags.count(True) == 1
    assert created_flags.count(False) == 7

    only_run_id = next(iter(run_ids))
    store = SQLiteStore(db_path)
    assert len(store.list_runs()) == 1

    # Executing the run twice publishes once and never re-executes completed steps
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    runner = DurableRunner(
        store=store,
        sandbox=sandbox,
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=data_dir / "workspaces",
    )
    res1 = runner.execute_run(only_run_id)
    res2 = runner.execute_run(only_run_id)
    assert res1.status == RunStatus.SUCCEEDED
    assert res2.status == RunStatus.SUCCEEDED
    assert [s.attempt_count for s in store.list_steps(only_run_id)] == [1, 1, 1]
    assert sandbox.list_managed_containers(run_id=only_run_id) == []


def test_crash_after_step_artifact_staged_before_commit_recovers_identically(
    tmp_path: Path,
) -> None:
    baseline = _baseline_artifacts(tmp_path)

    data_dir = tmp_path / "fault1_data"
    out_dir = tmp_path / "fault1_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    run, _ = store.submit_run(
        goal="Fault injection 1: staged before commit",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="fault-1-key",
    )

    # Subprocess 1 crashes abruptly via os._exit(137) after step_2 stages report.json, before commit
    crashed = _run_cli_resume(
        data_dir=data_dir,
        run_id=run.run_id,
        fault_point="after_step_artifact_staged_before_commit",
        fault_step="step_2_analyze",
    )
    assert crashed.returncode == 137
    assert not out_dir.exists()

    steps_mid = {s.step_id: s for s in store.list_steps(run.run_id)}
    assert steps_mid["step_1_inspect"].status == StepStatus.SUCCEEDED
    assert steps_mid["step_2_analyze"].status == StepStatus.RUNNING
    assert (Path(run.work_dir) / "work" / "report.json").is_file()

    # Subprocess 2 resumes cleanly from SQLite WAL + persistent workspace
    recovered = _run_cli_resume(data_dir=data_dir, run_id=run.run_id)
    assert recovered.returncode == 0, recovered.stderr
    payload = json.loads(recovered.stdout)
    assert payload["status"] == "succeeded"
    assert payload["verified"] is True

    steps_final = {s.step_id: s for s in store.list_steps(run.run_id)}
    assert steps_final["step_1_inspect"].attempt_count == 1  # Checkpoint hit, NOT re-executed
    assert steps_final["step_2_analyze"].attempt_count == 2  # Retried safely
    assert steps_final["step_3_summarize"].attempt_count == 1

    events = [e.event_type for e in store.list_events(run.run_id)]
    assert "step_skipped_checkpoint" in events
    assert _read_artifact_bytes(out_dir) == baseline
    assert DockerSandbox().list_managed_containers(run_id=run.run_id) == []


def test_crash_after_step_commit_before_next_step_skips_completed_work(
    tmp_path: Path,
) -> None:
    baseline = _baseline_artifacts(tmp_path)

    data_dir = tmp_path / "fault2_data"
    out_dir = tmp_path / "fault2_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    run, _ = store.submit_run(
        goal="Fault injection 2: committed before next step",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="fault-2-key",
    )

    crashed = _run_cli_resume(
        data_dir=data_dir,
        run_id=run.run_id,
        fault_point="after_step_commit_before_next_step",
        fault_step="step_1_inspect",
    )
    assert crashed.returncode == 137

    steps_mid = store.list_steps(run.run_id)
    assert len(steps_mid) == 1
    assert steps_mid[0].step_id == "step_1_inspect"
    assert steps_mid[0].status == StepStatus.SUCCEEDED

    recovered = _run_cli_resume(data_dir=data_dir, run_id=run.run_id)
    assert recovered.returncode == 0, recovered.stderr

    steps_final = {s.step_id: s for s in store.list_steps(run.run_id)}
    assert steps_final["step_1_inspect"].attempt_count == 1
    assert steps_final["step_2_analyze"].attempt_count == 1
    assert steps_final["step_3_summarize"].attempt_count == 1
    assert _read_artifact_bytes(out_dir) == baseline
    assert DockerSandbox().list_managed_containers(run_id=run.run_id) == []


def test_crash_after_tool_call_heals_dangling_transcript_and_completes(
    tmp_path: Path,
) -> None:
    baseline = _baseline_artifacts(tmp_path)

    data_dir = tmp_path / "fault3_data"
    out_dir = tmp_path / "fault3_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    run, _ = store.submit_run(
        goal="Fault injection 3: dangling tool call self-healing",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="fault-3-key",
    )

    # Crash right after recording tool_call for step_2_analyze, before tool_result is written
    crashed = _run_cli_resume(
        data_dir=data_dir,
        run_id=run.run_id,
        fault_point="after_tool_call_before_tool_result",
        fault_step="step_2_analyze",
    )
    assert crashed.returncode == 137

    dangling_before = store.load_transcript(run.run_id).find_dangling_tool_calls()
    assert [c.call_id for c in dangling_before] == ["call_step_2"]

    recovered = _run_cli_resume(data_dir=data_dir, run_id=run.run_id)
    assert recovered.returncode == 0, recovered.stderr

    # Transcript in SQLite and published transcript.jsonl must both have 0 dangling calls
    tx_db = store.load_transcript(run.run_id)
    assert tx_db.find_dangling_tool_calls() == []
    tx_published = Transcript.from_jsonl((out_dir / "transcript.jsonl").read_text(encoding="utf-8"))
    assert tx_published.find_dangling_tool_calls() == []

    healed_events = [e for e in store.list_events(run.run_id) if e.event_type == "tool_call_healed"]
    assert len(healed_events) == 1
    assert healed_events[0].payload["tool_result"]["error_code"] == "INTERRUPTED_TOOL_CALL"

    steps_final = {s.step_id: s for s in store.list_steps(run.run_id)}
    assert steps_final["step_1_inspect"].attempt_count == 1  # Never re-executed
    assert steps_final["step_2_analyze"].attempt_count == 2  # Healed + retried
    assert steps_final["step_3_summarize"].attempt_count == 1
    assert _read_artifact_bytes(out_dir) == baseline
    assert DockerSandbox().list_managed_containers(run_id=run.run_id) == []


def test_crash_after_final_publish_before_run_commit_reuses_all_checkpoints(
    tmp_path: Path,
) -> None:
    baseline = _baseline_artifacts(tmp_path)

    data_dir = tmp_path / "fault4_data"
    out_dir = tmp_path / "fault4_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    run, _ = store.submit_run(
        goal="Fault injection 4: published before run commit",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="fault-4-key",
    )

    crashed = _run_cli_resume(
        data_dir=data_dir,
        run_id=run.run_id,
        fault_point="after_final_publish_before_run_commit",
    )
    assert crashed.returncode == 137

    run_mid = store.get_run(run.run_id)
    assert run_mid is not None and run_mid.status == RunStatus.RUNNING
    assert out_dir.is_dir()

    recovered = _run_cli_resume(data_dir=data_dir, run_id=run.run_id)
    assert recovered.returncode == 0, recovered.stderr

    run_final = store.get_run(run.run_id)
    assert run_final is not None and run_final.status == RunStatus.SUCCEEDED
    assert [s.attempt_count for s in store.list_steps(run.run_id)] == [1, 1, 1]
    skipped = [
        e for e in store.list_events(run.run_id) if e.event_type == "step_skipped_checkpoint"
    ]
    assert len(skipped) == 3
    assert _read_artifact_bytes(out_dir) == baseline
    assert DockerSandbox().list_managed_containers(run_id=run.run_id) == []
