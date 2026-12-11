"""Host-side allowlisted tool registry with schema validation and Never-Throw error wrapping."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from agentrun.models import SandboxLimits, ToolCall, ToolResult
from agentrun.sandbox import SandboxExecutor, truncate_utf8

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _check_safe_filename(value: str) -> str:
    if not _SAFE_FILENAME_RE.match(value) or ".." in value:
        raise ValueError(
            f"Unsafe filename '{value}': must be a flat basename matching [A-Za-z0-9._-]."
        )
    return value


class InspectCsvArgs(BaseModel):
    input_file: str
    id_column: str = "order_id"
    required_columns: list[str] = Field(default_factory=list)
    output_file: str = "checks.json"

    @field_validator("input_file", "output_file")
    @classmethod
    def _validate_files(cls, v: str) -> str:
        return _check_safe_filename(v)


class AnalyzeCsvArgs(BaseModel):
    input_file: str
    id_column: str = "order_id"
    group_by: str = "region"
    amount_column: str = "amount"
    anomaly_threshold: float = Field(default=5000.0, gt=0)
    output_file: str = "report.json"

    @field_validator("input_file", "output_file")
    @classmethod
    def _validate_files(cls, v: str) -> str:
        return _check_safe_filename(v)


class GenerateSummaryArgs(BaseModel):
    checks_file: str = "checks.json"
    report_file: str = "report.json"
    title: str = "Data Analysis Report"
    output_file: str = "summary.md"

    @field_validator("checks_file", "report_file", "output_file")
    @classmethod
    def _validate_files(cls, v: str) -> str:
        return _check_safe_filename(v)


class RunPythonArgs(BaseModel):
    code: str = Field(min_length=1, max_length=32768)
    description: str = ""


_INSPECT_CSV_SCRIPT = r"""
import csv, json, os
from pathlib import Path

cfg = json.loads(os.environ["AGENTRUN_TOOL_ARGS"])
in_path = Path("/workspace/input") / cfg["input_file"]
out_path = Path("/workspace/work") / cfg["output_file"]

with in_path.open("r", encoding="utf-8", newline="") as f:
    reader = csv.DictReader(f)
    columns = list(reader.fieldnames or [])
    rows = list(reader)

required = cfg.get("required_columns") or []
missing_required = [c for c in required if c not in columns]
id_col = cfg["id_column"]

seen = set()
dup_ids = []
dup_count = 0
missing_counts = {c: 0 for c in columns}

for row in rows:
    for c in columns:
        if (row.get(c) or "").strip() == "":
            missing_counts[c] += 1
    if id_col in columns:
        key = (row.get(id_col) or "").strip()
        if key:
            if key in seen:
                dup_count += 1
                if key not in dup_ids:
                    dup_ids.append(key)
            else:
                seen.add(key)

result = {
    "input_file": cfg["input_file"],
    "row_count": len(rows),
    "columns": columns,
    "required_columns_present": len(missing_required) == 0,
    "missing_required_columns": missing_required,
    "id_column": id_col,
    "unique_id_count": len(seen),
    "duplicate_id_count": dup_count,
    "duplicate_ids": sorted(dup_ids),
    "missing_value_counts": missing_counts,
    "schema_valid": len(missing_required) == 0 and len(columns) > 0 and len(rows) > 0,
}

out_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps({
    "written": str(out_path.name),
    "row_count": len(rows),
    "duplicate_id_count": dup_count,
}))
"""


_ANALYZE_CSV_SCRIPT = r"""
import csv, json, math, os
from collections import defaultdict
from pathlib import Path

cfg = json.loads(os.environ["AGENTRUN_TOOL_ARGS"])
in_path = Path("/workspace/input") / cfg["input_file"]
out_path = Path("/workspace/work") / cfg["output_file"]

id_col = cfg["id_column"]
group_col = cfg["group_by"]
amount_col = cfg["amount_column"]
threshold = float(cfg["anomaly_threshold"])

with in_path.open("r", encoding="utf-8", newline="") as f:
    reader = csv.DictReader(f)
    columns = list(reader.fieldnames or [])
    rows = list(reader)

for req in (id_col, group_col, amount_col):
    if req not in columns:
        raise ValueError(f"Required column '{req}' not found in CSV columns {columns}")

seen_ids = set()
dedup_rows = []
dup_removed = 0
for row in rows:
    key = (row.get(id_col) or "").strip()
    if key and key in seen_ids:
        dup_removed += 1
        continue
    if key:
        seen_ids.add(key)
    dedup_rows.append(row)

invalid_amount_rows = 0
negative_amount_rows = 0
valid_values = []
group_values = defaultdict(list)
anomalies = []

