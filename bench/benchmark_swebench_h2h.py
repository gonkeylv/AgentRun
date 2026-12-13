"""Head-to-Head on REAL SWE-bench_Verified Multi-File Open-Source Repositories.

Compares `AgentRun` vs Official `SWE-agent/mini-swe-agent v2.4.6` on the curated
gold_patch-validated subset of official `SWE-bench_Verified` tasks (`django/django`
and `sympy/sympy` — 51 real thousand-file open-source GitHub issues):
- Same official `problem_statement` and `base_commit` repository snapshot.
- Same shared lightweight Docker image (`agentrun-swebench:latest`, 0 heavy per-task images).
- Same `max_steps` budget and identical OpenAI-compatible LLM (DeepSeek / BigModel / OpenAI).
- Official SWE-bench evaluation: extract clean source patch -> apply onto fresh `base_commit`
  + apply official `test_patch` -> run official repo test command inside `--network none` Docker.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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


def _evaluate_swebench_patch(
    *,
    local_git_repo: Path,
    base_commit: str,
    agent_patch_text: str,
    official_test_patch: str,
    test_cmd: list[str],
    pythonpath: str,
    run_id: str,
    eval_dir: Path,
) -> tuple[bool, str | None]:
    """Official SWE-bench evaluation: fresh base_commit + agent_patch + test_patch -> sandbox."""
    if not agent_patch_text.strip():
        return False, "Empty patch: agent made no source edits."

    snap = eval_dir / f"eval_{run_id}"
    if snap.exists():
        shutil.rmtree(snap)
    if not _export_commit(local_git_repo, base_commit, snap):
        return False, "Failed to export base_commit for evaluation."
    if not _apply_patch(snap, agent_patch_text):
        return False, "Agent patch failed clean git apply onto base_commit."
    if not _apply_patch(snap, official_test_patch):
        return False, "Official test_patch conflicted with agent patch."

    ok, rc, tail = _run_test_in_sandbox(
        sandbox=DockerSandbox(),
        work_dir=snap,
        cmd=test_cmd,
        pythonpath=pythonpath,
        run_id=run_id,
        step_id="official_eval",
        timeout_s=60.0,
    )
    if ok:
        return True, None
    return False, f"Official SWE-bench tests failed (rc={rc}): {tail[:180]}"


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
    codeatlas_url: str | None,
) -> dict[str, Any]:
    iid = task["instance_id"]
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:36]
    data_dir = work_dir / "ar_data"
    out_dir = work_dir / "ar_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    limits = SandboxLimits(
        image="agentrun-swebench:latest",
        memory="1024m",
        cpus="1.5",
        pids_limit=256,
        timeout_seconds=45.0,
    )
    sandbox = DockerSandbox(default_limits=limits)
    client = OpenAICompatToolClient(
        base_url=base_url,
        model=model,
        timeout_seconds=90.0,
        disable_thinking=disable_thinking,
    )
    gateway = CodeAtlasGatewayTool(base_url=codeatlas_url) if codeatlas_url else None
    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=client,
        work_root=data_dir / "workspaces",
        limits=limits,
        max_turns=max_steps,
        compact_threshold_tokens=16000,
        protect_tests=True,
        codeatlas_gateway=gateway,
        run_public_tests_in_verify=False,
    )
    goal = (
        f"Resolve this real GitHub issue in `{task['repo']}`:\n\n"
        f"{full_row['problem_statement']}\n\n"
        "Use `grep_code` / `list_files` / `read_file` to locate the relevant source files, "
        "fix the root cause cleanly with `edit_file`, run targeted existing tests with "
        "`run_pytest`, and call `finish` when done."
    )
    run_id, _ = runner.submit(
        repo_dir=base_repo,
        goal=goal,
        output_dir=out_dir,
        request_key=f"swe-ar-{safe_id}",
        max_calls=max_steps + 4,
        max_tokens=180000,
    )
    t0 = time.monotonic()
    try:
        res = runner.execute_run(run_id)
        # Extract clean patch from AgentRun's published patch OR its final workspace repo
        patch_file = out_dir / "solution.patch"
        if patch_file.is_file():
            patch_text = patch_file.read_text(encoding="utf-8")
        else:
            run_rec = store.get_run(run_id)
            work_repo = Path(run_rec.work_dir) / "repo" if run_rec else base_repo
            patch_text = extract_unified_patch(base_repo, work_repo).patch_text

        passed, eval_err = _evaluate_swebench_patch(
            local_git_repo=local_git_repo,
            base_commit=task["base_commit"],
            agent_patch_text=patch_text,
            official_test_patch=full_row["test_patch"],
            test_cmd=task["test_cmd"],
            pythonpath=task["pythonpath"],
            run_id=f"ev-ar-{safe_id}",
            eval_dir=work_dir,
        )
        return {
            "passed": passed,
            "status": "succeeded" if passed else res.status.value,
            "turns": res.turns,
            "total_tokens": res.total_tokens,
            "prompt_tokens": res.prompt_tokens,
            "cached_tokens": res.cached_tokens,
            "compactions": res.compaction_count,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": None if passed else (eval_err or res.error),
        }
    except Exception as exc:
        return {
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
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:36]
    ms_repo = work_dir / "ms_repo"
    if ms_repo.exists():
        shutil.rmtree(ms_repo)
    shutil.copytree(base_repo, ms_repo)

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
        patch_text = extract_unified_patch(base_repo, ms_repo).patch_text

        passed, eval_err = _evaluate_swebench_patch(
            local_git_repo=local_git_repo,
            base_commit=task["base_commit"],
            agent_patch_text=patch_text,
            official_test_patch=full_row["test_patch"],
            test_cmd=task["test_cmd"],
            pythonpath=task["pythonpath"],
            run_id=f"ev-ms-{safe_id}",
            eval_dir=work_dir,
        )
        err = raw.get("error") or eval_err or f"exit={proc.returncode}"
        return {
            "passed": passed,
            "status": "succeeded" if passed else (raw.get("status") or "failed"),
            "exit_status": raw.get("exit_status") or "",
            "steps": int(raw.get("steps") or 0),
            "prompt_tokens": int(raw.get("prompt_tokens") or 0),
            "cached_tokens": int(raw.get("cached_tokens") or 0),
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Head-to-Head on curated SWE-bench_Verified pure-Python repos."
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
    parser.add_argument("--llm-base-url", default="https://api.deepseek.com/v1")
    parser.add_argument("--llm-model", default="deepseek-chat")
    parser.add_argument("--codeatlas-url", default="")
    parser.add_argument("--max-steps", type=int, default=16)
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--pause-seconds", type=float, default=1.0)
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
    helper_script = (Path(__file__).resolve().parent / "_run_miniswe_single.py").resolve()
    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Interleave django & sympy tasks so small --limit slices cover BOTH repos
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
        n = len(rows_s)
        ar_p = sum(1 for r in rows_s if r["agentrun"]["passed"])
        ms_p = sum(1 for r in rows_s if r["miniswe"]["passed"])
        ar_prompt = sum(r["agentrun"]["prompt_tokens"] for r in rows_s)
        ar_cached = sum(r["agentrun"]["cached_tokens"] for r in rows_s)
        ms_prompt = sum(r["miniswe"]["prompt_tokens"] for r in rows_s)
        ms_cached = sum(r["miniswe"]["cached_tokens"] for r in rows_s)
        return {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "platform": platform.platform(),
            "benchmark": "SWE-bench_Verified (Gold-Patch Validated Pure-Python Subset)",
            "model": args.llm_model,
            "max_steps": args.max_steps,
            "total_tasks": n,
            "wall_seconds": wall_s,
            "leaked_containers": leaked,
            "summary": {
                "agentrun_passed": ar_p,
                "agentrun_pass_rate_pct": round((ar_p / n) * 100.0, 2) if n else 0.0,
                "miniswe_passed": ms_p,
                "miniswe_pass_rate_pct": round((ms_p / n) * 100.0, 2) if n else 0.0,
                "agentrun_total_tokens": sum(r["agentrun"]["total_tokens"] for r in rows_s),
                "agentrun_prompt_cache_hit_pct": (
                    round((ar_cached / ar_prompt) * 100.0, 2) if ar_prompt else 0.0
                ),
                "miniswe_total_tokens": sum(r["miniswe"]["total_tokens"] for r in rows_s),
                "miniswe_prompt_cache_hit_pct": (
                    round((ms_cached / ms_prompt) * 100.0, 2) if ms_prompt else 0.0
                ),
            },
            "tasks": rows_s,
        }

    with tempfile.TemporaryDirectory(prefix="agentrun-swebench-h2h-") as raw_td:
        base_td = Path(raw_td)
        for idx, task in enumerate(tasks, start=1):
            iid = task["instance_id"]
            if iid in completed_by_id:
                continue
            full_row = full_rows[iid]
            local_git_repo = repos_root / REPO_LOCAL_DIR[task["repo"]]
            ex_td = base_td / re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:40]
            base_repo = ex_td / "base_repo"
            if not _export_commit(local_git_repo, task["base_commit"], base_repo):
                continue

            ar_res = _run_agentrun_swebench(
                task=task,
                full_row=full_row,
                base_repo=base_repo,
                local_git_repo=local_git_repo,
                work_dir=ex_td,
                base_url=args.llm_base_url,
                model=args.llm_model,
                max_steps=args.max_steps,
                disable_thinking=args.disable_thinking,
                codeatlas_url=args.codeatlas_url or None,
            )
            if args.pause_seconds > 0:
                time.sleep(args.pause_seconds)
            ms_res = _run_miniswe_swebench(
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
            completed_by_id[iid] = {
                "instance_id": iid,
                "repo": task["repo"],
                "difficulty": task["difficulty"],
                "agentrun": ar_res,
                "miniswe": ms_res,
            }
            print(
                f"[SWE-H2H {idx:02d}/{len(tasks)}] {iid:28s} | "
                f"AgentRun={'PASS' if ar_res['passed'] else 'FAIL'} ({ar_res['turns']}t) | "
                f"mini-swe={'PASS' if ms_res['passed'] else 'FAIL'} ({ms_res['steps']}s)",
                flush=True,
            )
            snap = _build_report(
                list(completed_by_id.values()),
                wall_s=round(time.monotonic() - t_all, 2),
                leaked=0,
            )
            out_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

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
