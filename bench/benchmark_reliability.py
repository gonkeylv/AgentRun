"""Automated M4 reliability matrix benchmark: fault recovery, takeover, idempotency, budgets."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentrun.models import RunStatus, SandboxLimits
from agentrun.planner import ReplayPlanner
from agentrun.runner import DurableRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"
ARTIFACTS = ("checks.json", "report.json", "summary.md")


def _artifact_bytes(out_dir: Path) -> dict[str, bytes]:
    return {name: (out_dir / name).read_bytes() for name in ARTIFACTS}


def _resume_cli(
    data_dir: Path,
    run_id: str,
    *,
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


def run_reliability_matrix(base_dir: Path) -> dict[str, Any]:
    # 1. Baseline
    b_data = base_dir / "baseline_data"
    b_out = base_dir / "baseline_out"
    b_store = SQLiteStore(b_data / "agentrun.db")
    b_runner = DurableRunner(
        store=b_store,
        sandbox=DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0)),
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=b_data / "workspaces",
    )
    b_id, _ = b_runner.submit(
        input_csv=SAMPLE_CSV, goal="Baseline", output_dir=b_out, request_key="rel-baseline"
    )
    b_res = b_runner.execute_run(b_id)
    assert b_res.status == RunStatus.SUCCEEDED
    baseline = _artifact_bytes(b_out)

    # 2. Four real-process fault injection scenarios (os._exit(137))
    scenarios = [
        ("tool_call_before_result", "after_tool_call_before_tool_result", "step_2_analyze"),
        ("staged_before_step_commit", "after_step_artifact_staged_before_commit", "step_2_analyze"),
        ("after_step_commit", "after_step_commit_before_next_step", "step_1_inspect"),
        ("after_publish_before_run_commit", "after_final_publish_before_run_commit", None),
    ]
    fault_results: list[dict[str, Any]] = []
    for name, point, step in scenarios:
        d_dir = base_dir / f"f_{name}_data"
        o_dir = base_dir / f"f_{name}_out"
        st = SQLiteStore(d_dir / "agentrun.db")
        rec, _ = st.submit_run(
            goal=f"Fault {name}",
            input_file=SAMPLE_CSV,
            output_dir=o_dir,
            work_root=d_dir / "workspaces",
            request_key=f"rel-{name}",
        )
        t0 = time.monotonic()
        p_crash = _resume_cli(d_dir, rec.run_id, fault_point=point, fault_step=step)
        p_rec = _resume_cli(d_dir, rec.run_id)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        tx = st.load_transcript(rec.run_id)
        events = st.list_events(rec.run_id)
        steps_map = {s.step_id: s.attempt_count for s in st.list_steps(rec.run_id)}
        fault_results.append(
            {
                "scenario": name,
                "fault_point": point,
                "target_step": step,
                "crash_exit_code": p_crash.returncode,
                "recovery_exit_code": p_rec.returncode,
                "recovered_succeeded": p_rec.returncode == 0
                and st.get_run(rec.run_id).status == RunStatus.SUCCEEDED,  # type: ignore[union-attr]
                "byte_exact_match": _artifact_bytes(o_dir) == baseline,
                "dangling_calls_after_recovery": len(tx.find_dangling_tool_calls()),
                "healed_tool_calls": sum(1 for e in events if e.event_type == "tool_call_healed"),
                "checkpoint_skips": sum(
                    1 for e in events if e.event_type == "step_skipped_checkpoint"
                ),
                "step_attempts": steps_map,
                "elapsed_ms": elapsed_ms,
                "leaked_containers": len(
                    DockerSandbox().list_managed_containers(run_id=rec.run_id)
                ),
            }
        )

    # 3. Concurrent idempotent submission (16 parallel threads, same request_key)
    idem_dir = base_dir / "idem_data"
    idem_out = base_dir / "idem_out"
    db_path = idem_dir / "agentrun.db"
    SQLiteStore(db_path)

    def _submit(_: int) -> tuple[str, bool]:
        s = SQLiteStore(db_path)
        r, created = s.submit_run(
            goal="Concurrent idempotency",
            input_file=SAMPLE_CSV,
            output_dir=idem_out,
            work_root=idem_dir / "workspaces",
            request_key="rel-concurrent-key",
        )
        return r.run_id, created

    with ThreadPoolExecutor(max_workers=16) as pool:
        subs = list(pool.map(_submit, range(16)))
    idem_summary = {
        "concurrent_callers": 16,
        "distinct_run_ids": len({rid for rid, _ in subs}),
        "created_true_count": sum(1 for _, c in subs if c),
        "deduplicated_count": sum(1 for _, c in subs if not c),
    }

    return {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "fault_recovery_matrix": fault_results,
        "idempotency_concurrency": idem_summary,
        "total_leaked_containers": len(DockerSandbox().list_managed_containers()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AgentRun M4 reliability matrix.")
    parser.add_argument("--output-json", default=None)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="agentrun-rel-") as td:
        report = run_reliability_matrix(Path(td))

    encoded = json.dumps(report, indent=2)
    if args.output_json:
        Path(args.output_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output_json).write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
