"""End-to-end execution runner with isolated staging and atomic artifact publication."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from agentrun.models import (
    ArtifactRecord,
    RunResult,
    RunStatus,
    SandboxLimits,
    StepExecutionRecord,
    StepStatus,
)
from agentrun.planner import Planner
from agentrun.sandbox import SandboxExecutor
from agentrun.tools import ToolRegistry
from agentrun.transcript import Transcript
from agentrun.verifier import ArtifactVerifier


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_csv_preview(input_csv: Path, max_lines: int = 5) -> str:
    lines: list[str] = []
    with input_csv.open("r", encoding="utf-8", errors="replace") as f:
        for _ in range(max_lines):
            line = f.readline()
            if not line:
                break
            lines.append(line.rstrip("\r\n"))
    return "\n".join(lines)


class AgentRunner:
    """Executes an AgentRun task end-to-end with sandbox isolation and verified atomic publish."""

    def __init__(
        self,
        *,
        sandbox: SandboxExecutor,
        planner: Planner,
        verifier: ArtifactVerifier | None = None,
        limits: SandboxLimits | None = None,
    ) -> None:
        self.sandbox = sandbox
        self.planner = planner
        self.tools = ToolRegistry(sandbox)
        self.verifier = verifier or ArtifactVerifier()
        self.limits = limits or SandboxLimits()

    def _publish_atomically(
        self,
        *,
        run_id: str,
        work_dir: Path,
        output_dir: Path,
        artifact_names: tuple[str, ...],
        transcript: Transcript,
    ) -> list[ArtifactRecord]:
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        publish_tmp = output_dir.parent / f".{output_dir.name}.staging-{run_id}"
        if publish_tmp.exists():
            shutil.rmtree(publish_tmp, ignore_errors=True)
        publish_tmp.mkdir(parents=True, exist_ok=True)

        records: list[ArtifactRecord] = []
        try:
            for name in artifact_names:
                src = work_dir / name
                dst = publish_tmp / name
                shutil.copy2(src, dst)

            (publish_tmp / "transcript.jsonl").write_text(
                transcript.to_jsonl(), encoding="utf-8"
            )

            if not output_dir.exists():
                os.replace(publish_tmp, output_dir)
            else:
                output_dir.mkdir(parents=True, exist_ok=True)
                for item in publish_tmp.iterdir():
                    os.replace(item, output_dir / item.name)
                publish_tmp.rmdir()

            for name in artifact_names:
                final_path = output_dir / name
                records.append(
                    ArtifactRecord(
                        name=name,
                        path=str(final_path),
                        sha256=_sha256_file(final_path),
                        size_bytes=final_path.stat().st_size,
                    )
                )
        finally:
            if publish_tmp.exists():
                shutil.rmtree(publish_tmp, ignore_errors=True)

        return records

    def run(
        self,
        *,
        input_csv: Path,
        goal: str,
        output_dir: Path,
        run_id: str | None = None,
    ) -> RunResult:
        started = time.monotonic()
        run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        input_csv = Path(input_csv).resolve()
        output_dir = Path(output_dir).resolve()

        if not input_csv.is_file():
            return RunResult(
                run_id=run_id,
                status=RunStatus.FAILED,
                goal=goal,
                input_file=str(input_csv),
                duration_ms=int((time.monotonic() - started) * 1000),
                error=f"Input CSV does not exist: {input_csv}",
            )

        transcript = Transcript()
        transcript.append_message("user", f"Goal: {goal}\nInput: {input_csv.name}")

        # Stage only the single target input file inside an isolated temp root
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        stage_root = Path(tempfile.mkdtemp(prefix=f".agentrun-{run_id}-", dir=output_dir.parent))
        input_stage = stage_root / "input"
        work_dir = stage_root / "work"
        input_stage.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        try:
            shutil.copy2(input_csv, input_stage / input_csv.name)
            csv_preview = _read_csv_preview(input_csv)

            try:
                plan = self.planner.create_plan(
                    goal=goal,
                    input_filename=input_csv.name,
                    csv_preview=csv_preview,
                    available_tools=self.tools.describe_tools(),
                )
            except Exception as exc:
                return RunResult(
                    run_id=run_id,
                    status=RunStatus.FAILED,
                    goal=goal,
                    input_file=str(input_csv),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=f"Planning failed: {exc}",
                )

            step_records: list[StepExecutionRecord] = []
            for step in plan.steps:
                transcript.append_tool_call(step.tool_call, content=step.description)
                tool_res = self.tools.execute(
                    step.tool_call,
                    input_dir=input_stage,
                    work_dir=work_dir,
                    run_id=run_id,
                    step_id=step.step_id,
                    limits=self.limits,
                )
                transcript.append_tool_result(tool_res)

                produced = [
                    name for name in step.expected_artifacts if (work_dir / name).is_file()
                ]
                step_ok = tool_res.ok and len(produced) == len(step.expected_artifacts)
                step_records.append(
                    StepExecutionRecord(
                        step_id=step.step_id,
                        status=StepStatus.SUCCEEDED if step_ok else StepStatus.FAILED,
                        tool_call=step.tool_call,
                        tool_result=tool_res,
                        produced_artifacts=produced,
                    )
                )

                if not step_ok:
                    err = tool_res.error_message or (
                        f"Step '{step.step_id}' did not produce expected artifacts: "
                        f"{step.expected_artifacts}"
                    )
                    return RunResult(
                        run_id=run_id,
                        status=RunStatus.FAILED,
                        goal=goal,
                        input_file=str(input_csv),
                        plan=plan,
                        steps=step_records,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=err,
                    )

            verification = self.verifier.verify(input_csv=input_csv, work_dir=work_dir)
            if not verification.passed:
                return RunResult(
                    run_id=run_id,
                    status=RunStatus.FAILED,
                    goal=goal,
                    input_file=str(input_csv),
                    plan=plan,
                    steps=step_records,
                    verification=verification,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error="Host verification failed: " + "; ".join(verification.errors),
                )

            artifacts = self._publish_atomically(
                run_id=run_id,
                work_dir=work_dir,
                output_dir=output_dir,
                artifact_names=self.verifier.REQUIRED_ARTIFACTS,
                transcript=transcript,
            )

            result = RunResult(
                run_id=run_id,
                status=RunStatus.SUCCEEDED,
                goal=goal,
                input_file=str(input_csv),
                plan=plan,
                steps=step_records,
                verification=verification,
                artifacts=artifacts,
                output_dir=str(output_dir),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            (output_dir / "run_result.json").write_text(
                result.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
            return result
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)
