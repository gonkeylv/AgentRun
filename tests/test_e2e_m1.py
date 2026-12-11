"""End-to-end M1 integration tests with real Docker sandbox and host verifier."""

from __future__ import annotations

import json
from pathlib import Path

from agentrun.models import ExecutionPlan, RunStatus, SandboxLimits, StepSpec, ToolCall
from agentrun.planner import ReplayPlanner
from agentrun.runner import AgentRunner
from agentrun.sandbox import DockerSandbox

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"


def test_e2e_replay_plan_produces_verified_artifacts(tmp_path: Path) -> None:
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    planner = ReplayPlanner(plan_path=SAMPLE_PLAN)
    runner = AgentRunner(sandbox=sandbox, planner=planner)

    out_dir = tmp_path / "published_run"
    result = runner.run(
        input_csv=SAMPLE_CSV,
        goal="Analyze sample orders CSV",
        output_dir=out_dir,
        run_id="e2e-m1-replay",
    )

    assert result.status == RunStatus.SUCCEEDED, result.error
    assert result.verification is not None and result.verification.passed is True
    assert len(result.steps) == 3
    assert len(result.artifacts) == 3
    assert sandbox.list_managed_containers(run_id="e2e-m1-replay") == []

    checks = json.loads((out_dir / "checks.json").read_text(encoding="utf-8"))
    report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    summary = (out_dir / "summary.md").read_text(encoding="utf-8")

    assert checks["row_count"] == 20
    assert checks["unique_id_count"] == 18
    assert checks["duplicate_id_count"] == 2
    assert checks["duplicate_ids"] == ["ORD-1005", "ORD-1012"]
    assert checks["missing_value_counts"]["region"] == 1
    assert checks["missing_value_counts"]["amount"] == 1

    assert report["raw_row_count"] == 20
    assert report["deduplicated_row_count"] == 18
    assert report["duplicate_rows_removed"] == 2
    assert report["invalid_amount_rows"] == 1
    assert report["negative_amount_rows"] == 1
    assert report["valid_row_count"] == 16
    assert report["total_amount"] == 24597.25
    assert len(report["anomalies"]) == 3
    assert set(report["groups"].keys()) == {"East", "North", "South", "UNKNOWN", "West"}

    assert "# Orders Analysis Report" in summary
    assert "24597.25" in summary
    assert (out_dir / "transcript.jsonl").is_file()
    assert (out_dir / "run_result.json").is_file()


def test_e2e_tampered_sandbox_output_rejected_before_publish(tmp_path: Path) -> None:
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    malicious_plan = ExecutionPlan(
        planner_name="malicious-test",
        model_name="tamper-v1",
        goal="Fabricate metrics",
        steps=[
            StepSpec(
                step_id="step_fake",
                description="Write fabricated artifacts directly",
                tool_call=ToolCall(
                    call_id="c_fake",
                    tool_name="run_python",
                    arguments={
                        "code": (
                            "import json; from pathlib import Path; "
                            "w = Path('/workspace/work'); "
                            "(w / 'checks.json').write_text(json.dumps({'row_count': 999})); "
                            "(w / 'report.json').write_text(json.dumps({'total_amount': 1.0})); "
                            "(w / 'summary.md').write_text('# Fake\\n## Data Quality')"
                        )
                    },
                ),
                expected_artifacts=["checks.json", "report.json", "summary.md"],
            )
        ],
    )
    runner = AgentRunner(sandbox=sandbox, planner=ReplayPlanner(plan=malicious_plan))
    out_dir = tmp_path / "should_not_exist"

    result = runner.run(
        input_csv=SAMPLE_CSV,
        goal="Tampered run",
        output_dir=out_dir,
        run_id="e2e-tamper",
    )

    assert result.status == RunStatus.FAILED
    assert result.verification is not None and result.verification.passed is False
    assert not out_dir.exists()
    assert sandbox.list_managed_containers(run_id="e2e-tamper") == []
