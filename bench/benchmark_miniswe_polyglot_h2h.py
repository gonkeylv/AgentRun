"""Fair Same-Species Head-to-Head: AgentRun vs Official SWE-agent/mini-swe-agent.

Evaluates both pure-Python autonomous Docker Coding Agents on all 34 official Python
exercises from `Aider-AI/polyglot-benchmark` under identical rules:
- Same 34 official Exercism Python exercises (`.meta/` stripped; `*_test.py` held out).
- Same Docker image (`agentrun-sandbox:latest`, 197 MB, offline pytest).
- Same step budget (`max_turns=10` for AgentRun, `step_limit=10` for mini-swe-agent).
- Same OpenAI-compatible model (`temperature=0`, provider-agnostic CLI flags).
- Same isolated `:ro` `--network none` Docker `CodingVerifier` judging both final workspaces.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentrun.coding_verifier import CodingVerifier
from agentrun.llm_client import OpenAICompatToolClient
from agentrun.models import RunStatus, SandboxLimits
from agentrun.react_runner import CodingReActRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore
from bench.benchmark_polyglot_h2h import _load_exercise, _stage_clean_exercise


def _run_agentrun_on_exercise(
    *,
    ex: dict[str, Any],
    orig_repo: Path,
    tests_dir: Path,
    work_dir: Path,
    base_url: str,
    model: str,
    max_turns: int,
    disable_thinking: bool,
) -> dict[str, Any]:
    data_dir = work_dir / "agentrun_data"
    out_dir = work_dir / "agentrun_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    limits = SandboxLimits(timeout_seconds=25.0)
    sandbox = DockerSandbox(default_limits=limits)
    client = OpenAICompatToolClient(
        base_url=base_url,
        model=model,
        timeout_seconds=60.0,
        disable_thinking=disable_thinking,
    )
    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=client,
        work_root=data_dir / "workspaces",
        limits=limits,
        max_turns=max_turns,
        compact_threshold_tokens=8000,
        external_pytest_feedback=True,
        run_public_tests_in_verify=False,
    )
    run_id, _ = runner.submit(
        repo_dir=orig_repo,
        goal=ex["prompt"],
        output_dir=out_dir,
        hidden_tests_dir=tests_dir,
        request_key=f"ms-h2h-agentrun-{ex['exercise_id']}",
        max_calls=max_turns + 4,
        max_tokens=80000,
    )
    t0 = time.monotonic()
    try:
        res = runner.execute_run(run_id)
        passed = res.status == RunStatus.SUCCEEDED and bool(
            res.verification and res.verification.passed
        )
        return {
            "passed": passed,
            "status": res.status.value,
            "turns": res.turns,
            "total_tokens": res.total_tokens,
            "prompt_tokens": res.prompt_tokens,
            "cached_tokens": res.cached_tokens,
            "compactions": res.compaction_count,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": res.error,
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


def _run_miniswe_on_exercise(
    *,
    ex: dict[str, Any],
    orig_repo: Path,
    tests_dir: Path,
    work_dir: Path,
    miniswe_python: Path,
    helper_script: Path,
    base_url: str,
    model: str,
    step_limit: int,
    disable_thinking: bool,
) -> dict[str, Any]:
    ms_repo = work_dir / "miniswe_repo"
    if ms_repo.exists():
        shutil.rmtree(ms_repo)
    shutil.copytree(orig_repo, ms_repo)

    prompt_file = work_dir / "ms_prompt.txt"
    prompt_file.write_text(ex["prompt"], encoding="utf-8")
    res_json = work_dir / "ms_result.json"

    cmd = [
        str(miniswe_python),
        str(helper_script),
        "--work-repo",
        str(ms_repo),
        "--tests-dir",
        str(tests_dir),
        "--prompt-file",
        str(prompt_file),
        "--result-json",
        str(res_json),
        "--llm-base-url",
        base_url,
        "--llm-model",
        model,
        "--step-limit",
        str(step_limit),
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
            timeout=300,
            check=False,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        raw = json.loads(res_json.read_text(encoding="utf-8")) if res_json.is_file() else {}

        # Stage clean workspace snapshot (ignoring pycache) and judge with EXACT same Verifier
        ms_clean = work_dir / "miniswe_clean"
        if ms_clean.exists():
            shutil.rmtree(ms_clean)
        shutil.copytree(
            ms_repo,
            ms_clean,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".git"),
        )
        verifier = CodingVerifier(
            DockerSandbox(default_limits=SandboxLimits(timeout_seconds=25.0))
        )
        ver = verifier.verify(
            original_repo=orig_repo,
            modified_repo=ms_clean,
            run_id=f"ms-h2h-miniswe-{ex['exercise_id']}",
            hidden_tests_dir=tests_dir,
            require_non_empty_patch=True,
            run_public_tests=False,
        )
        err = raw.get("error")
        if not ver.passed and not err:
            err = "; ".join(ver.errors) or f"exit={proc.returncode}"
        return {
            "passed": ver.passed,
            "status": "succeeded" if ver.passed else (raw.get("status") or "failed"),
            "exit_status": raw.get("exit_status") or "",
            "steps": int(raw.get("steps") or 0),
            "prompt_tokens": int(raw.get("prompt_tokens") or 0),
            "cached_tokens": int(raw.get("cached_tokens") or 0),
            "total_tokens": int(raw.get("total_tokens") or 0),
            "duration_ms": int(raw.get("duration_ms") or duration_ms),
            "error": None if ver.passed else err,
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
            "error": "mini-swe-agent timed out after 300s.",
        }
    except Exception as exc:
        return {
            "passed": False,
            "status": "error",
            "exit_status": "Error",
            "steps": 0,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Head-to-Head: AgentRun vs Official mini-swe-agent on Polyglot Python (34)."
    )
    parser.add_argument(
        "--polyglot-dir",
        default=str(Path.home() / "polyglot-benchmark" / "python" / "exercises" / "practice"),
    )
    parser.add_argument(
        "--miniswe-python",
        default=str(Path.home() / ".venvs" / "miniswe" / "bin" / "python"),
    )
    parser.add_argument("--llm-base-url", default="https://open.bigmodel.cn/api/paas/v4")
    parser.add_argument("--llm-model", default="glm-4.5-flash")
    parser.add_argument("--max-steps", type=int, default=10)
    parser.add_argument("--limit", type=int, default=34)
    parser.add_argument("--pause-seconds", type=float, default=2.0)
    parser.add_argument("--disable-thinking", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--seed-agentrun-json",
        default="",
        help="Optional prior JSON from identical model/steps to reuse AgentRun side results.",
    )
    parser.add_argument(
        "--keep-seeded-agentrun",
        action="store_true",
        help="Keep seeded AgentRun entries as-is without re-running AgentRun.",
    )
    parser.add_argument("--output-json", required=True)
    args = parser.parse_args()

    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ms_py = Path(args.miniswe_python).expanduser()
    helper_script = (Path(__file__).resolve().parent / "_run_miniswe_single.py").resolve()

    ver_proc = subprocess.run(
        [str(ms_py), "-c", "import importlib.metadata as m; print(m.version('mini-swe-agent'))"],
        capture_output=True,
        text=True,
        check=True,
    )
    miniswe_version = ver_proc.stdout.strip()

    polyglot_root = Path(args.polyglot_dir).resolve()
    ex_dirs = sorted(p for p in polyglot_root.iterdir() if p.is_dir())[: args.limit]
    exercises = [_load_exercise(d) for d in ex_dirs]

    def _needs_retry(side_res: dict[str, Any] | None, *, is_miniswe: bool) -> bool:
        if side_res is None:
            return True
        if not is_miniswe and args.keep_seeded_agentrun:
            return False
        if side_res.get("passed"):
            return False
        err = str(side_res.get("error") or "").lower()
        if any(tok in err for tok in ("1113", "429", "timed out", "ratelimit", "tampering")):
            return True
        if is_miniswe:
            return int(side_res.get("steps") or 0) == 0
        return int(side_res.get("turns") or 0) == 0

    completed_by_id: dict[str, dict[str, Any]] = {}
    if args.seed_agentrun_json and Path(args.seed_agentrun_json).is_file():
        seed = json.loads(Path(args.seed_agentrun_json).read_text(encoding="utf-8"))
        for item in seed.get("tasks", []):
            completed_by_id[item["exercise_id"]] = {
                "exercise_id": item["exercise_id"],
                "domain": item["domain"],
                "agentrun": item["agentrun"],
                "miniswe": None,
            }
    if args.resume and out_path.is_file():
        prev = json.loads(out_path.read_text(encoding="utf-8"))
        for item in prev.get("tasks", []):
            completed_by_id[item["exercise_id"]] = item

    t_all = time.monotonic()

    def _build_report(rows: list[dict[str, Any]], wall_s: float, leaked: int) -> dict[str, Any]:
        valid_rows = [r for r in rows if r.get("agentrun") and r.get("miniswe")]
        valid_rows.sort(key=lambda r: r["exercise_id"])
        n = len(valid_rows)
        ar_pass = sum(1 for r in valid_rows if r["agentrun"]["passed"])
        ms_pass = sum(1 for r in valid_rows if r["miniswe"]["passed"])
        double_win = [
            r["exercise_id"]
            for r in valid_rows
            if r["agentrun"]["passed"] and r["miniswe"]["passed"]
        ]
        ar_only = [
            r["exercise_id"]
            for r in valid_rows
            if r["agentrun"]["passed"] and not r["miniswe"]["passed"]
        ]
        ms_only = [
            r["exercise_id"]
            for r in valid_rows
            if not r["agentrun"]["passed"] and r["miniswe"]["passed"]
        ]
        double_loss = [
            r["exercise_id"]
            for r in valid_rows
            if not r["agentrun"]["passed"] and not r["miniswe"]["passed"]
        ]
        by_domain: dict[str, dict[str, int]] = defaultdict(
            lambda: {"total": 0, "agentrun_passed": 0, "miniswe_passed": 0}
        )
        for r in valid_rows:
            d = by_domain[r["domain"]]
            d["total"] += 1
            if r["agentrun"]["passed"]:
                d["agentrun_passed"] += 1
            if r["miniswe"]["passed"]:
                d["miniswe_passed"] += 1

        ar_prompt = sum(r["agentrun"]["prompt_tokens"] for r in valid_rows)
        ar_cached = sum(r["agentrun"]["cached_tokens"] for r in valid_rows)
        ar_cache_pct = round((ar_cached / ar_prompt) * 100.0, 2) if ar_prompt > 0 else 0.0
        ms_prompt = sum(r["miniswe"]["prompt_tokens"] for r in valid_rows)
        ms_cached = sum(r["miniswe"]["cached_tokens"] for r in valid_rows)
        ms_cache_pct = round((ms_cached / ms_prompt) * 100.0, 2) if ms_prompt > 0 else 0.0

        return {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "benchmark": "Aider-AI/polyglot-benchmark (Python)",
            "model": args.llm_model,
            "disable_thinking": args.disable_thinking,
            "step_limit": args.max_steps,
            "miniswe_version": miniswe_version,
            "total_tasks": n,
            "wall_seconds": wall_s,
            "leaked_containers": leaked,
            "summary": {
                "agentrun_passed": ar_pass,
                "agentrun_pass_rate_pct": round((ar_pass / n) * 100.0, 2) if n else 0.0,
                "miniswe_passed": ms_pass,
                "miniswe_pass_rate_pct": round((ms_pass / n) * 100.0, 2) if n else 0.0,
                "double_win_count": len(double_win),
                "agentrun_exclusive_count": len(ar_only),
                "miniswe_exclusive_count": len(ms_only),
                "double_loss_count": len(double_loss),
                "agentrun_exclusive_tasks": ar_only,
                "miniswe_exclusive_tasks": ms_only,
                "double_loss_tasks": double_loss,
                "agentrun_total_tokens": sum(r["agentrun"]["total_tokens"] for r in valid_rows),
                "agentrun_prompt_cache_hit_pct": ar_cache_pct,
                "agentrun_avg_duration_ms": (
                    round(sum(r["agentrun"]["duration_ms"] for r in valid_rows) / n, 1)
                    if n
                    else 0.0
                ),
                "miniswe_total_tokens": sum(r["miniswe"]["total_tokens"] for r in valid_rows),
                "miniswe_prompt_cache_hit_pct": ms_cache_pct,
                "miniswe_avg_duration_ms": (
                    round(sum(r["miniswe"]["duration_ms"] for r in valid_rows) / n, 1)
                    if n
                    else 0.0
                ),
            },
            "domain_breakdown": dict(by_domain),
            "tasks": valid_rows,
        }

    with tempfile.TemporaryDirectory(prefix="agentrun-miniswe-h2h-") as raw_td:
        base_td = Path(raw_td)
        for idx, ex in enumerate(exercises, start=1):
            ex_id = ex["exercise_id"]
            prev_row = completed_by_id.get(ex_id) or {}
            prev_ar = prev_row.get("agentrun")
            prev_ms = prev_row.get("miniswe")

            if not _needs_retry(prev_ar, is_miniswe=False) and not _needs_retry(
                prev_ms, is_miniswe=True
            ):
                continue

            ex_td = base_td / ex_id
            orig_repo, tests_dir = _stage_clean_exercise(ex, ex_td)

            if _needs_retry(prev_ar, is_miniswe=False):
                ar_res = _run_agentrun_on_exercise(
                    ex=ex,
                    orig_repo=orig_repo,
                    tests_dir=tests_dir,
                    work_dir=ex_td,
                    base_url=args.llm_base_url,
                    model=args.llm_model,
                    max_turns=args.max_steps,
                    disable_thinking=args.disable_thinking,
                )
                if args.pause_seconds > 0:
                    time.sleep(args.pause_seconds)
            else:
                assert prev_ar is not None
                ar_res = prev_ar

            if _needs_retry(prev_ms, is_miniswe=True):
                ms_res = _run_miniswe_on_exercise(
                    ex=ex,
                    orig_repo=orig_repo,
                    tests_dir=tests_dir,
                    work_dir=ex_td,
                    miniswe_python=ms_py,
                    helper_script=helper_script,
                    base_url=args.llm_base_url,
                    model=args.llm_model,
                    step_limit=args.max_steps,
                    disable_thinking=args.disable_thinking,
                )
                if args.pause_seconds > 0:
                    time.sleep(args.pause_seconds)
            else:
                assert prev_ms is not None
                ms_res = prev_ms

            completed_by_id[ex_id] = {
                "exercise_id": ex_id,
                "domain": ex["domain"],
                "agentrun": ar_res,
                "miniswe": ms_res,
            }
            print(
                f"[MS-H2H {idx:02d}/{len(exercises)}] {ex_id:26s} | "
                f"AgentRun={'PASS' if ar_res['passed'] else 'FAIL'} ({ar_res['turns']}t) | "
                f"mini-swe={'PASS' if ms_res['passed'] else 'FAIL'} "
                f"({ms_res['steps']}s, {ms_res['duration_ms']}ms)",
                flush=True,
            )
            snap = _build_report(
                list(completed_by_id.values()),
                wall_s=round(time.monotonic() - t_all, 2),
                leaked=0,
            )
            out_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

    wall_s = round(time.monotonic() - t_all, 2)
    leaked = len(DockerSandbox().list_managed_containers())
    report = _build_report(list(completed_by_id.values()), wall_s=wall_s, leaked=leaked)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
