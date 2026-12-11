"""Unit tests for core AgentRun components (no Docker required)."""

from __future__ import annotations

import json
from pathlib import Path

from agentrun.models import SandboxExecResult, SandboxLimits, ToolCall
from agentrun.planner import _extract_json_object
from agentrun.sandbox import SandboxExecutor, truncate_utf8
from agentrun.tools import ToolRegistry
from agentrun.transcript import Transcript
from agentrun.verifier import ArtifactVerifier


class _FakeSandbox(SandboxExecutor):
    def run_python(
        self,
        *,
        code: str,
        input_dir: Path,
        work_dir: Path,
        run_id: str,
        step_id: str,
        env: dict[str, str] | None = None,
        limits: SandboxLimits | None = None,
    ) -> SandboxExecResult:
        return SandboxExecResult(exit_code=0, stdout="ok", container_name="fake-1")


def test_truncate_utf8_respects_byte_budget_for_multibyte_text() -> None:
    text = "中文测试数据-" * 200
    clipped, truncated = truncate_utf8(text, 256)
    assert truncated is True
    assert len(clipped.encode("utf-8")) <= 256
    assert "truncated to 256 bytes" in clipped


def test_transcript_heals_dangling_tool_calls() -> None:
    tx = Transcript()
    tx.append_message("user", "Run analysis")
    tx.append_tool_call(ToolCall(call_id="c1", tool_name="inspect_csv", arguments={}))
    assert [c.call_id for c in tx.find_dangling_tool_calls()] == ["c1"]

    healed = tx.heal_dangling_tool_calls()
    assert len(healed) == 1
    assert healed[0].call_id == "c1"
    assert healed[0].ok is False
    assert healed[0].error_code == "INTERRUPTED_TOOL_CALL"
    assert tx.find_dangling_tool_calls() == []

    restored = Transcript.from_jsonl(tx.to_jsonl())
    assert len(restored.entries) == len(tx.entries)
    assert restored.find_dangling_tool_calls() == []


def test_tool_registry_allowlist_and_path_traversal_never_throw(tmp_path: Path) -> None:
    registry = ToolRegistry(_FakeSandbox())

    res_unknown = registry.execute(
        ToolCall(call_id="c1", tool_name="rm_rf_host", arguments={}),
        input_dir=tmp_path,
        work_dir=tmp_path,
        run_id="r1",
        step_id="s1",
    )
    assert res_unknown.ok is False
    assert res_unknown.error_code == "TOOL_NOT_ALLOWED"

    res_traversal = registry.execute(
        ToolCall(
            call_id="c2",
            tool_name="inspect_csv",
            arguments={"input_file": "../../etc/passwd", "output_file": "checks.json"},
        ),
        input_dir=tmp_path,
        work_dir=tmp_path,
        run_id="r1",
        step_id="s2",
    )
    assert res_traversal.ok is False
    assert res_traversal.error_code == "INVALID_ARGUMENTS"


def test_verifier_detects_tampered_metrics(tmp_path: Path) -> None:
    csv_path = tmp_path / "mini.csv"
    csv_path.write_text(
        "order_id,region,amount\n"
        "O1,North,100.00\n"
        "O2,South,200.00\n",
        encoding="utf-8",
    )
    work = tmp_path / "work"
    work.mkdir()

    (work / "checks.json").write_text(
        json.dumps(
            {
                "input_file": "mini.csv",
                "row_count": 2,
                "columns": ["order_id", "region", "amount"],
                "unique_id_count": 2,
                "duplicate_id_count": 0,
                "duplicate_ids": [],
                "missing_value_counts": {"order_id": 0, "region": 0, "amount": 0},
                "schema_valid": True,
            }
        ),
        encoding="utf-8",
    )
    # Tampered total_amount: 999.00 instead of 300.00
    (work / "report.json").write_text(
        json.dumps(
            {
                "input_file": "mini.csv",
                "id_column": "order_id",
                "group_by": "region",
                "amount_column": "amount",
                "anomaly_threshold": 5000.0,
                "raw_row_count": 2,
                "deduplicated_row_count": 2,
                "duplicate_rows_removed": 0,
                "invalid_amount_rows": 0,
                "negative_amount_rows": 0,
                "valid_row_count": 2,
                "total_amount": 999.00,
                "avg_amount": 499.50,
                "groups": {
                    "North": {"count": 1, "total_amount": 100.0},
                    "South": {"count": 1, "total_amount": 200.0},
                },
                "anomalies": [],
            }
        ),
        encoding="utf-8",
    )
    (work / "summary.md").write_text(
        "# Report\n\n## Data Quality\n\nTotal: 999.00\n\n## Anomalies\n- None\n",
        encoding="utf-8",
    )

    ver = ArtifactVerifier().verify(input_csv=csv_path, work_dir=work)
    assert ver.passed is False
    assert any("total_amount mismatch" in err for err in ver.errors)


def test_extract_json_object_handles_fenced_blocks() -> None:
    raw = 'Here is the plan:\n```json\n{"steps": []}\n```\nDone.'
    assert _extract_json_object(raw) == {"steps": []}
