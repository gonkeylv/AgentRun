"""Execution runners: stateless AgentRunner (M1) and durable SQLite-backed DurableRunner (M2)."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentrun.models import (
    ArtifactRecord,
    ExecutionPlan,
    RunResult,
    RunStatus,
    SandboxLimits,
    StepExecutionRecord,
    StepStatus,
)
from agentrun.planner import Planner
from agentrun.sandbox import SandboxExecutor
from agentrun.storage import (
    BudgetRecord,
    RunRecord,
    SQLiteStore,
    compute_file_sha256,
    compute_step_input_hash,
)
from agentrun.tools import ToolRegistry
from agentrun.transcript import Transcript
from agentrun.verifier import ArtifactVerifier

FaultPoint = Literal[
    "after_tool_call_before_tool_result",
    "after_step_artifact_staged_before_commit",
    "after_step_commit_before_next_step",
    "after_final_publish_before_run_commit",
]


class InjectedCrashError(RuntimeError):
    """Raised when FaultInjector is configured with mode='raise'."""


class LeaseLostError(RuntimeError):
    """Raised when a worker loses its fencing lease_epoch to another worker."""


@dataclass
class FaultInjector:
    """Deterministic fault injection hook for crash-recovery testing."""

    point: FaultPoint
    target_step: str | None = None
    mode: Literal["exit", "raise"] = "exit"
    exit_code: int = 137
    triggered: bool = False

    def maybe_trigger(self, current_point: FaultPoint, step_id: str | None = None) -> None:
        if self.triggered or current_point != self.point:
            return
        if self.target_step is not None and step_id != self.target_step:
            return
        self.triggered = True
        if self.mode == "exit":
            os._exit(self.exit_code)
        raise InjectedCrashError(
            f"Injected crash at point='{current_point}' step_id='{step_id}'"
        )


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


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _publish_artifacts_atomically(
    *,
    run_id: str,
    work_dir: Path,
    output_dir: Path,
    artifact_names: tuple[str, ...],
    transcript: Transcript,
) -> list[ArtifactRecord]:
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    publish_tmp = output_dir.parent / f".{output_dir.name}.staging-{run_id}-{uuid.uuid4().hex[:6]}"
    if publish_tmp.exists():
        shutil.rmtree(publish_tmp, ignore_errors=True)
    publish_tmp.mkdir(parents=True, exist_ok=True)

    records: list[ArtifactRecord] = []
    try:
        for name in artifact_names:
            shutil.copy2(work_dir / name, publish_tmp / name)

        (publish_tmp / "transcript.jsonl").write_text(transcript.to_jsonl(), encoding="utf-8")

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


class AgentRunner:
    """Stateless end-to-end runner with sandbox isolation and verified atomic publish (M1)."""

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

            artifacts = _publish_artifacts_atomically(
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
            _atomic_write_text(
                output_dir / "run_result.json", result.model_dump_json(indent=2) + "\n"
            )
            return result
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)


class _LeaseHeartbeat:
    """Background daemon thread renewing a worker's SQLite lease while executing a run."""

    def __init__(
        self,
        store: SQLiteStore,
        run_id: str,
        worker_id: str,
        lease_seconds: float,
        lease_epoch: int | None = None,
    ) -> None:
        self._store = store
        self._run_id = run_id
        self._worker_id = worker_id
        self._lease_seconds = lease_seconds
        self._lease_epoch = lease_epoch
        self._interval = max(0.5, lease_seconds / 3.0)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.lost_lease = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                ok = self._store.renew_lease(
                    self._run_id,
                    self._worker_id,
                    lease_seconds=self._lease_seconds,
                    lease_epoch=self._lease_epoch,
                )
                if not ok:
                    self.lost_lease = True
                    return
            except Exception:
                continue

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


