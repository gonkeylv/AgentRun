"""Durable multi-turn ReAct Coding Agent runner with compaction, self-healing, and hard budgets."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from agentrun.codeatlas_tool import CodeAtlasGatewayTool
from agentrun.coding_tools import (
    CodingToolRegistry,
    _iter_repo_files,
    extract_unified_patch,
)
from agentrun.coding_verifier import CodingVerificationResult, CodingVerifier
from agentrun.compaction import compact_messages, estimate_messages_tokens
from agentrun.llm_client import (
    ToolCallingClient,
    validate_openai_tool_protocol,
)
from agentrun.models import ArtifactRecord, RunStatus, SandboxLimits, ToolCall, ToolResult
from agentrun.runner import LeaseLostError, _atomic_write_text, _LeaseHeartbeat
from agentrun.sandbox import SandboxExecutor
from agentrun.storage import RunRecord, SQLiteStore, compute_file_sha256

ReActFaultPoint = Literal[
    "after_llm_turn_before_tool_exec",
    "after_tool_exec_before_next_turn",
    "after_publish_before_run_commit",
]

_IGNORE_COPY = shutil.ignore_patterns(
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.pyc", "*.pyo"
)


class ReActInjectedCrashError(RuntimeError):
    """Raised when ReActFaultInjector runs in mode='raise'."""


@dataclass
class ReActFaultInjector:
    """Deterministic fault injection hook for mid-ReAct crash-recovery testing."""

    point: ReActFaultPoint
    target_turn: int | None = None
    mode: Literal["exit", "raise"] = "exit"
    exit_code: int = 137
    triggered: bool = False

    def maybe_trigger(self, current_point: ReActFaultPoint, turn: int | None = None) -> None:
        if self.triggered or current_point != self.point:
            return
        if self.target_turn is not None and turn != self.target_turn:
            return
        self.triggered = True
        if self.mode == "exit":
            os._exit(self.exit_code)
        raise ReActInjectedCrashError(
            f"Injected ReAct crash at point='{current_point}' turn={turn}"
        )


class CodingRunResult(BaseModel):
    """Final outcome of a durable multi-turn CodingReActRunner execution."""

    run_id: str
    status: RunStatus
    goal: str
    repo_dir: str
    turns: int = 0
    total_tokens: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    compaction_count: int = 0
    tokens_saved_by_compaction: int = 0
    healed_tool_calls: int = 0
    verification: CodingVerificationResult | None = None
    artifacts: list[ArtifactRecord] = Field(default_factory=list)
    output_dir: str | None = None
    duration_ms: int = 0
    error: str | None = None


def _build_repo_manifest(repo_dir: Path, manifests_dir: Path) -> Path:
    """Create a deterministic content-addressed manifest file representing repo_dir."""
    manifests_dir.mkdir(parents=True, exist_ok=True)
    entries: dict[str, str] = {}
    for rel, fpath in _iter_repo_files(repo_dir).items():
        entries[rel] = compute_file_sha256(fpath)
    payload = json.dumps(entries, sort_keys=True, indent=2) + "\n"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    manifest_path = manifests_dir / f"repo_manifest_{digest}.json"
    if not manifest_path.is_file():
        _atomic_write_text(manifest_path, payload)
    return manifest_path


def _format_tool_message(result: ToolResult) -> dict[str, Any]:
    if result.ok:
        body = result.output or "(ok)"
    else:
        err_prefix = f"[{result.error_code or 'ERROR'}]"
        detail = result.error_message or result.output or "Tool failed."
        body = f"{err_prefix} {detail}"
    return {
        "role": "tool",
        "tool_call_id": result.call_id,
        "name": result.tool_name,
        "content": body,
    }


def _format_assistant_message(
    content: str,
    tool_calls: list[ToolCall],
    reasoning_content: str | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
    if reasoning_content is not None:
        msg["reasoning_content"] = reasoning_content
    if tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc.call_id,
                "type": "function",
                "function": {
                    "name": tc.tool_name,
                    "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                },
            }
            for tc in tool_calls
        ]
    return msg


def _system_prompt(
    protect_tests: bool,
    *,
    large_repo: bool = False,
    has_codeatlas: bool = False,
) -> str:
    test_rule = (
        "- NEVER edit test files (`tests/`, `test_*.py`). Only modify source files.\n"
        if protect_tests
        else ""
    )
    if large_repo:
        locate_step = (
            "1. Use `codeatlas_search` first to pinpoint the exact source files, symbols, and "
            "line numbers related to the issue, then inspect them with `read_file` "
            "(using `start_line`/`end_line`).\n"
            if has_codeatlas
            else "1. Use `grep_code` / `list_files` to locate the relevant source files, then "
            "inspect them with `read_file` (using `start_line`/`end_line`).\n"
        )
        return (
            "You are AgentRun, an autonomous Coding Agent executing inside an isolated sandbox.\n"
            "Workflow (Large Multi-File Repository):\n"
            f"{locate_step}"
            "2. Apply a clean, minimal root-cause fix with `edit_file`.\n"
            "3. Verify your fix by calling `run_pytest` with a TARGETED `target` (e.g., the "
            "specific module's test file or test label—NEVER run the entire repository suite "
            "with `{}`).\n"
            "4. Once your fix is applied and targeted existing tests pass, IMMEDIATELY call "
            "`finish` with a concise summary—do NOT waste extra turns inspecting unrelated "
            "files or trying to add new test files.\n"
            "Rules:\n"
            f"{test_rule}"
            "- Do NOT copy line-number prefixes (like '7: ') into `edit_file`.\n"
            "- Fix the general root cause and edge cases; never hardcode test values.\n"
            "- Never repeat an identical tool call that already succeeded or failed."
        )
    return (
        "You are AgentRun, an autonomous Coding Agent executing inside an isolated sandbox.\n"
        "Workflow:\n"
        "1. Repository files are ALREADY listed in the user prompt—skip `list_files` and go "
        "straight to `read_file` on the target source file.\n"
        "2. Run `run_pytest` with `{}` (no filters) to reproduce failures.\n"
        "3. Apply a clean fix with `edit_file` (or `write_file` to rewrite a small file).\n"
        "4. Re-run `run_pytest` with `{}`. Once ALL tests pass and edge cases are covered, "
        "immediately call `finish` with a concise summary.\n"
        "Rules:\n"
        f"{test_rule}"
        "- Do NOT copy line-number prefixes (like '7: ') into `edit_file`.\n"
        "- Fix the general root cause and edge cases; never hardcode test values.\n"
        "- Never repeat an identical tool call that already succeeded or failed."
    )


class CodingReActRunner:
    """SQLite WAL-backed durable multi-turn Coding Agent ReAct runtime."""

    def __init__(
        self,
        *,
        store: SQLiteStore,
        sandbox: SandboxExecutor,
        llm_client: ToolCallingClient,
        work_root: Path,
        verifier: CodingVerifier | None = None,
        limits: SandboxLimits | None = None,
        max_turns: int = 12,
        compact_threshold_tokens: int | None = 6000,
        keep_recent_messages: int = 4,
        protect_tests: bool = True,
        fault_injector: ReActFaultInjector | None = None,
        codeatlas_gateway: CodeAtlasGatewayTool | None = None,
        external_pytest_feedback: bool = False,
        run_public_tests_in_verify: bool = True,
    ) -> None:
        self.store = store
        self.sandbox = sandbox
        self.llm_client = llm_client
        self.work_root = Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.limits = limits or SandboxLimits(timeout_seconds=30.0)
        self.tools = CodingToolRegistry(
            sandbox,
            max_output_bytes=self.limits.max_output_bytes,
            protect_tests=protect_tests,
            codeatlas_gateway=codeatlas_gateway,
        )
        self.verifier = verifier or CodingVerifier(
            sandbox, limits=self.limits, disallow_test_edits=protect_tests
        )
        self.max_turns = max_turns
        self.compact_threshold_tokens = compact_threshold_tokens
        self.keep_recent_messages = keep_recent_messages
        self.protect_tests = protect_tests
        self.fault_injector = fault_injector
        self.external_pytest_feedback = external_pytest_feedback
        self.run_public_tests_in_verify = run_public_tests_in_verify

    def submit(
        self,
        *,
        repo_dir: Path,
        goal: str,
        output_dir: Path,
        hidden_tests_dir: Path | None = None,
        request_key: str | None = None,
        run_id: str | None = None,
        max_calls: int = 20,
        max_tokens: int | None = None,
        deadline_seconds: float | None = None,
    ) -> tuple[str, bool]:
        """Idempotently register a durable coding run in SQLite."""
        repo_resolved = Path(repo_dir).resolve()
        if not repo_resolved.is_dir():
            raise FileNotFoundError(f"Repository directory not found: {repo_resolved}")
        hidden_resolved = Path(hidden_tests_dir).resolve() if hidden_tests_dir else None

        manifest = _build_repo_manifest(repo_resolved, self.work_root / "_manifests")
        record, created = self.store.submit_run(
            goal=goal,
            input_file=manifest,
            output_dir=output_dir,
            work_root=self.work_root,
            request_key=request_key,
            run_id=run_id,
            max_calls=max_calls,
            max_tokens=max_tokens,
            deadline_seconds=deadline_seconds,
        )
        if created:
            self.store.append_event(
                record.run_id,
                "coding_run_configured",
                {
                    "original_repo": str(repo_resolved),
                    "hidden_tests_dir": str(hidden_resolved) if hidden_resolved else None,
                },
            )
        return record.run_id, created

    def _get_coding_config(self, run_id: str) -> tuple[Path, Path | None]:
        for ev in self.store.list_events(run_id):
            if ev.event_type == "coding_run_configured":
                orig = Path(str(ev.payload["original_repo"]))
                raw_hidden = ev.payload.get("hidden_tests_dir")
                hidden = Path(str(raw_hidden)) if raw_hidden else None
                return orig, hidden
        raise ValueError(f"Run '{run_id}' has no coding_run_configured metadata.")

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

    def _reconstruct_and_heal_messages(
        self, run: RunRecord, work_repo: Path
    ) -> tuple[list[dict[str, Any]], int, int]:
        """Replay persisted SQLite ReAct events into OpenAI messages and heal dangling calls."""
        all_repo_files = sorted(_iter_repo_files(work_repo).keys())
        large_repo = len(all_repo_files) > 120 or not self.run_public_tests_in_verify
        if large_repo:
            top_dirs = sorted({p.split("/", 1)[0] for p in all_repo_files})[:40]
            files_block = (
                f"({len(all_repo_files)} files total; top-level entries: "
                + ", ".join(top_dirs)
                + ")"
            )
            start_hint = (
                "Start by calling `codeatlas_search` to pinpoint the relevant source files "
                "and symbols."
                if self.tools.codeatlas_gateway is not None
                else "Start by using `grep_code` or `list_files` to locate the relevant source "
                "files."
            )
        else:
            repo_files = all_repo_files[:100]
            files_block = "\n".join(f"- {p}" for p in repo_files) if repo_files else "(empty)"
            start_hint = (
                "Start by reading the stub file, implementing the complete solution with "
                "`write_file`/`edit_file`, and running `run_pytest` to verify (official tests "
                "execute externally in a read-only sandbox and are not readable in the workspace)."
                if self.external_pytest_feedback
                else "Start by reading the relevant source/test files or running `run_pytest`."
            )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": _system_prompt(
                    self.protect_tests,
                    large_repo=large_repo,
                    has_codeatlas=self.tools.codeatlas_gateway is not None,
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Task goal:\n{run.goal}\n\n"
                    f"Repository files:\n{files_block}\n\n"
                    f"{start_hint}"
                ),
            },
        ]
        events = self.store.list_events(run.run_id)
        turns_seen = 0
        healed_total = 0

        pending_calls: dict[str, ToolCall] = {}
        pending_turn = 0

        for ev in events:
            if ev.event_type == "llm_turn_recorded":
                # If a prior turn had dangling calls not yet healed before another turn, heal them
                if pending_calls:
                    for cid, tc in list(pending_calls.items()):
                        syn = ToolResult(
                            call_id=cid,
                            tool_name=tc.tool_name,
                            ok=False,
                            error_code="INTERRUPTED_TOOL_CALL",
                            error_message=(
                                "Worker crashed before recording tool_result; healed on recovery."
                            ),
                        )
                        messages.append(_format_tool_message(syn))
                        pending_calls.pop(cid, None)
                turns_seen = max(turns_seen, int(ev.payload.get("turn", turns_seen + 1)))
                pending_turn = turns_seen
                tcs = [ToolCall.model_validate(c) for c in ev.payload.get("tool_calls", [])]
                raw_rc = ev.payload.get("reasoning_content")
                messages.append(
                    _format_assistant_message(
                        str(ev.payload.get("content") or ""),
                        tcs,
                        reasoning_content=str(raw_rc) if raw_rc is not None else None,
                    )
                )
                for tc in tcs:
                    pending_calls[tc.call_id] = tc
            elif ev.event_type in ("coding_tool_result_recorded", "coding_tool_call_healed"):
                tr = ToolResult.model_validate(ev.payload["tool_result"])
                messages.append(_format_tool_message(tr))
                pending_calls.pop(tr.call_id, None)
                if ev.event_type == "coding_tool_call_healed":
                    healed_total += 1
            elif ev.event_type == "react_feedback_recorded":
                messages.append({"role": "user", "content": str(ev.payload.get("content") or "")})

        # Heal any trailing dangling tool_calls left by an abrupt crash before tool_result commit
        if pending_calls:
            self.store.append_event(
                run.run_id,
                "recovery_dangling_tool_calls_detected",
                {"turn": pending_turn, "call_ids": list(pending_calls.keys())},
            )
            for cid, tc in pending_calls.items():
                synthetic = ToolResult(
                    call_id=cid,
                    tool_name=tc.tool_name,
                    ok=False,
                    error_code="INTERRUPTED_TOOL_CALL",
                    error_message=(
                        "Worker crashed before tool execution completed; healed on recovery. "
                        "Inspect workspace state and retry if needed."
                    ),
                )
                self.store.append_event(
                    run.run_id,
                    "coding_tool_call_healed",
                    {"turn": pending_turn, "tool_result": synthetic.model_dump()},
                    step_id=f"turn_{pending_turn}",
                )
                messages.append(_format_tool_message(synthetic))
                healed_total += 1

        validate_openai_tool_protocol(messages)
        return messages, turns_seen, healed_total

    def _write_handoff(
        self,
        *,
        run: RunRecord,
        original_repo: Path,
        work_repo: Path,
        output_dir: Path,
        reason: str,
        turns: int,
        last_error: str,
    ) -> list[ArtifactRecord]:
        partial_dir = output_dir / "partial"
        partial_dir.mkdir(parents=True, exist_ok=True)

        patch = extract_unified_patch(original_repo, work_repo)
        preserved: list[ArtifactRecord] = []
        if patch.patch_text.strip():
            wip_path = partial_dir / "wip.patch"
            _atomic_write_text(wip_path, patch.patch_text)
            preserved.append(
                ArtifactRecord(
                    name="wip.patch",
                    path=str(wip_path),
                    sha256=compute_file_sha256(wip_path),
                    size_bytes=wip_path.stat().st_size,
                )
            )

        budget = self.store.get_budget(run.run_id)
        lines = [
            f"# AgentRun Coding Handoff — `{run.run_id}`",
            "",
            f"- **Status**: `{RunStatus.BUDGET_EXCEEDED.value}`",
            f"- **Reason**: `{reason}`",
            f"- **Turns Completed**: `{turns}`",
            f"- **Calls Used**: `{budget.used_calls if budget else 0} / "
            f"{budget.max_calls if budget else 'n/a'}`",
            f"- **Tokens Used**: `{budget.used_tokens if budget else 0} / "
            f"{budget.max_tokens if budget else 'n/a'}`",
            "",
            "## Work-In-Progress Modified Files",
            "",
        ]
        if patch.changed_files or patch.added_files:
            for f in [*patch.changed_files, *patch.added_files]:
                lines.append(f"- `{f}`")
            lines.append(f"- Saved patch: `{partial_dir / 'wip.patch'}`")
        else:
            lines.append("- No repository modifications yet.")

        if last_error:
            lines.extend(["", "## Last Observed Error", "", f"```text\n{last_error[:1500]}\n```"])

        _atomic_write_text(output_dir / "HANDOFF.md", "\n".join(lines) + "\n")
        return preserved

    def _publish_coding_artifacts(
        self,
        *,
        run_id: str,
        output_dir: Path,
        verification: CodingVerificationResult,
        messages: list[dict[str, Any]],
        turns: int,
        total_tokens: int,
        compaction_count: int,
        healed_calls: int,
        summary_note: str,
    ) -> list[ArtifactRecord]:
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = output_dir.parent / f".{output_dir.name}.staging-{run_id}-{uuid.uuid4().hex[:6]}"
        staging.mkdir(parents=True, exist_ok=True)

        changed_str = ", ".join(f"`{f}`" for f in verification.changed_files) or "none"
        summary_md = "\n".join(
            [
                f"# Coding Run Summary — `{run_id}`",
                "",
                f"- **Verified**: `{verification.passed}` "
                f"(public=`{verification.public_tests_passed}`, "
                f"hidden=`{verification.hidden_tests_passed}`)",
                f"- **Turns**: `{turns}`",
                f"- **Total Tokens**: `{total_tokens}`",
                f"- **Context Compactions**: `{compaction_count}`",
                f"- **Healed Dangling Calls**: `{healed_calls}`",
                f"- **Changed Files**: {changed_str}",
                f"- **Patch SHA-256**: `{verification.patch_sha256}`",
                "",
                "## Agent Summary",
                "",
                summary_note or "Completed and verified.",
                "",
            ]
        )
        transcript_jsonl = "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"

        artifact_names = ("solution.patch", "verification.json", "summary.md", "transcript.jsonl")
        try:
            (staging / "solution.patch").write_text(verification.patch_text, encoding="utf-8")
            (staging / "verification.json").write_text(
                verification.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
            (staging / "summary.md").write_text(summary_md, encoding="utf-8")
            (staging / "transcript.jsonl").write_text(transcript_jsonl, encoding="utf-8")

            if not output_dir.exists():
                os.replace(staging, output_dir)
            else:
                output_dir.mkdir(parents=True, exist_ok=True)
                for item in staging.iterdir():
                    os.replace(item, output_dir / item.name)
                staging.rmdir()

            records: list[ArtifactRecord] = []
            for name in artifact_names:
                fp = output_dir / name
                records.append(
                    ArtifactRecord(
                        name=name,
                        path=str(fp),
                        sha256=compute_file_sha256(fp),
                        size_bytes=fp.stat().st_size,
                    )
                )
            return records
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    def execute_run(
        self,
        run_id: str,
        *,
        worker_id: str | None = None,
        lease_seconds: float = 30.0,
        lease_epoch: int | None = None,
    ) -> CodingRunResult:
        """Execute or resume a durable multi-turn Coding Agent run."""
        started = time.monotonic()
        run = self.store.get_run(run_id)
        if run is None:
            raise KeyError(f"Unknown run_id: {run_id}")

        orig_repo, hidden_dir = self._get_coding_config(run_id)
        if run.status in (RunStatus.SUCCEEDED, RunStatus.BUDGET_EXCEEDED):
            budget = self.store.get_budget(run_id)
            return CodingRunResult(
                run_id=run_id,
                status=run.status,
                goal=run.goal,
                repo_dir=str(orig_repo),
                total_tokens=budget.used_tokens if budget else 0,
                artifacts=self.store.get_artifacts(run_id, stage="published"),
                output_dir=run.output_dir,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=run.error,
            )

        effective_epoch = lease_epoch if lease_epoch is not None else run.lease_epoch
        heartbeat: _LeaseHeartbeat | None = None
        if worker_id is not None:
            heartbeat = _LeaseHeartbeat(
                self.store, run_id, worker_id, lease_seconds, lease_epoch=effective_epoch
            )
            heartbeat.start()

        fenced_out = False
        try:
            return self._execute_inner(
                run=run,
                orig_repo=orig_repo,
                hidden_dir=hidden_dir,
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
            if not fenced_out:
                self.sandbox.cleanup_run_containers(run_id)
                if worker_id is not None:
                    self.store.release_lease(run_id, worker_id, lease_epoch=effective_epoch)

    def _execute_inner(
        self,
        *,
        run: RunRecord,
        orig_repo: Path,
        hidden_dir: Path | None,
        started: float,
        worker_id: str | None,
        lease_epoch: int | None,
        heartbeat: _LeaseHeartbeat | None,
    ) -> CodingRunResult:
        run_id = run.run_id
        output_dir = Path(run.output_dir)
        run_workspace = Path(run.work_dir)
        work_repo = run_workspace / "repo"

        self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)
        reaped = self.sandbox.cleanup_run_containers(run_id)
        if reaped:
            self.store.append_event(
                run_id,
                "orphan_containers_reaped",
                {"containers": reaped, "worker_id": worker_id},
            )

        if not work_repo.is_dir():
            run_workspace.mkdir(parents=True, exist_ok=True)
            shutil.copytree(orig_repo, work_repo, ignore=_IGNORE_COPY, symlinks=True)

        self.store.update_run_status(
            run_id,
            RunStatus.RUNNING,
            event_type="coding_react_started",
            event_payload={"worker_id": worker_id},
        )

        messages, turns_done, healed_calls = self._reconstruct_and_heal_messages(run, work_repo)
        openai_tools = self.tools.describe_openai_tools()

        compaction_count = 0
        tokens_saved = 0
        total_prompt_tokens = 0
        total_cached_tokens = 0
        last_error = ""
        agent_summary = ""
        final_verification: CodingVerificationResult | None = None
        seen_readonly_sigs: set[str] = set()
        turn = turns_done

        while turn < self.max_turns:
            turn += 1
            if self.store.is_cancelled(run_id):
                budget_now = self.store.get_budget(run_id)
                return CodingRunResult(
                    run_id=run_id,
                    status=RunStatus.FAILED,
                    goal=run.goal,
                    repo_dir=str(orig_repo),
                    turns=turn - 1,
                    total_tokens=budget_now.used_tokens if budget_now else 0,
                    prompt_tokens=total_prompt_tokens,
                    cached_tokens=total_cached_tokens,
                    compaction_count=compaction_count,
                    tokens_saved_by_compaction=tokens_saved,
                    healed_tool_calls=healed_calls,
                    output_dir=str(output_dir),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error="Cancelled by user",
                )
            self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)

            # 1. Atomic persistent pre-debit for LLM turn (checks max_calls, max_tokens, deadline)
            allowed, deny_reason, budget_snap = self.store.reserve_budget(
                run_id, call_delta=1, token_delta=0, step_id=f"turn_{turn}"
            )
            if not allowed:
                reason = deny_reason or "BUDGET_EXCEEDED"
                preserved = self._write_handoff(
                    run=run,
                    original_repo=orig_repo,
                    work_repo=work_repo,
                    output_dir=output_dir,
                    reason=reason,
                    turns=turn - 1,
                    last_error=last_error,
                )
                err = f"Budget exceeded before turn {turn}: {reason}"
                self.store.update_run_status(
                    run_id,
                    RunStatus.BUDGET_EXCEEDED,
                    error=err,
                    event_type="budget_exceeded",
                    event_payload={"reason": reason, "turn": turn},
                )
                return CodingRunResult(
                    run_id=run_id,
                    status=RunStatus.BUDGET_EXCEEDED,
                    goal=run.goal,
                    repo_dir=str(orig_repo),
                    turns=turn - 1,
                    total_tokens=budget_snap.used_tokens,
                    compaction_count=compaction_count,
                    tokens_saved_by_compaction=tokens_saved,
                    healed_tool_calls=healed_calls,
                    artifacts=preserved,
                    output_dir=str(output_dir),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                )

            # 2. Prompt-cache-friendly Context Compaction when message tokens exceed threshold
            if (
                self.compact_threshold_tokens is not None
                and estimate_messages_tokens(messages) > self.compact_threshold_tokens
            ):
                messages, stats = compact_messages(
                    messages,
                    max_context_tokens=self.compact_threshold_tokens,
                    keep_recent_messages=self.keep_recent_messages,
                )
                if stats.compacted:
                    compaction_count += 1
                    tokens_saved += stats.tokens_saved
                    self.store.append_event(
                        run_id,
                        "context_compacted",
                        {"turn": turn, **stats.model_dump()},
                        step_id=f"turn_{turn}",
                    )

            # 3. Call LLM with protocol-validated message history
            llm_resp = self.llm_client.chat(messages, openai_tools)
            total_prompt_tokens += llm_resp.prompt_tokens
            total_cached_tokens += llm_resp.cached_tokens
            within_tokens, budget_after = self.store.record_token_usage(
                run_id, llm_resp.total_tokens, step_id=f"turn_{turn}"
            )
            self.store.append_event(
                run_id,
                "llm_turn_recorded",
                {
                    "turn": turn,
                    "model_name": llm_resp.model_name,
                    "content": llm_resp.content,
                    "reasoning_content": llm_resp.reasoning_content,
                    "tool_calls": [tc.model_dump() for tc in llm_resp.tool_calls],
                    "usage": {
                        "prompt_tokens": llm_resp.prompt_tokens,
                        "cached_tokens": llm_resp.cached_tokens,
                        "completion_tokens": llm_resp.completion_tokens,
                        "total_tokens": llm_resp.total_tokens,
                    },
                },
                step_id=f"turn_{turn}",
            )
            messages.append(
                _format_assistant_message(
                    llm_resp.content,
                    llm_resp.tool_calls,
                    reasoning_content=llm_resp.reasoning_content,
                )
            )

            if self.fault_injector is not None:
                self.fault_injector.maybe_trigger("after_llm_turn_before_tool_exec", turn=turn)

            # Enforce hard max_tokens immediately after LLM accounting
            if not within_tokens:
                # Close emitted tool_calls before stop-loss so persisted transcript stays valid
                for tc in llm_resp.tool_calls:
                    syn = ToolResult(
                        call_id=tc.call_id,
                        tool_name=tc.tool_name,
                        ok=False,
                        error_code="MAX_TOKENS_EXCEEDED",
                        error_message="Stopped immediately due to token budget limit.",
                    )
                    self.store.append_event(
                        run_id,
                        "coding_tool_result_recorded",
                        {"turn": turn, "tool_result": syn.model_dump()},
                        step_id=f"turn_{turn}",
                    )
                    messages.append(_format_tool_message(syn))

                preserved = self._write_handoff(
                    run=run,
                    original_repo=orig_repo,
                    work_repo=work_repo,
                    output_dir=output_dir,
                    reason="MAX_TOKENS_EXCEEDED",
                    turns=turn,
                    last_error=last_error,
                )
                err = (
                    f"Budget exceeded at turn {turn}: MAX_TOKENS_EXCEEDED "
                    f"({budget_after.used_tokens}/{budget_after.max_tokens})"
                )
                self.store.update_run_status(
                    run_id,
                    RunStatus.BUDGET_EXCEEDED,
                    error=err,
                    event_type="budget_exceeded",
                    event_payload={
                        "reason": "MAX_TOKENS_EXCEEDED",
                        "turn": turn,
                        "used_tokens": budget_after.used_tokens,
                        "max_tokens": budget_after.max_tokens,
                    },
                )
                return CodingRunResult(
                    run_id=run_id,
                    status=RunStatus.BUDGET_EXCEEDED,
                    goal=run.goal,
                    repo_dir=str(orig_repo),
                    turns=turn,
                    total_tokens=budget_after.used_tokens,
                    prompt_tokens=total_prompt_tokens,
                    cached_tokens=total_cached_tokens,
                    compaction_count=compaction_count,
                    tokens_saved_by_compaction=tokens_saved,
                    healed_tool_calls=healed_calls,
                    artifacts=preserved,
                    output_dir=str(output_dir),
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                )

            # Cap container timeout to remaining run deadline if configured
            step_limits = self.limits
            if budget_after.deadline_epoch is not None:
                rem = budget_after.deadline_epoch - time.time()
                if rem <= 0.1:
                    preserved = self._write_handoff(
                        run=run,
                        original_repo=orig_repo,
                        work_repo=work_repo,
                        output_dir=output_dir,
                        reason="DEADLINE_EXCEEDED",
                        turns=turn,
                        last_error=last_error,
                    )
                    err = f"Budget exceeded at turn {turn}: DEADLINE_EXCEEDED"
                    self.store.update_run_status(
                        run_id,
                        RunStatus.BUDGET_EXCEEDED,
                        error=err,
                        event_type="budget_exceeded",
                        event_payload={"reason": "DEADLINE_EXCEEDED", "turn": turn},
                    )
                    return CodingRunResult(
                        run_id=run_id,
                        status=RunStatus.BUDGET_EXCEEDED,
                        goal=run.goal,
                        repo_dir=str(orig_repo),
                        turns=turn,
                        total_tokens=budget_after.used_tokens,
                        prompt_tokens=total_prompt_tokens,
                        cached_tokens=total_cached_tokens,
                        compaction_count=compaction_count,
                        tokens_saved_by_compaction=tokens_saved,
                        healed_tool_calls=healed_calls,
                        artifacts=preserved,
                        output_dir=str(output_dir),
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=err,
                    )
                if rem < step_limits.timeout_seconds:
                    step_limits = step_limits.model_copy(update={"timeout_seconds": rem})

            # 4. Execute emitted tool calls
            wants_finish = False
            if not llm_resp.tool_calls:
                wants_finish = True
                agent_summary = llm_resp.content
            else:
                for tc in llm_resp.tool_calls:
                    res = self.tools.execute(
                        tc,
                        repo_dir=work_repo,
                        run_id=run_id,
                        step_id=f"turn_{turn}_{tc.tool_name}",
                        limits=step_limits,
                        external_tests_dir=hidden_dir if self.external_pytest_feedback else None,
                    )
                    # Global stuck-loop steering guard across turns (resets after any file edit)
                    if tc.tool_name in ("list_files", "read_file", "grep_code", "run_pytest"):
                        sig = f"{tc.tool_name}:{json.dumps(tc.arguments, sort_keys=True)}"
                        if sig in seen_readonly_sigs:
                            nudge = (
                                "\n\n[Loop Guard] You already ran this exact call since the last "
                                "edit. Do NOT repeat it—proceed to `edit_file`, `write_file`, "
                                "`run_pytest({})`, or `finish`."
                            )
                            if res.ok:
                                res = res.model_copy(update={"output": f"{res.output}{nudge}"})
                            else:
                                err_base = res.error_message or res.output
                                res = res.model_copy(
                                    update={"error_message": f"{err_base}{nudge}"}
                                )
                        seen_readonly_sigs.add(sig)
                    elif tc.tool_name in ("edit_file", "write_file") and res.ok:
                        seen_readonly_sigs.clear()

                    self.store.append_event(
                        run_id,
                        "coding_tool_result_recorded",
                        {"turn": turn, "tool_result": res.model_dump()},
                        step_id=f"turn_{turn}",
                    )
                    messages.append(_format_tool_message(res))
                    if not res.ok:
                        last_error = res.error_message or res.output
                    if tc.tool_name == "finish" and res.ok:
                        wants_finish = True
                        agent_summary = res.output

            if self.fault_injector is not None:
                self.fault_injector.maybe_trigger("after_tool_exec_before_next_turn", turn=turn)

            # 5. If agent declared completion, run host-side anti-tamper hidden-test verification
            if wants_finish:
                is_django_runner = (work_repo / "tests" / "runtests.py").is_file()
                ver = self.verifier.verify(
                    original_repo=orig_repo,
                    modified_repo=work_repo,
                    run_id=run_id,
                    hidden_tests_dir=hidden_dir,
                    require_non_empty_patch=True,
                    run_public_tests=self.run_public_tests_in_verify and not is_django_runner,
                )
                final_verification = ver
                if ver.passed:
                    self.store.append_event(
                        run_id,
                        "coding_verification_passed",
                        {
                            "turn": turn,
                            "changed_files": ver.changed_files,
                            "patch_sha256": ver.patch_sha256,
                        },
                    )
                    self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)
                    budget_now = self.store.get_budget(run_id)
                    total_toks = budget_now.used_tokens if budget_now else 0
                    published = self._publish_coding_artifacts(
                        run_id=run_id,
                        output_dir=output_dir,
                        verification=ver,
                        messages=messages,
                        turns=turn,
                        total_tokens=total_toks,
                        compaction_count=compaction_count,
                        healed_calls=healed_calls,
                        summary_note=agent_summary,
                    )
                    self.store.record_published_artifacts(run_id, published)

                    if self.fault_injector is not None:
                        self.fault_injector.maybe_trigger(
                            "after_publish_before_run_commit", turn=turn
                        )

                    self.store.update_run_status(
                        run_id,
                        RunStatus.SUCCEEDED,
                        error=None,
                        event_type="run_succeeded",
                        event_payload={"output_dir": str(output_dir), "turns": turn},
                    )
                    result = CodingRunResult(
                        run_id=run_id,
                        status=RunStatus.SUCCEEDED,
                        goal=run.goal,
                        repo_dir=str(orig_repo),
                        turns=turn,
                        total_tokens=total_toks,
                        prompt_tokens=total_prompt_tokens,
                        cached_tokens=total_cached_tokens,
                        compaction_count=compaction_count,
                        tokens_saved_by_compaction=tokens_saved,
                        healed_tool_calls=healed_calls,
                        verification=ver,
                        artifacts=published,
                        output_dir=str(output_dir),
                        duration_ms=int((time.monotonic() - started) * 1000),
                    )
                    _atomic_write_text(
                        output_dir / "run_result.json", result.model_dump_json(indent=2) + "\n"
                    )
                    return result

                # Verification failed -> feed sanitized feedback back for self-repair (no leaks!)
                self.store.append_event(
                    run_id,
                    "coding_verification_failed",
                    {
                        "turn": turn,
                        "tampering_detected": ver.tampering_detected,
                        "public_ok": ver.public_tests_passed,
                        "hidden_ok": ver.hidden_tests_passed,
                        "errors": ver.errors,
                    },
                )
                if ver.tampering_detected:
                    feedback = (
                        "Host verification REJECTED: protected test files were modified. "
                        "Do not modify tests; fix the source code instead."
                    )
                elif not ver.public_tests_passed:
                    feedback = (
                        "Host verification failed on public tests:\n"
                        f"{ver.public_output[:2000]}\nPlease inspect and fix the remaining failure."
                    )
                else:
                    feedback = (
                        "Public tests passed, but host-side hidden edge-case verification failed. "
                        "Check boundary conditions, invalid inputs, and general behavior without "
                        "hardcoding test outputs."
                    )
                last_error = feedback
                self.store.append_event(
                    run_id,
                    "react_feedback_recorded",
                    {"turn": turn, "content": feedback},
                    step_id=f"turn_{turn}",
                )
                messages.append({"role": "user", "content": feedback})

        # End-of-budget final verification (SWE-agent standard): evaluate any non-empty patch
        # even if the model reached max_turns without invoking `finish`.
        end_patch = extract_unified_patch(orig_repo, work_repo)
        if end_patch.patch_text.strip():
            ver = self.verifier.verify(
                original_repo=orig_repo,
                modified_repo=work_repo,
                run_id=run_id,
                hidden_tests_dir=hidden_dir,
                require_non_empty_patch=True,
                run_public_tests=self.run_public_tests_in_verify,
            )
            final_verification = ver
            if ver.passed:
                self.store.append_event(
                    run_id,
                    "coding_verification_passed",
                    {
                        "turn": turn,
                        "end_of_budget_eval": True,
                        "changed_files": ver.changed_files,
                        "patch_sha256": ver.patch_sha256,
                    },
                )
                self._assert_lease_held(run_id, worker_id, lease_epoch, heartbeat)
                budget_now = self.store.get_budget(run_id)
                total_toks = budget_now.used_tokens if budget_now else 0
                published = self._publish_coding_artifacts(
                    run_id=run_id,
                    output_dir=output_dir,
                    verification=ver,
                    messages=messages,
                    turns=turn,
                    total_tokens=total_toks,
                    compaction_count=compaction_count,
                    healed_calls=healed_calls,
                    summary_note="Verified automatically at end of turn budget.",
                )
                self.store.record_published_artifacts(run_id, published)
                self.store.update_run_status(
                    run_id,
                    RunStatus.SUCCEEDED,
                    error=None,
                    event_type="run_succeeded",
                    event_payload={"output_dir": str(output_dir), "turns": turn},
                )
                result = CodingRunResult(
                    run_id=run_id,
                    status=RunStatus.SUCCEEDED,
                    goal=run.goal,
                    repo_dir=str(orig_repo),
                    turns=turn,
                    total_tokens=total_toks,
                    prompt_tokens=total_prompt_tokens,
                    cached_tokens=total_cached_tokens,
                    compaction_count=compaction_count,
                    tokens_saved_by_compaction=tokens_saved,
                    healed_tool_calls=healed_calls,
                    verification=ver,
                    artifacts=published,
                    output_dir=str(output_dir),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                _atomic_write_text(
                    output_dir / "run_result.json", result.model_dump_json(indent=2) + "\n"
                )
                return result

        # Exhausted max_turns without passing verification
        budget_end = self.store.get_budget(run_id)
        err = f"Coding task did not pass verification within max_turns={self.max_turns}."
        self.store.update_run_status(
            run_id,
            RunStatus.FAILED,
            error=err,
            event_type="run_failed",
            event_payload={"turns": turn, "error": err},
        )
        return CodingRunResult(
            run_id=run_id,
            status=RunStatus.FAILED,
            goal=run.goal,
            repo_dir=str(orig_repo),
            turns=turn,
            total_tokens=budget_end.used_tokens if budget_end else 0,
            prompt_tokens=total_prompt_tokens,
            cached_tokens=total_cached_tokens,
            compaction_count=compaction_count,
            tokens_saved_by_compaction=tokens_saved,
            healed_tool_calls=healed_calls,
            verification=final_verification,
            output_dir=str(output_dir),
            duration_ms=int((time.monotonic() - started) * 1000),
            error=err,
        )
