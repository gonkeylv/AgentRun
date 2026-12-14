"""3-Way A/B/C Controlled Ablation on REAL SWE-bench_Verified Multi-File Open-Source Repos.

Evaluates three groups on the gold_patch-validated subset of official `SWE-bench_Verified`
tasks (`django/django` 39 tasks + `sympy/sympy` 12 tasks = 51 thousand-file GitHub issues):
- Group A (`miniswe`): Official `SWE-agent/mini-swe-agent v2.4.6` (raw Bash inside Docker).
- Group B (`agentrun`): Standalone `AgentRun` (structured tools + AST guard, no CodeAtlas).
- Group C (`agentrun_codeatlas`): `AgentRun` + real host-mediated read-only `CodeAtlas v0.21`
  hybrid code retrieval (Tree-sitter + BM25 + Vector + Call-Graph RRF), keeping Docker
  strictly `--network none`.

All three groups share the exact same `base_commit`, `problem_statement`, Docker image
(`agentrun-swebench:latest`), `max_steps`, OpenAI-compatible LLM, and official `test_patch`
evaluator. Supports per-group independent `--resume` checkpointing.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any

import httpx

from agentrun.codeatlas_tool import CodeAtlasGatewayTool
from agentrun.coding_tools import extract_unified_patch
from agentrun.llm_client import OpenAICompatToolClient
from agentrun.models import SandboxLimits
from agentrun.react_runner import CodingReActRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore
from bench.validate_swebench_subset import (
    REPO_LOCAL_DIR,
    _apply_patch,
    _export_commit,
    _run_test_in_sandbox,
)

ALL_GROUPS = ("miniswe", "agentrun", "agentrun_codeatlas")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LocalCodeAtlasServer:
    """Manage a real CodeAtlas v0.21 FastAPI host process for Group C."""

    def __init__(
        self,
        *,
        codeatlas_bin: Path,
        state_dir: Path,
        embedding_provider: str = "hashing",
        ollama_url: str = "http://172.21.32.1:11434",
    ) -> None:
        self.codeatlas_bin = codeatlas_bin
        self.state_dir = state_dir
        self.embedding_provider = embedding_provider
        self.ollama_url = ollama_url
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._proc: subprocess.Popen[str] | None = None

    def start(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["CODEATLAS_STATE_DIR"] = str(self.state_dir)
        env["CODEATLAS_EMBEDDING_PROVIDER"] = self.embedding_provider
        if self.embedding_provider == "ollama":
            env["CODEATLAS_EMBEDDING_BASE_URL"] = self.ollama_url
        self._proc = subprocess.Popen(
            [
                str(self.codeatlas_bin),
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            try:
                r = httpx.get(f"{self.base_url}/health", timeout=2.0)
                if r.status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.3)
        raise RuntimeError(f"CodeAtlas server failed to become healthy on {self.base_url}")

    def index_repo(self, repo_path: Path) -> tuple[int, dict[str, Any]]:
        t0 = time.monotonic()
        r = httpx.post(
            f"{self.base_url}/index",
            json={"repository": str(repo_path.resolve())},
            timeout=180.0,
        )
        r.raise_for_status()
        return int((time.monotonic() - t0) * 1000), dict(r.json())

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        self._proc = None


_PATCH_PATH_RE = re.compile(r"^(?:--- a/|\+\+\+ b/)(.+)$", flags=re.MULTILINE)


def _extract_patch_paths(patch_text: str) -> list[str]:
    paths: list[str] = []
    for m in _PATCH_PATH_RE.finditer(patch_text):
        rel = m.group(1).strip()
        if rel and rel != "/dev/null" and rel not in paths:
            paths.append(rel)
    return paths


def _evaluate_swebench_patch(
    *,
    local_git_repo: Path,
    base_commit: str,
    base_repo: Path,
    agent_patch_text: str,
    official_test_patch: str,
    test_cmd: list[str],
    pythonpath: str,
    run_id: str,
    eval_dir: Path,
    modified_test_files: list[str] | None = None,
) -> tuple[bool, bool, bool, str | None]:
    """Dual-metric SWE-bench evaluation matching Princeton's official harness + Strict CI check.

    Returns `(official_passed, strict_ci_passed, had_test_patch_conflict, error)`.
    Matches Princeton's official SWE-bench harness by resetting any files touched by
    `official_test_patch` back to `base_commit` before applying `official_test_patch`,
    while also auditing whether the raw agent patch conflicted with or modified tests.
    """
    if not agent_patch_text.strip():
        return False, False, False, "Empty patch: agent made no source edits."

    snap = eval_dir / f"eval_{run_id}"
    if snap.exists():
        shutil.rmtree(snap)
    if not _export_commit(local_git_repo, base_commit, snap):
        return False, False, False, "Failed to export base_commit for evaluation."
    if not _apply_patch(snap, agent_patch_text):
        shutil.rmtree(snap, ignore_errors=True)
        return False, False, False, "Agent patch failed clean git apply onto base_commit."

    # Audit Strict CI compatibility before Princeton official test-file reset
    check_proc = subprocess.run(
        ["git", "apply", "--check", "--whitespace=nowarn", "-"],
        cwd=str(snap),
        input=official_test_patch,
        text=True,
        capture_output=True,
        check=False,
    )
    had_conflict = check_proc.returncode != 0

    # Princeton official SWE-bench harness: reset test_patch target files back to base_commit
    for rel in _extract_patch_paths(official_test_patch):
        src_f = base_repo / rel
        dst_f = snap / rel
        if src_f.is_file():
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)
        elif dst_f.exists():
            dst_f.unlink()

    if not _apply_patch(snap, official_test_patch):
        shutil.rmtree(snap, ignore_errors=True)
        return False, False, True, "Official test_patch failed to apply even after reset."

    try:
        ok, rc, tail = _run_test_in_sandbox(
            sandbox=DockerSandbox(),
            work_dir=snap,
            cmd=test_cmd,
            pythonpath=pythonpath,
            run_id=run_id,
            step_id="official_eval",
            timeout_s=60.0,
        )
        strict_ok = ok and (not had_conflict) and (not (modified_test_files or []))
        if ok:
            return True, strict_ok, had_conflict, None
        return (
            False,
            False,
            had_conflict,
            f"Official SWE-bench tests failed (rc={rc}): {tail[:180]}",
        )
    finally:
        shutil.rmtree(snap, ignore_errors=True)


def _run_agentrun_swebench(
    *,
    task: dict[str, Any],
    full_row: dict[str, Any],
    base_repo: Path,
    local_git_repo: Path,
    work_dir: Path,
    base_url: str,
    model: str,
    max_steps: int,
    disable_thinking: bool,
    codeatlas_url: str | None = None,
    codeatlas_index_ms: int = 0,
    group_tag: str = "ar",
) -> dict[str, Any]:
    iid = task["instance_id"]
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:32]
    data_dir = work_dir / f"{group_tag}_data"
    out_dir = work_dir / f"{group_tag}_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    limits = SandboxLimits(
        image="agentrun-swebench:latest",
        memory="1024m",
        cpus="1.5",
        pids_limit=256,
        timeout_seconds=45.0,
        max_output_bytes=16384,
    )
    sandbox = DockerSandbox(default_limits=limits)
    client = OpenAICompatToolClient(
        base_url=base_url,
        model=model,
        timeout_seconds=120.0,
        disable_thinking=disable_thinking,
    )
    gateway = (
        CodeAtlasGatewayTool(
            base_url=codeatlas_url,
            default_repository=str(base_repo.resolve()),
        )
        if codeatlas_url
        else None
    )
    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=client,
        work_root=data_dir / "workspaces",
        limits=limits,
        max_turns=max_steps,
        compact_threshold_tokens=64000,
        protect_tests=True,
        codeatlas_gateway=gateway,
        run_public_tests_in_verify=False,
    )
    nav_hint = (
        "Start by calling `codeatlas_search` (hybrid BM25 + vector + call-graph search) "
        "to pinpoint the exact files, symbols, and line numbers related to the issue, then "
        "inspect with `read_file`, fix with `edit_file`, verify with `run_pytest`, and `finish`."
        if gateway is not None
        else "Use `grep_code` / `list_files` / `read_file` to locate the relevant source files, "
        "fix the root cause cleanly with `edit_file`, run targeted existing tests with "
        "`run_pytest`, and call `finish` when done."
    )
    goal = (
        f"Resolve this real GitHub issue in `{task['repo']}`:\n\n"
        f"{full_row['problem_statement']}\n\n{nav_hint}"
    )
    run_id, _ = runner.submit(
        repo_dir=base_repo,
        goal=goal,
        output_dir=out_dir,
        request_key=f"swe-{group_tag}-{safe_id}",
        max_calls=max_steps + 4,
        max_tokens=700000,
    )
    t0 = time.monotonic()
    try:
        res = runner.execute_run(run_id)
        codeatlas_calls = sum(
            1
            for ev in store.list_events(run_id)
            if ev.event_type == "coding_tool_result_recorded"
            and (ev.payload.get("tool_result") or {}).get("tool_name") == "codeatlas_search"
        )
        patch_file = out_dir / "solution.patch"
        mod_tests: list[str] = []
        if patch_file.is_file():
            patch_text = patch_file.read_text(encoding="utf-8")
        else:
            run_rec = store.get_run(run_id)
            work_repo = Path(run_rec.work_dir) / "repo" if run_rec else base_repo
            ps = extract_unified_patch(base_repo, work_repo)
            patch_text = ps.patch_text
            mod_tests = ps.modified_test_files

        passed, strict_passed, had_conflict, eval_err = _evaluate_swebench_patch(
            local_git_repo=local_git_repo,
            base_commit=task["base_commit"],
            base_repo=base_repo,
            agent_patch_text=patch_text,
            official_test_patch=full_row["test_patch"],
            test_cmd=task["test_cmd"],
            pythonpath=task["pythonpath"],
            run_id=f"ev-{group_tag}-{safe_id}",
            eval_dir=work_dir,
            modified_test_files=mod_tests,
        )
        out = {
            "passed": passed,
            "strict_ci_passed": strict_passed,
            "test_patch_conflict": had_conflict,
            "modified_test_files": mod_tests,
            "status": "succeeded" if passed else res.status.value,
            "turns": res.turns,
            "total_tokens": res.total_tokens,
            "prompt_tokens": res.prompt_tokens,
            "cached_tokens": res.cached_tokens,
            "completion_tokens": max(0, res.total_tokens - res.prompt_tokens),
            "compactions": res.compaction_count,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": None if passed else (eval_err or res.error),
        }
        if gateway is not None:
            out["codeatlas_calls"] = codeatlas_calls
            out["codeatlas_index_ms"] = codeatlas_index_ms
        return out
    except Exception as exc:
        out = {
            "passed": False,
            "status": "error",
            "turns": 0,
            "total_tokens": 0,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "compactions": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }
        if gateway is not None:
            out["codeatlas_calls"] = 0
            out["codeatlas_index_ms"] = codeatlas_index_ms
        return out


def _run_miniswe_swebench(
    *,
    task: dict[str, Any],
    full_row: dict[str, Any],
    base_repo: Path,
    local_git_repo: Path,
    work_dir: Path,
    miniswe_python: Path,
    helper_script: Path,
    base_url: str,
    model: str,
    max_steps: int,
    disable_thinking: bool,
) -> dict[str, Any]:
    iid = task["instance_id"]
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:32]
    ms_repo = work_dir / "ms_repo"
    if ms_repo.exists():
        shutil.rmtree(ms_repo)
    shutil.copytree(base_repo, ms_repo, symlinks=True)

    prompt_file = work_dir / "ms_prompt.txt"
    prompt_file.write_text(
        f"Resolve this real GitHub issue in `{task['repo']}`:\n\n{full_row['problem_statement']}",
        encoding="utf-8",
    )
    res_json = work_dir / "ms_result.json"

    cmd = [
        str(miniswe_python),
        str(helper_script),
        "--work-repo",
        str(ms_repo),
        "--prompt-file",
        str(prompt_file),
        "--result-json",
        str(res_json),
        "--llm-base-url",
        base_url,
        "--llm-model",
        model,
        "--step-limit",
        str(max_steps),
        "--docker-image",
        "agentrun-swebench:latest",
    ]
    if disable_thinking:
        cmd.append("--disable-thinking")

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            env=dict(os.environ),
            capture_output=True,
            text=True,
            timeout=420,
            check=False,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        raw = json.loads(res_json.read_text(encoding="utf-8")) if res_json.is_file() else {}
        ps = extract_unified_patch(base_repo, ms_repo)
        patch_text = ps.patch_text

        passed, strict_passed, had_conflict, eval_err = _evaluate_swebench_patch(
            local_git_repo=local_git_repo,
            base_commit=task["base_commit"],
            base_repo=base_repo,
            agent_patch_text=patch_text,
            official_test_patch=full_row["test_patch"],
            test_cmd=task["test_cmd"],
            pythonpath=task["pythonpath"],
            run_id=f"ev-ms-{safe_id}",
            eval_dir=work_dir,
            modified_test_files=ps.modified_test_files,
        )
        err = raw.get("error") or eval_err or f"exit={proc.returncode}"
        return {
            "passed": passed,
            "strict_ci_passed": strict_passed,
            "test_patch_conflict": had_conflict,
            "modified_test_files": ps.modified_test_files,
            "status": "succeeded" if passed else (raw.get("status") or "failed"),
            "exit_status": raw.get("exit_status") or "",
            "steps": int(raw.get("steps") or 0),
            "prompt_tokens": int(raw.get("prompt_tokens") or 0),
            "cached_tokens": int(raw.get("cached_tokens") or 0),
            "completion_tokens": int(raw.get("completion_tokens") or 0),
            "total_tokens": int(raw.get("total_tokens") or 0),
            "duration_ms": int(raw.get("duration_ms") or duration_ms),
            "error": None if passed else err,
        }
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "status": "timeout",
            "exit_status": "Timeout",
            "steps": 0,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": "mini-swe-agent timed out after 420s.",
        }


def _needs_retry(
    res: dict[str, Any] | None, *, group: str, recheck_conflicts: bool = False
) -> bool:
    if res is None:
        return True
    if res.get("passed"):
        return False
    err = str(res.get("error") or "").lower()
    if recheck_conflicts and "conflicted" in err:
        return True
    if any(tok in err for tok in ("1113", "429", "timed out", "ratelimit")):
        return True
    step_key = "steps" if group == "miniswe" else "turns"
    return int(res.get(step_key) or 0) == 0


def _summarize_group(rows: list[dict[str, Any]], group: str) -> dict[str, Any]:
    present = [r[group] for r in rows if r.get(group)]
    n = len(present)
    passed = sum(1 for x in present if x.get("passed"))
    strict_passed = sum(
        1
        for x in present
        if (
            x["strict_ci_passed"]
            if "strict_ci_passed" in x
            else (bool(x.get("passed")) and not bool(x.get("test_patch_conflict")))
        )
    )
    conflicts = sum(
        1
        for x in present
        if bool(x.get("test_patch_conflict"))
        or "conflicted" in str(x.get("error") or "").lower()
    )
    touched_tests = sum(
        1
        for x in present
        if bool(x.get("modified_test_files"))
        or bool(x.get("test_patch_conflict"))
        or "conflicted" in str(x.get("error") or "").lower()
    )
    prompt_t = sum(int(x.get("prompt_tokens") or 0) for x in present)
    cached_t = sum(int(x.get("cached_tokens") or 0) for x in present)
    comp_t = sum(
        int(
            x.get("completion_tokens")
            or max(0, int(x.get("total_tokens") or 0) - int(x.get("prompt_tokens") or 0))
        )
        for x in present
    )
    total_t = sum(int(x.get("total_tokens") or 0) for x in present)
    step_key = "steps" if group == "miniswe" else "turns"
    passed_steps = [int(x.get(step_key) or 0) for x in present if x.get("passed")]
    out: dict[str, Any] = {
        "evaluated": n,
        "passed": passed,
        "pass_rate_pct": round((passed / n) * 100.0, 2) if n else 0.0,
        "strict_ci_passed": strict_passed,
        "strict_ci_pass_rate_pct": round((strict_passed / n) * 100.0, 2) if n else 0.0,
        "test_patch_conflicts": conflicts,
        "modified_test_runs": touched_tests,
        "avg_steps_all": round(sum(int(x.get(step_key) or 0) for x in present) / n, 2)
        if n
        else 0.0,
        "avg_steps_passed": (
            round(sum(passed_steps) / len(passed_steps), 2) if passed_steps else 0.0
        ),
        "prompt_tokens": prompt_t,
        "cached_tokens": cached_t,
        "completion_tokens": comp_t,
        "total_tokens": total_t,
        "prompt_cache_hit_pct": round((cached_t / prompt_t) * 100.0, 2) if prompt_t else 0.0,
        "avg_duration_ms": (
            round(sum(int(x.get("duration_ms") or 0) for x in present) / n, 1) if n else 0.0
        ),
    }
    if group == "agentrun_codeatlas":
        out["total_codeatlas_calls"] = sum(int(x.get("codeatlas_calls") or 0) for x in present)
        out["avg_codeatlas_index_ms"] = (
            round(sum(int(x.get("codeatlas_index_ms") or 0) for x in present) / n, 1) if n else 0.0
        )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="3-Way A/B/C Ablation on curated SWE-bench_Verified pure-Python repos."
    )
    parser.add_argument(
        "--subset-json", default="docs/benchmarks/swebench_verified_subset.json"
    )
    parser.add_argument(
        "--full-dataset",
        default=str(Path.home() / "swebench-repos" / "swebench_verified_500.json"),
    )
    parser.add_argument("--repos-root", default=str(Path.home() / "swebench-repos"))
    parser.add_argument(
        "--miniswe-python",
        default=str(Path.home() / ".venvs" / "miniswe" / "bin" / "python"),
    )
    parser.add_argument(
        "--codeatlas-bin",
        default=str(Path.home() / ".venvs" / "codeatlas" / "bin" / "codeatlas"),
    )
    parser.add_argument(
        "--codeatlas-embedding-provider",
        default="hashing",
        choices=["hashing", "ollama"],
    )
    parser.add_argument("--ollama-url", default="http://172.21.32.1:11434")
    parser.add_argument(
        "--groups",
        nargs="+",
        default=list(ALL_GROUPS),
        choices=list(ALL_GROUPS),
    )
    parser.add_argument("--llm-base-url", default="https://api.deepseek.com/v1")
    parser.add_argument("--llm-model", default="deepseek-flash")
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--limit", type=int, default=51)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--pause-seconds", type=float, default=0.5)
    parser.add_argument("--off-peak-only", action="store_true")
    parser.add_argument("--recheck-conflicts", action="store_true")
    parser.add_argument("--disable-thinking", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output-json", required=True)
    args = parser.parse_args()

    subset = json.loads(Path(args.subset_json).read_text(encoding="utf-8"))
    full_rows = {
        r["instance_id"]: r
        for r in json.loads(Path(args.full_dataset).read_text(encoding="utf-8"))
    }
    repos_root = Path(args.repos_root).expanduser()
    ms_py = Path(args.miniswe_python).expanduser()
    ca_bin = Path(args.codeatlas_bin).expanduser()
    helper_script = (Path(__file__).resolve().parent / "_run_miniswe_single.py").resolve()
    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    active_groups = tuple(args.groups)

    # Interleave django & sympy tasks so any --limit slice covers both repos evenly
    by_r: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in subset["tasks"]:
        by_r[t["repo"]].append(t)
    ordered: list[dict[str, Any]] = []
    repo_keys = sorted(by_r.keys())
    max_len = max((len(v) for v in by_r.values()), default=0)
    for i in range(max_len):
        for rk in repo_keys:
            if i < len(by_r[rk]):
                ordered.append(by_r[rk][i])
    tasks = ordered[: args.limit]

    completed_by_id: dict[str, dict[str, Any]] = {}
    if args.resume and out_path.is_file():
        prev = json.loads(out_path.read_text(encoding="utf-8"))
        for item in prev.get("tasks", []):
            completed_by_id[item["instance_id"]] = item

    t_all = time.monotonic()

    def _build_report(rows: list[dict[str, Any]], wall_s: float, leaked: int) -> dict[str, Any]:
        rows_s = sorted(rows, key=lambda r: r["instance_id"])
        repo_bk: dict[str, dict[str, Any]] = {}
        for rk in sorted({r["repo"] for r in rows_s}):
            sub = [r for r in rows_s if r["repo"] == rk]
            repo_bk[rk] = {
                "total": len(sub),
                **{
                    f"{g}_passed": sum(1 for r in sub if (r.get(g) or {}).get("passed"))
                    for g in ALL_GROUPS
                },
            }
        return {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "platform": platform.platform(),
            "benchmark": "SWE-bench_Verified (Gold-Patch Validated Pure-Python Subset)",
            "model": args.llm_model,
            "codeatlas_embedding_provider": args.codeatlas_embedding_provider,
            "max_steps": args.max_steps,
            "groups": list(ALL_GROUPS),
            "evaluation_mode": "dual_metric_princeton_official_and_strict_ci",
            "total_tasks": len(rows_s),
            "wall_seconds": wall_s,
            "leaked_containers": leaked,
            "summary": {g: _summarize_group(rows_s, g) for g in ALL_GROUPS},
            "repo_breakdown": repo_bk,
            "tasks": rows_s,
        }

    def _in_peak_buffer_bj() -> bool:
        """Return True within 6 min before or during DeepSeek Mon-Fri peak hours (Beijing Time)."""
        bj = datetime.now(UTC) + timedelta(hours=8)
        if bj.weekday() >= 5:
            return False
        mins = bj.hour * 60 + bj.minute
        return (8 * 60 + 54 <= mins < 12 * 60) or (13 * 60 + 54 <= mins < 18 * 60)

    n_workers = max(1, int(args.workers))
    save_lock = Lock()
    progress_done = [
        sum(
            1
            for t in tasks
            if not any(
                _needs_retry(
                    (completed_by_id.get(t["instance_id"]) or {}).get(g),
                    group=g,
                    recheck_conflicts=args.recheck_conflicts,
                )
                for g in active_groups
            )
        )
    ]

    with tempfile.TemporaryDirectory(prefix="agentrun-swebench-abc-") as raw_td:
        base_td = Path(raw_td)

        def _persist_row(iid: str, row_snapshot: dict[str, Any]) -> None:
            with save_lock:
                completed_by_id[iid] = dict(row_snapshot)
                snap = _build_report(
                    list(completed_by_id.values()),
                    wall_s=round(time.monotonic() - t_all, 2),
                    leaked=0,
                )
                tmp_out = out_path.with_suffix(".json.tmp")
                tmp_out.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp_out, out_path)

        def _run_one_task(task: dict[str, Any]) -> None:
            iid = task["instance_id"]
            if args.off_peak_only and _in_peak_buffer_bj():
                return
            with save_lock:
                row = dict(completed_by_id.get(iid) or {})
            row["instance_id"] = iid
            row["repo"] = task["repo"]
            row["difficulty"] = task["difficulty"]

            need_any = any(
                _needs_retry(
                    row.get(g), group=g, recheck_conflicts=args.recheck_conflicts
                )
                for g in active_groups
            )
            if not need_any:
                return

            full_row = full_rows[iid]
            local_git_repo = repos_root / REPO_LOCAL_DIR[task["repo"]]
            ex_td = base_td / re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:40]
            base_repo = ex_td / "base_repo"
            try:
                if not _export_commit(local_git_repo, task["base_commit"], base_repo):
                    return

                if "miniswe" in active_groups and _needs_retry(
                    row.get("miniswe"),
                    group="miniswe",
                    recheck_conflicts=args.recheck_conflicts,
                ):
                    if args.off_peak_only and _in_peak_buffer_bj():
                        return
                    row["miniswe"] = _run_miniswe_swebench(
                        task=task,
                        full_row=full_row,
                        base_repo=base_repo,
                        local_git_repo=local_git_repo,
                        work_dir=ex_td,
                        miniswe_python=ms_py,
                        helper_script=helper_script,
                        base_url=args.llm_base_url,
                        model=args.llm_model,
                        max_steps=args.max_steps,
                        disable_thinking=args.disable_thinking,
                    )
                    _persist_row(iid, row)
                    if args.pause_seconds > 0:
                        time.sleep(args.pause_seconds)

                if "agentrun" in active_groups and _needs_retry(
                    row.get("agentrun"), group="agentrun"
                ):
                    if args.off_peak_only and _in_peak_buffer_bj():
                        return
                    row["agentrun"] = _run_agentrun_swebench(
                        task=task,
                        full_row=full_row,
                        base_repo=base_repo,
                        local_git_repo=local_git_repo,
                        work_dir=ex_td,
                        base_url=args.llm_base_url,
                        model=args.llm_model,
                        max_steps=args.max_steps,
                        disable_thinking=args.disable_thinking,
                        codeatlas_url=None,
                        group_tag="ar",
                    )
                    _persist_row(iid, row)
                    if args.pause_seconds > 0:
                        time.sleep(args.pause_seconds)

                if "agentrun_codeatlas" in active_groups and _needs_retry(
                    row.get("agentrun_codeatlas"), group="agentrun_codeatlas"
                ):
                    if args.off_peak_only and _in_peak_buffer_bj():
                        return
                    # Fresh per-task CodeAtlas instance avoids multi-repo state/memory bloat
                    ca_srv = _LocalCodeAtlasServer(
                        codeatlas_bin=ca_bin,
                        state_dir=ex_td / "ca_state",
                        embedding_provider=args.codeatlas_embedding_provider,
                        ollama_url=args.ollama_url,
                    )
                    try:
                        ca_srv.start()
                        idx_ms, _ = ca_srv.index_repo(base_repo)
                        row["agentrun_codeatlas"] = _run_agentrun_swebench(
                            task=task,
                            full_row=full_row,
                            base_repo=base_repo,
                            local_git_repo=local_git_repo,
                            work_dir=ex_td,
                            base_url=args.llm_base_url,
                            model=args.llm_model,
                            max_steps=args.max_steps,
                            disable_thinking=args.disable_thinking,
                            codeatlas_url=ca_srv.base_url,
                            codeatlas_index_ms=idx_ms,
                            group_tag="ca",
                        )
                    except Exception as exc:
                        row["agentrun_codeatlas"] = {
                            "passed": False,
                            "status": "error",
                            "turns": 0,
                            "total_tokens": 0,
                            "prompt_tokens": 0,
                            "cached_tokens": 0,
                            "completion_tokens": 0,
                            "compactions": 0,
                            "duration_ms": 0,
                            "codeatlas_calls": 0,
                            "codeatlas_index_ms": 0,
                            "error": f"CodeAtlas setup/index failed: {exc}",
                        }
                    finally:
                        ca_srv.stop()
                    _persist_row(iid, row)
                    if args.pause_seconds > 0:
                        time.sleep(args.pause_seconds)

                with save_lock:
                    progress_done[0] += 1
                    ms_s = (
                        "PASS" if (row.get("miniswe") or {}).get("passed") else "FAIL"
                    )
                    ar_s = (
                        "PASS" if (row.get("agentrun") or {}).get("passed") else "FAIL"
                    )
                    ca_s = (
                        "PASS"
                        if (row.get("agentrun_codeatlas") or {}).get("passed")
                        else "FAIL"
                    )
                    print(
                        f"[SWE-ABC {progress_done[0]:02d}/{len(tasks)}] {iid:28s} | "
                        f"mini-swe={ms_s} | AgentRun={ar_s} | AgentRun+CodeAtlas={ca_s}",
                        flush=True,
                    )
            finally:
                shutil.rmtree(ex_td, ignore_errors=True)

        if n_workers == 1:
            for task in tasks:
                if args.off_peak_only and _in_peak_buffer_bj():
                    print(
                        "[SWE-ABC] Pausing gracefully before DeepSeek peak window.",
                        flush=True,
                    )
                    break
                _run_one_task(task)
        else:
            with ThreadPoolExecutor(max_workers=n_workers) as pool:
                futs = [pool.submit(_run_one_task, t) for t in tasks]
                for fut in futs:
                    fut.result()

    leaked = len(DockerSandbox().list_managed_containers())
    final = _build_report(
        list(completed_by_id.values()),
        wall_s=round(time.monotonic() - t_all, 2),
        leaked=leaked,
    )
    out_path.write_text(json.dumps(final, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(final["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