class DurableRunner:
    """SQLite WAL-backed durable execution engine with checkpoints, self-healing, and budgets."""

    def __init__(
        self,
        *,
        store: SQLiteStore,
        sandbox: SandboxExecutor,
        planner: Planner,
        work_root: Path,
        verifier: ArtifactVerifier | None = None,
        limits: SandboxLimits | None = None,
        fault_injector: FaultInjector | None = None,
        step_token_cost: int = 0,
    ) -> None:
        self.store = store
        self.sandbox = sandbox
        self.planner = planner
        self.work_root = Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.tools = ToolRegistry(sandbox)
        self.verifier = verifier or ArtifactVerifier()
        self.limits = limits or SandboxLimits()
        self.fault_injector = fault_injector
        self.step_token_cost = step_token_cost

    def submit(
        self,
        *,
        input_csv: Path,
        goal: str,
        output_dir: Path,
        request_key: str | None = None,
        run_id: str | None = None,
        max_calls: int = 20,
        max_tokens: int | None = None,
        deadline_seconds: float | None = None,
    ) -> tuple[str, bool]:
        """Idempotently register a run in SQLite. Returns (run_id, created)."""
        record, created = self.store.submit_run(
            goal=goal,
            input_file=input_csv,
            output_dir=output_dir,
            work_root=self.work_root,
            request_key=request_key,
            run_id=run_id,
            max_calls=max_calls,
            max_tokens=max_tokens,
            deadline_seconds=deadline_seconds,
        )
        return record.run_id, created

    def _heal_dangling_calls_if_any(self, run_id: str) -> Transcript:
        """Load persisted transcript and heal any dangling tool_call left by a prior crash."""
        transcript = self.store.load_transcript(run_id)
        dangling = transcript.find_dangling_tool_calls()
        if not dangling:
            return transcript

        call_to_step: dict[str, str] = {}
        for ev in self.store.list_events(run_id):
            if ev.event_type == "tool_call_recorded" and ev.step_id:
                cid = str(ev.payload.get("tool_call", {}).get("call_id", ""))
                if cid:
                    call_to_step[cid] = ev.step_id

        self.store.append_event(
            run_id,
            "recovery_dangling_tool_calls_detected",
            {"call_ids": [c.call_id for c in dangling]},
        )
        healed_results = transcript.heal_dangling_tool_calls()
        for res in healed_results:
            self.store.record_tool_result_event(
                run_id=run_id,
                step_id=call_to_step.get(res.call_id, "unknown"),
                tool_result=res,
                healed=True,
            )
        return transcript

    def _checkpoint_artifacts_intact(
        self, run_id: str, work_dir: Path, expected_artifacts: list[str]
    ) -> bool:
        staged_map = {a.name: a for a in self.store.get_artifacts(run_id, stage="staged")}
        for name in expected_artifacts:
            fpath = work_dir / name
            if not fpath.is_file():
                return False
            recorded = staged_map.get(name)
            if recorded is not None and compute_file_sha256(fpath) != recorded.sha256:
                return False
        return True

    def _write_budget_handoff(
        self,
        *,
        run: RunRecord,
        plan: ExecutionPlan | None,
        work_dir: Path,
        output_dir: Path,
        reason: str,
        budget: BudgetRecord,
        completed_steps: list[StepExecutionRecord],
        blocked_step_id: str | None,
    ) -> list[ArtifactRecord]:
        """Preserve committed intermediate artifacts and emit HANDOFF.md on budget stop-loss."""
        partial_dir = output_dir / "partial"
        partial_dir.mkdir(parents=True, exist_ok=True)

        preserved: list[ArtifactRecord] = []
        staged_records = self.store.get_artifacts(run.run_id, stage="staged")
        for rec in staged_records:
            src = work_dir / rec.name
            if src.is_file():
                dst = partial_dir / rec.name
                _atomic_copy_file(src, dst)
                preserved.append(
                    ArtifactRecord(
                        name=rec.name,
                        path=str(dst),
                        sha256=compute_file_sha256(dst),
                        size_bytes=dst.stat().st_size,
                    )
                )

        completed_ids = {s.step_id for s in completed_steps if s.status == StepStatus.SUCCEEDED}
        remaining_ids = (
            [s.step_id for s in plan.steps if s.step_id not in completed_ids]
            if plan is not None
            else []
        )
        lines = [
            f"# AgentRun Budget Handoff — `{run.run_id}`",
            "",
            f"- **Status**: `{RunStatus.BUDGET_EXCEEDED.value}`",
            f"- **Stop-Loss Reason**: `{reason}`",
            f"- **Blocked Step**: `{blocked_step_id or 'planning'}`",
            f"- **Calls Used**: `{budget.used_calls} / {budget.max_calls}`",
            f"- **Tokens Used**: `{budget.used_tokens} / {budget.max_tokens}`",
            f"- **Deadline Epoch**: `{budget.deadline_epoch}`",
            "",
            "## Committed Intermediate Artifacts",
            "",
        ]
        if preserved:
            for art in preserved:
                lines.append(
                    f"- `{art.name}` (`{art.size_bytes}` bytes, sha256=`{art.sha256[:12]}...`) "
                    f"-> `{art.path}`"
                )
        else:
            lines.append("- None committed before stop-loss.")

        lines.extend(["", "## Remaining Pending Steps", ""])
        if remaining_ids:
            for sid in remaining_ids:
                lines.append(f"- `{sid}`")
        else:
            lines.append("- None.")

        handoff_path = output_dir / "HANDOFF.md"
        _atomic_write_text(handoff_path, "\n".join(lines) + "\n")
        return preserved

    def _assert_lease_held(
        self,
        run_id: str,
        worker_id: str | None,
        lease_epoch: int | None,
        heartbeat: _LeaseHeartbeat | None,
    ) -> None:
        if worker_id is None or lease_epoch is None:
            return
        if heartbeat is not None and heartbeat.lost_lease:
            raise LeaseLostError(
                f"Worker '{worker_id}' lost lease_epoch={lease_epoch} for run '{run_id}'."
            )
        if not self.store.verify_lease(run_id, worker_id, lease_epoch):
            raise LeaseLostError(
                f"Worker '{worker_id}' failed fencing check for run '{run_id}' "
                f"(lease_epoch={lease_epoch})."
            )

    def execute_run(
        self,
        run_id: str,
        *,
        worker_id: str | None = None,
        lease_seconds: float = 30.0,
        lease_epoch: int | None = None,
    ) -> RunResult:
        """Execute or resume a persisted run to completion with budget & lease enforcement."""
        started = time.monotonic()
        run = self.store.get_run(run_id)
        if run is None:
            raise KeyError(f"Unknown run_id: {run_id}")

        if run.status in (RunStatus.SUCCEEDED, RunStatus.BUDGET_EXCEEDED):
            steps_out = [
                StepExecutionRecord(
                    step_id=s.step_id,
                    status=s.status,
                    tool_call=s.tool_call,
                    tool_result=s.tool_result,
                    produced_artifacts=s.produced_artifacts,
                )
                for s in self.store.list_steps(run_id)
                if s.tool_result is not None
            ]
            return RunResult(
                run_id=run_id,
                status=run.status,
                goal=run.goal,
                input_file=run.input_file,
                plan=run.plan,
                steps=steps_out,
                verification=run.verification,
                artifacts=self.store.get_artifacts(run_id, stage="published"),
                output_dir=run.output_dir,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=run.error,
            )

        effective_epoch = lease_epoch if lease_epoch is not None else run.lease_epoch
        heartbeat: _LeaseHeartbeat | None = None
        if worker_id is not None:
            heartbeat = _LeaseHeartbeat(
                self.store,
                run_id,
                worker_id,
                lease_seconds,
                lease_epoch=effective_epoch,
            )
            heartbeat.start()

        fenced_out = False
        try:
            return self._execute_run_inner(
                run=run,
                started=started,
                worker_id=worker_id,
                lease_epoch=effective_epoch if worker_id is not None else None,
                heartbeat=heartbeat,
            )
        except LeaseLostError:
            fenced_out = True
            raise
        finally:
            if heartbeat is not None:
                heartbeat.stop()
            # Only reap containers & release lease if we were NOT fenced out by a newer owner
            if not fenced_out:
                self.sandbox.cleanup_run_containers(run_id)
                if worker_id is not None:
                    self.store.release_lease(
                        run_id, worker_id, lease_epoch=effective_epoch
                    )

    def _execute_run_inner(
        self,
        *,
        run: RunRecord,
        started: float,
        worker_id: str | None = None,
        lease_epoch: int | None = None,
        heartbeat: _LeaseHeartbeat | None = None,
    ) -> RunResult:
        run_id = run.run_id
        input_csv = Path(run.input_file)
        output_dir = Path(run.output_dir)
        run_workspace = Path(run.work_dir)
        input_stage = run_workspace / "input"
        work_dir = run_workspace / "work"
        input_stage.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        # Reap any orphan containers left behind by a previously SIGKILLed worker for this run
        self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)
        reaped = self.sandbox.cleanup_run_containers(run_id)
        if reaped:
            self.store.append_event(
                run_id,
                "orphan_containers_reaped",
                {"containers": reaped, "worker_id": worker_id},
            )

        staged_input = input_stage / input_csv.name
        if not staged_input.is_file():
            _atomic_copy_file(input_csv, staged_input)

        # Heal any dangling tool_call from a crashed prior worker
        transcript = self._heal_dangling_calls_if_any(run_id)

        # Enforce deadline before planning if run already expired
        pre_budget = self.store.get_budget(run_id)
        if (
            pre_budget is not None
            and pre_budget.deadline_epoch is not None
            and time.time() >= pre_budget.deadline_epoch
        ):
            preserved = self._write_budget_handoff(
                run=run,
                plan=run.plan,
                work_dir=work_dir,
                output_dir=output_dir,
                reason="DEADLINE_EXCEEDED",
                budget=pre_budget,
                completed_steps=[],
                blocked_step_id=None,
            )
            err = "Budget exceeded before planning: DEADLINE_EXCEEDED"
            self.store.update_run_status(
                run_id,
                RunStatus.BUDGET_EXCEEDED,
                error=err,
                event_type="budget_exceeded",
                event_payload={"reason": "DEADLINE_EXCEEDED", "step_id": None},
            )
            return RunResult(
                run_id=run_id,
                status=RunStatus.BUDGET_EXCEEDED,
                goal=run.goal,
                input_file=run.input_file,
                plan=run.plan,
                artifacts=preserved,
                output_dir=str(output_dir),
                duration_ms=int((time.monotonic() - started) * 1000),
                error=err,
            )

        # Load persisted plan or invoke planner once
        if run.plan is not None:
            plan = run.plan
            self.store.update_run_status(
                run_id,
                RunStatus.RUNNING,
                event_type="recovery_resumed",
                event_payload={"previous_status": run.status.value},
            )
        else:
            csv_preview = _read_csv_preview(staged_input)
            try:
                plan = self.planner.create_plan(
                    goal=run.goal,
                    input_filename=input_csv.name,
                    csv_preview=csv_preview,
                    available_tools=self.tools.describe_tools(),
                )
            except Exception as exc:
                err = f"Planning failed: {exc}"
                self.store.update_run_status(
                    run_id,
                    RunStatus.FAILED,
                    error=err,
                    event_type="run_failed",
                    event_payload={"error": err},
                )
                return RunResult(
                    run_id=run_id,
                    status=RunStatus.FAILED,
                    goal=run.goal,
                    input_file=run.input_file,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                )
            self.store.save_plan(run_id, plan)

        step_records: list[StepExecutionRecord] = []
        for seq, step in enumerate(plan.steps, start=1):
            input_hash = compute_step_input_hash(
                step_id=step.step_id,
                tool_call=step.tool_call,
                input_sha256=run.input_sha256,
            )
            ckpt = self.store.get_step(run_id, step.step_id, input_hash)

            if (
                ckpt is not None
                and ckpt.status == StepStatus.SUCCEEDED
                and ckpt.tool_result is not None
                and self._checkpoint_artifacts_intact(run_id, work_dir, step.expected_artifacts)
            ):
                self.store.append_event(
                    run_id,
                    "step_skipped_checkpoint",
                    {"input_hash": input_hash, "attempt_count": ckpt.attempt_count},
                    step_id=step.step_id,
                )
                step_records.append(
                    StepExecutionRecord(
                        step_id=step.step_id,
                        status=StepStatus.SUCCEEDED,
                        tool_call=ckpt.tool_call,
                        tool_result=ckpt.tool_result,
                        produced_artifacts=ckpt.produced_artifacts,
                    )
                )
                continue

            # Atomic persistent budget pre-debit before launching any container
            allowed, deny_reason, budget_snap = self.store.reserve_budget(
                run_id,
                call_delta=1,
                token_delta=self.step_token_cost,
                step_id=step.step_id,
            )
            if not allowed:
                reason = deny_reason or "BUDGET_EXCEEDED"
                preserved = self._write_budget_handoff(
                    run=run,
                    plan=plan,
                    work_dir=work_dir,
                    output_dir=output_dir,
                    reason=reason,
                    budget=budget_snap,
                    completed_steps=step_records,
                    blocked_step_id=step.step_id,
                )
                err = f"Budget exceeded before step '{step.step_id}': {reason}"
                self.store.update_run_status(
                    run_id,
                    RunStatus.BUDGET_EXCEEDED,
                    error=err,
                    event_type="budget_exceeded",
                    event_payload={
                        "reason": reason,
                        "step_id": step.step_id,
                        "used_calls": budget_snap.used_calls,
                        "max_calls": budget_snap.max_calls,
                        "used_tokens": budget_snap.used_tokens,
                        "max_tokens": budget_snap.max_tokens,
                    },
                )
                return RunResult(
                    run_id=run_id,
                    status=RunStatus.BUDGET_EXCEEDED,
                    goal=run.goal,
                    input_file=run.input_file,
                    plan=plan,
                    steps=step_records,
                    artifacts=preserved,
                    output_dir=str(output_dir),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                )

            # Cap container timeout to remaining run deadline when deadline is configured
            step_limits = self.limits
            if budget_snap.deadline_epoch is not None:
                remaining = budget_snap.deadline_epoch - time.time()
                if remaining <= 0.05:
                    preserved = self._write_budget_handoff(
                        run=run,
                        plan=plan,
                        work_dir=work_dir,
                        output_dir=output_dir,
                        reason="DEADLINE_EXCEEDED",
                        budget=budget_snap,
                        completed_steps=step_records,
                        blocked_step_id=step.step_id,
                    )
                    err = f"Budget exceeded before step '{step.step_id}': DEADLINE_EXCEEDED"
                    self.store.update_run_status(
                        run_id,
                        RunStatus.BUDGET_EXCEEDED,
                        error=err,
                        event_type="budget_exceeded",
                        event_payload={"reason": "DEADLINE_EXCEEDED", "step_id": step.step_id},
                    )
                    return RunResult(
                        run_id=run_id,
                        status=RunStatus.BUDGET_EXCEEDED,
                        goal=run.goal,
                        input_file=run.input_file,
                        plan=plan,
                        steps=step_records,
                        artifacts=preserved,
                        output_dir=str(output_dir),
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=err,
                    )
                if remaining < step_limits.timeout_seconds:
                    step_limits = step_limits.model_copy(update={"timeout_seconds": remaining})

            next_attempt = (ckpt.attempt_count + 1) if ckpt is not None else 1
            attempt_call = step.tool_call.model_copy(
                update={
                    "call_id": (
                        step.tool_call.call_id
                        if next_attempt == 1
                        else f"{step.tool_call.call_id}__attempt{next_attempt}"
                    )
                }
            )

            self.store.begin_step_attempt(
                run_id=run_id,
                step_id=step.step_id,
                input_hash=input_hash,
                seq=seq,
                description=step.description,
                tool_call=attempt_call,
            )
            transcript.append_tool_call(attempt_call, content=step.description)

            if self.fault_injector is not None:
                self.fault_injector.maybe_trigger(
                    "after_tool_call_before_tool_result", step_id=step.step_id
                )

            # Execute in a clean per-attempt temporary directory seeded with committed work files
            step_tmp_dir = run_workspace / f".step-{step.step_id}-attempt-{next_attempt}"
            if step_tmp_dir.exists():
                shutil.rmtree(step_tmp_dir, ignore_errors=True)
            step_tmp_dir.mkdir(parents=True, exist_ok=True)

            try:
                for existing in work_dir.iterdir():
                    if existing.is_file() and not existing.name.startswith("."):
                        shutil.copy2(existing, step_tmp_dir / existing.name)

                tool_res = self.tools.execute(
                    attempt_call,
                    input_dir=input_stage,
                    work_dir=step_tmp_dir,
                    run_id=run_id,
                    step_id=step.step_id,
                    limits=step_limits,
                )
                self.store.record_tool_result_event(
                    run_id=run_id,
                    step_id=step.step_id,
                    tool_result=tool_res,
                    healed=False,
                )
                transcript.append_tool_result(tool_res)

                produced_names = [
                    name for name in step.expected_artifacts if (step_tmp_dir / name).is_file()
                ]
                step_ok = tool_res.ok and len(produced_names) == len(step.expected_artifacts)

                if not step_ok:
                    self.store.commit_step(
                        run_id=run_id,
                        step_id=step.step_id,
                        input_hash=input_hash,
                        status=StepStatus.FAILED,
                        tool_result=tool_res,
                        produced_artifacts=[],
                    )
                    # Check if container timeout coincided with run deadline expiry
                    deadline_hit = (
                        tool_res.error_code == "SANDBOX_TIMEOUT"
                        and budget_snap.deadline_epoch is not None
                        and time.time() >= budget_snap.deadline_epoch
                    )
                    if deadline_hit:
                        preserved = self._write_budget_handoff(
                            run=run,
                            plan=plan,
                            work_dir=work_dir,
                            output_dir=output_dir,
                            reason="DEADLINE_EXCEEDED",
                            budget=budget_snap,
                            completed_steps=step_records,
                            blocked_step_id=step.step_id,
                        )
                        err = f"Budget exceeded during step '{step.step_id}': DEADLINE_EXCEEDED"
                        self.store.update_run_status(
                            run_id,
                            RunStatus.BUDGET_EXCEEDED,
                            error=err,
                            event_type="budget_exceeded",
                            event_payload={"reason": "DEADLINE_EXCEEDED", "step_id": step.step_id},
                        )
                        return RunResult(
                            run_id=run_id,
                            status=RunStatus.BUDGET_EXCEEDED,
                            goal=run.goal,
                            input_file=run.input_file,
                            plan=plan,
                            steps=step_records,
                            artifacts=preserved,
                            output_dir=str(output_dir),
                            duration_ms=int((time.monotonic() - started) * 1000),
                            error=err,
                        )

                    err = tool_res.error_message or (
                        f"Step '{step.step_id}' did not produce expected artifacts: "
                        f"{step.expected_artifacts}"
                    )
                    self.store.update_run_status(
                        run_id,
                        RunStatus.FAILED,
                        error=err,
                        event_type="run_failed",
                        event_payload={"step_id": step.step_id, "error": err},
                    )
                    step_records.append(
                        StepExecutionRecord(
                            step_id=step.step_id,
                            status=StepStatus.FAILED,
                            tool_call=attempt_call,
                            tool_result=tool_res,
                            produced_artifacts=produced_names,
                        )
                    )
                    return RunResult(
                        run_id=run_id,
                        status=RunStatus.FAILED,
                        goal=run.goal,
                        input_file=run.input_file,
                        plan=plan,
                        steps=step_records,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=err,
                    )

                # Atomically promote step artifacts into persistent work_dir
                staged_records: list[ArtifactRecord] = []
                for name in produced_names:
                    dst = work_dir / name
                    _atomic_copy_file(step_tmp_dir / name, dst)
                    staged_records.append(
                        ArtifactRecord(
                            name=name,
                            path=str(dst),
                            sha256=compute_file_sha256(dst),
                            size_bytes=dst.stat().st_size,
                        )
                    )
            finally:
                shutil.rmtree(step_tmp_dir, ignore_errors=True)

            self.store.append_event(
                run_id,
                "step_artifact_staged",
                {"artifacts": [a.name for a in staged_records]},
                step_id=step.step_id,
            )

            if self.fault_injector is not None:
                self.fault_injector.maybe_trigger(
                    "after_step_artifact_staged_before_commit", step_id=step.step_id
                )

            self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)
            self.store.commit_step(
                run_id=run_id,
                step_id=step.step_id,
                input_hash=input_hash,
                status=StepStatus.SUCCEEDED,
                tool_result=tool_res,
                produced_artifacts=staged_records,
            )
            step_records.append(
                StepExecutionRecord(
                    step_id=step.step_id,
                    status=StepStatus.SUCCEEDED,
                    tool_call=attempt_call,
                    tool_result=tool_res,
                    produced_artifacts=produced_names,
                )
            )

            if self.fault_injector is not None:
                self.fault_injector.maybe_trigger(
                    "after_step_commit_before_next_step", step_id=step.step_id
                )

        # Host-side independent verification before atomic final publish
        verification = self.verifier.verify(input_csv=staged_input, work_dir=work_dir)
        if not verification.passed:
            err = "Host verification failed: " + "; ".join(verification.errors)
            self.store.update_run_status(
                run_id,
                RunStatus.FAILED,
                verification=verification,
                error=err,
                event_type="verification_failed",
                event_payload={"errors": verification.errors},
            )
            return RunResult(
                run_id=run_id,
                status=RunStatus.FAILED,
                goal=run.goal,
                input_file=run.input_file,
                plan=plan,
                steps=step_records,
                verification=verification,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=err,
            )

        self.store.append_event(
            run_id,
            "verification_passed",
            {"checked_artifacts": verification.checked_artifacts},
        )

        # Fencing check immediately before atomic publication to guarantee 0 duplicate publishes
        self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)

        # Reload canonical persisted transcript so published transcript matches event ledger
        canonical_tx = self.store.load_transcript(run_id)
        published_artifacts = _publish_artifacts_atomically(
            run_id=run_id,
            work_dir=work_dir,
            output_dir=output_dir,
            artifact_names=self.verifier.REQUIRED_ARTIFACTS,
            transcript=canonical_tx,
        )
        self.store.record_published_artifacts(run_id, published_artifacts)

        if self.fault_injector is not None:
            self.fault_injector.maybe_trigger("after_final_publish_before_run_commit")

        self.store.update_run_status(
            run_id,
            RunStatus.SUCCEEDED,
            verification=verification,
            error=None,
            event_type="run_succeeded",
            event_payload={"output_dir": str(output_dir)},
        )

        result = RunResult(
            run_id=run_id,
            status=RunStatus.SUCCEEDED,
            goal=run.goal,
            input_file=run.input_file,
            plan=plan,
            steps=step_records,
            verification=verification,
            artifacts=published_artifacts,
            output_dir=str(output_dir),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        _atomic_write_text(
            output_dir / "run_result.json", result.model_dump_json(indent=2) + "\n"
        )
        return result