for row in dedup_rows:
    oid = (row.get(id_col) or "").strip() or "UNKNOWN_ID"
    grp = (row.get(group_col) or "").strip() or "UNKNOWN"
    raw_amt = (row.get(amount_col) or "").strip()
    try:
        amt = float(raw_amt)
        if not math.isfinite(amt):
            raise ValueError("non-finite")
    except ValueError:
        invalid_amount_rows += 1
        continue

    if amt < 0:
        negative_amount_rows += 1
        anomalies.append({
            "id": oid,
            "type": "negative_amount",
            "amount": round(amt, 2),
            "group": grp,
        })
        continue

    valid_values.append(amt)
    group_values[grp].append(amt)
    if amt >= threshold:
        anomalies.append({
            "id": oid,
            "type": "high_value_outlier",
            "amount": round(amt, 2),
            "group": grp,
        })

groups_summary = {}
for grp in sorted(group_values.keys()):
    vals = group_values[grp]
    total = round(sum(vals), 2)
    groups_summary[grp] = {
        "count": len(vals),
        "total_amount": total,
        "avg_amount": round(total / len(vals), 2),
        "min_amount": round(min(vals), 2),
        "max_amount": round(max(vals), 2),
    }

total_amount = round(sum(valid_values), 2) if valid_values else 0.0
avg_amount = round(total_amount / len(valid_values), 2) if valid_values else 0.0

report = {
    "input_file": cfg["input_file"],
    "id_column": id_col,
    "group_by": group_col,
    "amount_column": amount_col,
    "anomaly_threshold": threshold,
    "raw_row_count": len(rows),
    "deduplicated_row_count": len(dedup_rows),
    "duplicate_rows_removed": dup_removed,
    "invalid_amount_rows": invalid_amount_rows,
    "negative_amount_rows": negative_amount_rows,
    "valid_row_count": len(valid_values),
    "total_amount": total_amount,
    "avg_amount": avg_amount,
    "groups": groups_summary,
    "anomalies": anomalies,
}

out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps({
    "written": str(out_path.name),
    "valid_row_count": len(valid_values),
    "total_amount": total_amount,
}))
"""


_GENERATE_SUMMARY_SCRIPT = r"""
import json, os
from pathlib import Path

cfg = json.loads(os.environ["AGENTRUN_TOOL_ARGS"])
checks = json.loads((Path("/workspace/work") / cfg["checks_file"]).read_text(encoding="utf-8"))
report = json.loads((Path("/workspace/work") / cfg["report_file"]).read_text(encoding="utf-8"))
out_path = Path("/workspace/work") / cfg["output_file"]

lines = [
    f"# {cfg['title']}",
    "",
    f"- **Input File**: `{report['input_file']}`",
    f"- **Raw Rows**: {checks['row_count']}",
    f"- **Valid Rows Analyzed**: {report['valid_row_count']}",
    f"- **Total Amount**: {report['total_amount']:.2f}",
    f"- **Average Amount**: {report['avg_amount']:.2f}",
    "",
    "## Data Quality",
    "",
    f"- Schema valid: `{checks['schema_valid']}`",
    (
        f"- Duplicate IDs removed: {report['duplicate_rows_removed']} "
        f"({', '.join(checks['duplicate_ids']) or 'none'})"
    ),
    f"- Invalid/missing amount rows excluded: {report['invalid_amount_rows']}",
    f"- Negative amount rows flagged & excluded: {report['negative_amount_rows']}",
    "",
    f"## Breakdown by `{report['group_by']}`",
    "",
    f"| {report['group_by']} | Count | Total Amount | Avg Amount | Min | Max |",
    "| --- | ---: | ---: | ---: | ---: | ---: |",
]

for grp, stats in report["groups"].items():
    lines.append(
        f"| {grp} | {stats['count']} | {stats['total_amount']:.2f} | "
        f"{stats['avg_amount']:.2f} | {stats['min_amount']:.2f} | {stats['max_amount']:.2f} |"
    )

lines.extend(["", "## Anomalies", ""])
if report["anomalies"]:
    for item in report["anomalies"]:
        lines.append(
            f"- `{item['id']}` ({item['group']}): **{item['type']}** = {item['amount']:.2f}"
        )
else:
    lines.append("- None detected.")

