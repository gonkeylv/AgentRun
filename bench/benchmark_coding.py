"""30-task Coding Benchmark & Ablation Runner for AgentRun CodingReActRunner.

Evaluates a real OpenAI-compatible LLM (e.g. Ollama qwen2.5:7b-instruct / 14b-instruct)
across 30 multi-domain Python bug-fix tasks with host-only hidden tests, measuring:
- Pass rate (verified against public + hidden tests in fresh :ro --network none containers)
- Domain breakdown (6 domains x 5 tasks)
- Paired ablation (e.g. max_turns=3 limited baseline vs max_turns=10 full ReAct self-repair)
- Real token usage, context compaction savings, average turns, and 0 container leaks.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coding_tasks import TASKS, CodingTaskSpec

from agentrun.llm_client import OpenAICompatToolClient
from agentrun.models import RunStatus, SandboxLimits
from agentrun.react_runner import CodingReActRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore


def run_benchmark_pass(
    *,
    tasks: list[CodingTaskSpec],
    base_url: str,
    model: str,
    max_turns: int,
    max_calls: int,
    max_tokens: int,
    compact_threshold: int | None,
    timeout_seconds: float,
    work_base: Path,
    label: str,
    disable_thinking: bool = False,
    workers: int = 1,
) -> dict[str, Any]:
    pass_dir = work_base / label
    if pass_dir.exists():
        shutil.rmtree(pass_dir, ignore_errors=True)
    data_dir = pass_dir / "data"
    repos_dir = pass_dir / "repos"
    out_root = pass_dir / "outputs"
    store = SQLiteStore(data_dir / "agentrun.db")
    limits = SandboxLimits(timeout_seconds=timeout_seconds)
    sandbox = DockerSandbox(default_limits=limits)
    client = OpenAICompatToolClient(
        base_url=base_url,
        model=model,
        timeout_seconds=90.0,
        disable_thinking=disable_thinking,
    )

    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=client,
        work_root=data_dir / "workspaces",
        limits=limits,
        max_turns=max_turns,
        compact_threshold_tokens=compact_threshold,
    )

    per_task: list[dict[str, Any]] = []
    by_domain: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
    t_all = time.monotonic()

    def _run_one(item: tuple[int, CodingTaskSpec]) -> dict[str, Any]:
        idx, task = item
        repo_dir, hidden_dir = task.materialize(repos_dir)
        run_id, _ = runner.submit(
            repo_dir=repo_dir,
            goal=task.goal,
            output_dir=out_root / task.task_id,
            hidden_tests_dir=hidden_dir,
            request_key=f"{label}-{task.task_id}",
            max_calls=max_calls,
            max_tokens=max_tokens,
        )
        try:
            res = runner.execute_run(run_id)
            passed = res.status == RunStatus.SUCCEEDED and bool(
                res.verification and res.verification.passed
            )
            row = {
                "task_id": task.task_id,
                "domain": task.domain,
                "status": res.status.value,
                "passed": passed,
                "public_passed": (
                    res.verification.public_tests_passed if res.verification else False
                ),
                "hidden_passed": (
                    res.verification.hidden_tests_passed if res.verification else False
                ),
                "tampering_detected": (
                    res.verification.tampering_detected if res.verification else False
                ),
                "turns": res.turns,
                "total_tokens": res.total_tokens,
                "prompt_tokens": res.prompt_tokens,
                "cached_tokens": res.cached_tokens,
                "compaction_count": res.compaction_count,
                "tokens_saved_by_compaction": res.tokens_saved_by_compaction,
                "duration_ms": res.duration_ms,
                "error": res.error,
            }
        except Exception as exc:
            row = {
                "task_id": task.task_id,
                "domain": task.domain,
                "status": "error",
                "passed": False,
                "public_passed": False,
                "hidden_passed": False,
                "tampering_detected": False,
                "turns": 0,
                "total_tokens": 0,
                "prompt_tokens": 0,
                "cached_tokens": 0,
                "compaction_count": 0,
                "tokens_saved_by_compaction": 0,
                "duration_ms": 0,
                "error": str(exc),
            }
        cache_pct = (
            round((row["cached_tokens"] / row["prompt_tokens"]) * 100.0, 1)
            if row["prompt_tokens"] > 0
            else 0.0
        )
        print(
            f"[{label} {idx:02d}/{len(tasks)}] {task.task_id}: "
            f"{'PASS' if row['passed'] else 'FAIL'} "
            f"(turns={row['turns']}, tokens={row['total_tokens']}, "
            f"cache={cache_pct}%, {row['duration_ms']}ms)",
            flush=True,
        )
        return row

    indexed = list(enumerate(tasks, start=1))
    if workers <= 1:
        for item in indexed:
            per_task.append(_run_one(item))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_one, item) for item in indexed]
            for fut in as_completed(futs):
                per_task.append(fut.result())
        per_task.sort(key=lambda r: r["task_id"])

    for row in per_task:
        by_domain[row["domain"]]["total"] += 1
        if row["passed"]:
            by_domain[row["domain"]]["passed"] += 1

    wall_s = round(time.monotonic() - t_all, 2)
    total_passed = sum(1 for r in per_task if r["passed"])
    passed_turns = [r["turns"] for r in per_task if r["passed"]]
    total_tokens = sum(r["total_tokens"] for r in per_task)
    total_prompt = sum(r.get("prompt_tokens", 0) for r in per_task)
    total_cached = sum(r.get("cached_tokens", 0) for r in per_task)
    cache_hit_pct = round((total_cached / total_prompt) * 100.0, 2) if total_prompt > 0 else 0.0
    total_compactions = sum(r["compaction_count"] for r in per_task)
    total_tokens_saved = sum(r["tokens_saved_by_compaction"] for r in per_task)
    leaked = len(sandbox.list_managed_containers())

    return {
        "label": label,
        "model": model,
        "max_turns": max_turns,
        "compact_threshold_tokens": compact_threshold,
        "total_tasks": len(tasks),
        "passed": total_passed,
        "pass_rate_pct": round((total_passed / len(tasks)) * 100.0, 2) if tasks else 0.0,
        "avg_turns_on_passed": round(sum(passed_turns) / len(passed_turns), 2)
        if passed_turns
        else 0.0,
        "total_tokens": total_tokens,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "prompt_cache_hit_pct": cache_hit_pct,
        "avg_tokens_per_task": round(total_tokens / len(tasks), 1) if tasks else 0.0,
        "total_compactions": total_compactions,
        "total_tokens_saved_by_compaction": total_tokens_saved,
        "wall_seconds": wall_s,
        "leaked_containers": leaked,
        "domain_breakdown": dict(by_domain),
        "tasks": per_task,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 30-task AgentRun coding benchmark.")
    parser.add_argument("--llm-base-url", required=True)
    parser.add_argument("--llm-model", default="qwen2.5:7b-instruct")
    parser.add_argument("--limit", type=int, default=30, help="Number of tasks (up to 30).")
    parser.add_argument("--max-turns", type=int, default=10)
    parser.add_argument("--baseline-turns", type=int, default=3)
    parser.add_argument("--run-ablation", action="store_true")
    parser.add_argument("--compact-threshold", type=int, default=8000)
    parser.add_argument("--max-tokens", type=int, default=25000)
    parser.add_argument("--disable-thinking", action="store_true")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output-json", required=True)
    args = parser.parse_args()

    selected = TASKS[: max(1, min(args.limit, len(TASKS)))]
    runs: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="agentrun-coding-bench-") as td:
        work_base = Path(td)
        if args.run_ablation:
            runs.append(
                run_benchmark_pass(
                    tasks=selected,
                    base_url=args.llm_base_url,
                    model=args.llm_model,
                    max_turns=args.baseline_turns,
                    max_calls=args.baseline_turns + 2,
                    max_tokens=args.max_tokens,
                    compact_threshold=None,
                    timeout_seconds=25.0,
                    work_base=work_base,
                    label=f"limited_{args.baseline_turns}turns",
                    disable_thinking=args.disable_thinking,
                    workers=args.workers,
                )
            )

        runs.append(
            run_benchmark_pass(
                tasks=selected,
                base_url=args.llm_base_url,
                model=args.llm_model,
                max_turns=args.max_turns,
                max_calls=args.max_turns + 4,
                max_tokens=args.max_tokens,
                compact_threshold=args.compact_threshold,
                timeout_seconds=25.0,
                work_base=work_base,
                label=f"full_react_{args.max_turns}turns",
                disable_thinking=args.disable_thinking,
                workers=args.workers,
            )
        )

    payload = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "model": args.llm_model,
        "num_tasks": len(selected),
        "runs": runs,
    }
    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "output_json": str(out_path),
                "summary": [
                    {
                        "label": r["label"],
                        "passed": f"{r['passed']}/{r['total_tasks']}",
                        "pass_rate_pct": r["pass_rate_pct"],
                        "avg_turns_on_passed": r["avg_turns_on_passed"],
                        "total_tokens": r["total_tokens"],
                        "prompt_cache_hit_pct": r["prompt_cache_hit_pct"],
                        "compactions": r["total_compactions"],
                        "tokens_saved": r["total_tokens_saved_by_compaction"],
                        "wall_seconds": r["wall_seconds"],
                        "leaked_containers": r["leaked_containers"],
                    }
                    for r in runs
                ],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
