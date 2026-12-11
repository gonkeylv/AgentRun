"""Host-side independent tamper-resistant artifact verifier."""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from agentrun.models import VerificationResult


def _compute_ground_truth(
    input_csv: Path,
    *,
    id_column: str,
    group_by: str,
    amount_column: str,
    anomaly_threshold: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Independently compute expected checks and report metrics directly on the host."""
    with input_csv.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        columns = list(reader.fieldnames or [])
        rows = list(reader)

    seen_ids: set[str] = set()
    dup_ids: list[str] = []
    dup_count = 0
    missing_counts = {c: 0 for c in columns}
    dedup_rows: list[dict[str, str]] = []

    for row in rows:
        for c in columns:
            if (row.get(c) or "").strip() == "":
                missing_counts[c] += 1
        key = (row.get(id_column) or "").strip()
        if key:
            if key in seen_ids:
                dup_count += 1
                if key not in dup_ids:
                    dup_ids.append(key)
                continue
            seen_ids.add(key)
        dedup_rows.append(row)

    invalid_amount_rows = 0
    negative_amount_rows = 0
    valid_values: list[float] = []
    group_values: dict[str, list[float]] = defaultdict(list)
    anomaly_count = 0

    for row in dedup_rows:
        grp = (row.get(group_by) or "").strip() or "UNKNOWN"
        raw_amt = (row.get(amount_column) or "").strip()
        try:
            amt = float(raw_amt)
            if not math.isfinite(amt):
                raise ValueError("non-finite")
        except ValueError:
            invalid_amount_rows += 1
            continue

        if amt < 0:
            negative_amount_rows += 1
            anomaly_count += 1
            continue

        valid_values.append(amt)
        group_values[grp].append(amt)
        if amt >= anomaly_threshold:
            anomaly_count += 1

    expected_groups = {
        grp: {
            "count": len(vals),
            "total_amount": round(sum(vals), 2),
        }
        for grp, vals in sorted(group_values.items())
    }

    expected_checks = {
        "row_count": len(rows),
        "columns": columns,
        "unique_id_count": len(seen_ids),
        "duplicate_id_count": dup_count,
        "duplicate_ids": sorted(dup_ids),
        "missing_value_counts": missing_counts,
    }
    expected_report = {
        "raw_row_count": len(rows),
        "deduplicated_row_count": len(dedup_rows),
        "duplicate_rows_removed": dup_count,
        "invalid_amount_rows": invalid_amount_rows,
        "negative_amount_rows": negative_amount_rows,
        "valid_row_count": len(valid_values),
        "total_amount": round(sum(valid_values), 2) if valid_values else 0.0,
        "groups": expected_groups,
        "anomaly_count": anomaly_count,
    }
    return expected_checks, expected_report


class ArtifactVerifier:
    """Verifies sandbox-produced artifacts on the host before atomic publication."""

    REQUIRED_ARTIFACTS = ("checks.json", "report.json", "summary.md")

    def verify(
        self,
        *,
        input_csv: Path,
        work_dir: Path,
        expected_artifacts: tuple[str, ...] = REQUIRED_ARTIFACTS,
    ) -> VerificationResult:
        errors: list[str] = []
        warnings: list[str] = []
        checked: list[str] = []

        for name in expected_artifacts:
            path = work_dir / name
            if not path.is_file():
                errors.append(f"Missing required artifact: {name}")
            elif path.stat().st_size == 0:
                errors.append(f"Artifact is empty: {name}")
            else:
                checked.append(name)

        if errors:
            return VerificationResult(passed=False, errors=errors, checked_artifacts=checked)

        try:
            checks = json.loads((work_dir / "checks.json").read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"checks.json is not valid JSON: {exc}")
            checks = None

        try:
            report = json.loads((work_dir / "report.json").read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"report.json is not valid JSON: {exc}")
            report = None

        try:
            summary_md = (work_dir / "summary.md").read_text(encoding="utf-8")
        except Exception as exc:
            errors.append(f"summary.md is not readable UTF-8: {exc}")
            summary_md = ""

        if errors or not isinstance(checks, dict) or not isinstance(report, dict):
            if checks is not None and not isinstance(checks, dict):
                errors.append("checks.json root must be a JSON object.")
            if report is not None and not isinstance(report, dict):
                errors.append("report.json root must be a JSON object.")
            return VerificationResult(passed=False, errors=errors, checked_artifacts=checked)

        id_col = str(report.get("id_column") or checks.get("id_column") or "order_id")
        group_by = str(report.get("group_by") or "region")
        amount_col = str(report.get("amount_column") or "amount")
        threshold = float(report.get("anomaly_threshold", 5000.0))

        exp_checks, exp_report = _compute_ground_truth(
            input_csv,
            id_column=id_col,
            group_by=group_by,
            amount_column=amount_col,
            anomaly_threshold=threshold,
        )

        # Verify checks.json against host ground truth
        for key in (
            "row_count",
            "columns",
            "unique_id_count",
            "duplicate_id_count",
            "duplicate_ids",
            "missing_value_counts",
        ):
            if checks.get(key) != exp_checks[key]:
                errors.append(
                    f"checks.json mismatch for '{key}': got {checks.get(key)!r}, "
                    f"expected {exp_checks[key]!r}"
                )

        # Verify report.json against host ground truth
        for key in (
            "raw_row_count",
            "deduplicated_row_count",
            "duplicate_rows_removed",
            "invalid_amount_rows",
            "negative_amount_rows",
            "valid_row_count",
        ):
            if report.get(key) != exp_report[key]:
                errors.append(
                    f"report.json mismatch for '{key}': got {report.get(key)!r}, "
                    f"expected {exp_report[key]!r}"
                )

        got_total = report.get("total_amount")
        if not isinstance(got_total, (int, float)) or not math.isclose(
            float(got_total), exp_report["total_amount"], abs_tol=1e-2
        ):
            errors.append(
                f"report.json total_amount mismatch: got {got_total!r}, "
                f"expected {exp_report['total_amount']!r}"
            )

        got_groups = report.get("groups")
        if not isinstance(got_groups, dict):
            errors.append("report.json 'groups' must be an object.")
        else:
            if set(got_groups.keys()) != set(exp_report["groups"].keys()):
                errors.append(
                    f"report.json group keys mismatch: got {sorted(got_groups.keys())}, "
                    f"expected {sorted(exp_report['groups'].keys())}"
                )
            else:
                for grp, exp_stats in exp_report["groups"].items():
                    got_stats = got_groups[grp]
                    if not isinstance(got_stats, dict):
                        errors.append(f"report.json group '{grp}' must be an object.")
                        continue
                    if got_stats.get("count") != exp_stats["count"]:
                        errors.append(
                            f"report.json group '{grp}' count mismatch: "
                            f"got {got_stats.get('count')}, expected {exp_stats['count']}"
                        )
                    grp_total = got_stats.get("total_amount")
                    if not isinstance(grp_total, (int, float)) or not math.isclose(
                        float(grp_total), exp_stats["total_amount"], abs_tol=1e-2
                    ):
                        errors.append(
                            f"report.json group '{grp}' total_amount mismatch: "
                            f"got {grp_total}, expected {exp_stats['total_amount']}"
                        )

        got_anomalies = report.get("anomalies")
        if not isinstance(got_anomalies, list) or len(got_anomalies) != exp_report["anomaly_count"]:
            got_desc = (
                len(got_anomalies)
                if isinstance(got_anomalies, list)
                else type(got_anomalies).__name__
            )
            errors.append(
                f"report.json anomalies count mismatch: got {got_desc}, "
                f"expected {exp_report['anomaly_count']}"
            )

        # Verify summary.md structure & numeric consistency
        if not summary_md.lstrip().startswith("# "):
            errors.append("summary.md must begin with a Markdown H1 heading.")
        for required_heading in ("## Data Quality", "## Anomalies"):
            if required_heading not in summary_md:
                errors.append(f"summary.md missing required section: '{required_heading}'.")
        expected_total_str = f"{exp_report['total_amount']:.2f}"
        if expected_total_str not in summary_md:
            errors.append(
                f"summary.md does not contain verified total amount '{expected_total_str}'."
            )

        return VerificationResult(
            passed=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            checked_artifacts=checked,
        )