content = "\n".join(lines) + "\n"
out_path.write_text(content, encoding="utf-8")
print(json.dumps({"written": str(out_path.name), "bytes": len(content.encode("utf-8"))}))
"""


class ToolRegistry:
    """Host-controlled allowlist of tools executed strictly inside the sandbox."""

    _SCHEMAS: dict[str, tuple[type[BaseModel], str]] = {
        "inspect_csv": (
            InspectCsvArgs,
            "Inspect a CSV in /workspace/input and write schema/quality checks JSON.",
        ),
        "analyze_csv": (
            AnalyzeCsvArgs,
            "Clean duplicates/invalid rows, detect anomalies, and write grouped report JSON.",
        ),
        "generate_summary": (
            GenerateSummaryArgs,
            "Read checks and report JSON from /workspace/work and write a Markdown summary.",
        ),
        "run_python": (
            RunPythonArgs,
            "Run a bounded Python 3.12 snippet inside the isolated Docker sandbox.",
        ),
    }

    def __init__(self, sandbox: SandboxExecutor) -> None:
        self.sandbox = sandbox

    def describe_tools(self) -> list[dict[str, Any]]:
        """Return JSON-serializable tool definitions for LLM planners."""
        specs = []
        for name, (model_cls, desc) in self._SCHEMAS.items():
            specs.append(
                {
                    "name": name,
                    "description": desc,
                    "parameters": model_cls.model_json_schema(),
                }
            )
        return specs

    def is_allowed(self, tool_name: str) -> bool:
        return tool_name in self._SCHEMAS

    def execute(
        self,
        tool_call: ToolCall,
        *,
        input_dir: Path,
        work_dir: Path,
        run_id: str,
        step_id: str,
        limits: SandboxLimits | None = None,
    ) -> ToolResult:
        """Validate and run a tool call inside the sandbox. Never raises."""
        if tool_call.tool_name not in self._SCHEMAS:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="TOOL_NOT_ALLOWED",
                error_message=(
                    f"Tool '{tool_call.tool_name}' is not in host allowlist: "
                    f"{sorted(self._SCHEMAS.keys())}"
                ),
            )

        schema_cls, _ = self._SCHEMAS[tool_call.tool_name]
        try:
            validated = schema_cls.model_validate(tool_call.arguments)
        except ValidationError as exc:
            msg, truncated = truncate_utf8(str(exc), 2048)
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="INVALID_ARGUMENTS",
                error_message=msg,
                truncated=truncated,
            )

        env: dict[str, str] = {}
        if tool_call.tool_name == "inspect_csv":
            code = _INSPECT_CSV_SCRIPT
            env["AGENTRUN_TOOL_ARGS"] = validated.model_dump_json()
        elif tool_call.tool_name == "analyze_csv":
            code = _ANALYZE_CSV_SCRIPT
            env["AGENTRUN_TOOL_ARGS"] = validated.model_dump_json()
        elif tool_call.tool_name == "generate_summary":
            code = _GENERATE_SUMMARY_SCRIPT
            env["AGENTRUN_TOOL_ARGS"] = validated.model_dump_json()
        else:
            assert isinstance(validated, RunPythonArgs)
            code = validated.code

        try:
            exec_res = self.sandbox.run_python(
                code=code,
                input_dir=input_dir,
                work_dir=work_dir,
                run_id=run_id,
                step_id=step_id,
                env=env,
                limits=limits,
            )
        except Exception as exc:  # pragma: no cover - defensive never-throw guard
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="SANDBOX_INTERNAL_ERROR",
                error_message=f"Unexpected sandbox error: {exc}",
            )

        if exec_res.timed_out:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                exit_code=None,
                output=exec_res.stdout,
                error_code="SANDBOX_TIMEOUT",
                error_message=f"Sandbox execution timed out ({exec_res.duration_ms} ms).",
                truncated=exec_res.truncated,
                duration_ms=exec_res.duration_ms,
                container_name=exec_res.container_name,
            )

        if exec_res.oom_killed or exec_res.exit_code == 137:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                exit_code=exec_res.exit_code,
                output=exec_res.stdout,
                error_code="SANDBOX_OOM",
                error_message=(
                    exec_res.stderr.strip()
                    or "Sandbox process terminated due to memory limit (OOM)."
                ),
                truncated=exec_res.truncated,
                duration_ms=exec_res.duration_ms,
                container_name=exec_res.container_name,
            )

        if exec_res.exit_code != 0:
            err_msg = exec_res.stderr.strip() or f"Process exited with code {exec_res.exit_code}."
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                exit_code=exec_res.exit_code,
                output=exec_res.stdout,
                error_code="SANDBOX_NONZERO_EXIT",
                error_message=err_msg,
                truncated=exec_res.truncated,
                duration_ms=exec_res.duration_ms,
                container_name=exec_res.container_name,
            )

        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=exec_res.stdout.strip(),
            truncated=exec_res.truncated,
            duration_ms=exec_res.duration_ms,
            container_name=exec_res.container_name,
        )
