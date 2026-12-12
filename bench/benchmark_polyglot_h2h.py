"""Fair Head-to-Head benchmark: AgentRun vs Official Aider on Polyglot Python (34 tasks).

Identical rules for both agents:
- Same 34 official Exercism Python exercises (`.meta/` stripped; `*_test.py` held out).
- Same official instructions prompt (`introduction.md` + `instructions.md` + append).
- Same cloud model (`glm-4.5-air`, non-thinking mode, temperature=0).
- Both get pytest execution feedback to self-repair without reading `*_test.py` source.
- Both final patches are verified by the exact same isolated `:ro` Docker CodingVerifier.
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
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentrun.coding_verifier import CodingVerifier
from agentrun.llm_client import OpenAICompatToolClient
from agentrun.models import RunStatus, SandboxLimits
from agentrun.react_runner import CodingReActRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

EXERCISE_DOMAINS: dict[str, str] = {
    # Algorithms & Puzzles (7)
    "book-store": "Algorithms & Puzzles",
    "bowling": "Algorithms & Puzzles",
    "dominoes": "Algorithms & Puzzles",
    "poker": "Algorithms & Puzzles",
    "two-bucket": "Algorithms & Puzzles",
    "zebra-puzzle": "Algorithms & Puzzles",
    "scale-generator": "Algorithms & Puzzles",
    # Parsing & Compilers (7)
    "dot-dsl": "Parsing & Compilers",
    "forth": "Parsing & Compilers",
    "sgf-parsing": "Parsing & Compilers",
    "wordy": "Parsing & Compilers",
    "variable-length-quantity": "Parsing & Compilers",
    "affine-cipher": "Parsing & Compilers",
    "grep": "Parsing & Compilers",
    # Data Structures & Graphs (7)
    "connect": "Data Structures & Graphs",
    "go-counting": "Data Structures & Graphs",
    "list-ops": "Data Structures & Graphs",
    "pov": "Data Structures & Graphs",
    "simple-linked-list": "Data Structures & Graphs",
    "tree-building": "Data Structures & Graphs",
    "zipper": "Data Structures & Graphs",
    # Simulation & Systems (6)
    "grade-school": "Simulation & Systems",
    "hangman": "Simulation & Systems",
    "paasio": "Simulation & Systems",
    "react": "Simulation & Systems",
    "rest-api": "Simulation & Systems",
    "robot-name": "Simulation & Systems",
    # Text & Strings (7)
    "beer-song": "Text & Strings",
    "bottle-song": "Text & Strings",
    "food-chain": "Text & Strings",
    "phone-number": "Text & Strings",
    "pig-latin": "Text & Strings",
    "proverb": "Text & Strings",
    "transpose": "Text & Strings",
}

_AIDER_TOKENS_RE = re.compile(
    r"Tokens:\s*([\d.]+)(k?)\s*sent,\s*([\d.]+)(k?)\s*received", flags=re.IGNORECASE
)


def _parse_aider_tokens(text: str) -> tuple[int, int]:
    sent_total = 0
    recv_total = 0
    for m in _AIDER_TOKENS_RE.finditer(text):
        s_val = float(m.group(1)) * (1000.0 if m.group(2).lower() == "k" else 1.0)
        r_val = float(m.group(3)) * (1000.0 if m.group(4).lower() == "k" else 1.0)
        sent_total += int(s_val)
        recv_total += int(r_val)
    return sent_total, recv_total


def _load_exercise(ex_dir: Path) -> dict[str, Any]:
    cfg = json.loads((ex_dir / ".meta" / "config.json").read_text(encoding="utf-8"))
    sol_files: list[str] = list(cfg["files"]["solution"])
    test_files: list[str] = list(cfg["files"]["test"])

    doc_parts: list[str] = []
    docs_dir = ex_dir / ".docs"
    for fname in ("introduction.md", "instructions.md", "instructions.append.md"):
        fp = docs_dir / fname
        if fp.is_file():
            doc_parts.append(fp.read_text(encoding="utf-8").strip())

    prompt = (
        "\n\n".join(doc_parts)
        + f"\n\nImplement the complete solution in `{sol_files[0]}` so all official tests pass. "
        "Keep function/class signatures compatible with the stub and standard Python 3.12 stdlib."
    )
    return {
        "exercise_id": ex_dir.name,
        "domain": EXERCISE_DOMAINS.get(ex_dir.name, "Other"),
        "source_dir": ex_dir,
        "solution_file": sol_files[0],
        "test_file": test_files[0],
        "prompt": prompt,
    }


def _stage_clean_exercise(ex: dict[str, Any], target_root: Path) -> tuple[Path, Path]:
    orig_repo = target_root / "orig_repo"
    tests_dir = target_root / "official_tests"
    orig_repo.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)
    src = Path(ex["source_dir"])
    shutil.copy2(src / ex["solution_file"], orig_repo / ex["solution_file"])
    shutil.copy2(src / ex["test_file"], tests_dir / ex["test_file"])
    return orig_repo, tests_dir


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
        request_key=f"h2h-agentrun-{ex['exercise_id']}",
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


def _run_aider_on_exercise(
    *,
    ex: dict[str, Any],
    orig_repo: Path,
    tests_dir: Path,
    work_dir: Path,
    aider_bin: Path,
    pytest_bin: Path,
    base_url: str,
    model: str,
    model_settings_file: Path,
) -> dict[str, Any]:
    aider_repo = work_dir / "aider_repo"
    shutil.copytree(orig_repo, aider_repo)

    # Aider requires a git repository to track edits cleanly
    subprocess.run(["git", "init", "-q"], cwd=str(aider_repo), check=True)
    subprocess.run(
        ["git", "config", "user.email", "bench@agentrun.local"], cwd=str(aider_repo), check=True
    )
    subprocess.run(["git", "config", "user.name", "Bench"], cwd=str(aider_repo), check=True)
    subprocess.run(["git", "add", "."], cwd=str(aider_repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(aider_repo), check=True)

    msg_file = work_dir / "aider_prompt.txt"
    msg_file.write_text(ex["prompt"], encoding="utf-8")

    test_path = (tests_dir / ex["test_file"]).resolve()
    cache_dir = work_dir / ".pytest_aider_cache"
    test_cmd = (
        f"timeout 25s env PYTHONPATH={aider_repo} {pytest_bin} -q --tb=short "
        f"-o cache_dir={cache_dir} {test_path}"
    )

    env = dict(os.environ)
    api_key = env.get("AGENTRUN_LLM_API_KEY", "")
    env["OPENAI_API_KEY"] = api_key
    env["OPENAI_API_BASE"] = base_url
    env["AIDER_ANALYTICS"] = "false"

    cmd = [
        str(aider_bin),
        "--model",
        f"openai/{model}",
        "--openai-api-base",
        base_url,
        "--model-settings-file",
        str(model_settings_file),
        "--yes-always",
        "--no-stream",
        "--no-auto-commits",
        "--no-gitignore",
        "--no-check-update",
        "--no-show-model-warnings",
        "--no-pretty",
        "--no-suggest-shell-commands",
        "--no-detect-urls",
        "--max-chat-history-tokens",
        "8000",
        "--auto-test",
        "--test-cmd",
        test_cmd,
        "--message-file",
        str(msg_file),
        ex["solution_file"],
    ]

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(aider_repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        sent_tok, recv_tok = _parse_aider_tokens(combined)

        # Stage a clean snapshot of Aider's workspace (excluding .git and .aider* metadata)
        # so the EXACT SAME isolated :ro Docker CodingVerifier judges both agents fairly.
        aider_clean = work_dir / "aider_clean"
        if aider_clean.exists():
            shutil.rmtree(aider_clean)
        shutil.copytree(
            aider_repo,
            aider_clean,
            ignore=shutil.ignore_patterns(
                ".git",
                ".gitignore",
                ".aider*",
                "__pycache__",
                ".pytest_cache",
                "*.pyc",
            ),
        )
        verifier = CodingVerifier(
            DockerSandbox(default_limits=SandboxLimits(timeout_seconds=25.0))
        )
        ver = verifier.verify(
            original_repo=orig_repo,
            modified_repo=aider_clean,
            run_id=f"h2h-aider-{ex['exercise_id']}",
            hidden_tests_dir=tests_dir,
            require_non_empty_patch=True,
            run_public_tests=False,
        )
        err_detail = None
        if not ver.passed:
            err_detail = "; ".join(ver.errors) or f"exit={proc.returncode}"
            if sent_tok == 0 and combined.strip():
                safe_tail = combined.strip()[-400:].replace(api_key, "***") if api_key else ""
                if safe_tail:
                    err_detail = f"{err_detail} | aider_log={safe_tail}"
        return {
            "passed": ver.passed,
            "status": "succeeded" if ver.passed else "failed",
            "exit_code": proc.returncode,
            "sent_tokens": sent_tok,
            "received_tokens": recv_tok,
            "total_tokens": sent_tok + recv_tok,
            "duration_ms": duration_ms,
            "error": err_detail,
        }
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "status": "timeout",
            "exit_code": None,
            "sent_tokens": 0,
            "received_tokens": 0,
            "total_tokens": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": "Aider timed out after 300s.",
        }
    except Exception as exc:
        return {
            "passed": False,
            "status": "error",
            "exit_code": None,
            "sent_tokens": 0,
            "received_tokens": 0,
            "total_tokens": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run AgentRun vs Official Aider Head-to-Head on Polyglot Python (34 tasks)."
    )
    parser.add_argument(
        "--polyglot-dir",
        default=str(Path.home() / "polyglot-benchmark" / "python" / "exercises" / "practice"),
    )
    parser.add_argument(
        "--aider-bin", default=str(Path.home() / ".venvs" / "aider" / "bin" / "aider")
    )
    parser.add_argument(
        "--pytest-bin", default=str(Path.home() / ".venvs" / "agentrun" / "bin" / "pytest")
    )
    parser.add_argument("--llm-base-url", default="https://open.bigmodel.cn/api/paas/v4")
    parser.add_argument("--llm-model", default="glm-4.5-air")
    parser.add_argument("--max-turns", type=int, default=10)
    parser.add_argument("--limit", type=int, default=34)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--disable-thinking", action="store_true")
    parser.add_argument("--pause-seconds", type=float, default=1.5)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output-json", required=True)
    args = parser.parse_args()

    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    polyglot_root = Path(args.polyglot_dir).resolve()
    ex_dirs = sorted(p for p in polyglot_root.iterdir() if p.is_dir())[: args.limit]
    exercises = [_load_exercise(d) for d in ex_dirs]

    aider_bin = Path(args.aider_bin).resolve()
    pytest_bin = Path(args.pytest_bin).resolve()
    aider_ver_proc = subprocess.run(
        [str(aider_bin), "--version"], capture_output=True, text=True, check=False
    )
    aider_version = (aider_ver_proc.stdout or aider_ver_proc.stderr).strip()

    t_all = time.monotonic()
    def _needs_retry(side_res: dict[str, Any] | None, *, is_aider: bool) -> bool:
        if side_res is None:
            return True
        if side_res.get("passed"):
            return False
        err = str(side_res.get("error") or "").lower()
        if any(tok in err for tok in ("1113", "429", "timed out")):
            return True
        if is_aider:
            return int(side_res.get("total_tokens") or 0) == 0
        return int(side_res.get("turns") or 0) == 0

    completed_by_id: dict[str, dict[str, Any]] = {}
    if args.resume and out_path.is_file():
        prev = json.loads(out_path.read_text(encoding="utf-8"))
        for item in prev.get("tasks", []):
            completed_by_id[item["exercise_id"]] = item

    def _build_report(rows: list[dict[str, Any]], wall_s: float, leaked: int) -> dict[str, Any]:
        rows_sorted = sorted(rows, key=lambda r: r["exercise_id"])
        ar_pass = sum(1 for r in rows_sorted if r["agentrun"]["passed"])
        ai_pass = sum(1 for r in rows_sorted if r["aider"]["passed"])
        double_win = [
            r["exercise_id"]
            for r in rows_sorted
            if r["agentrun"]["passed"] and r["aider"]["passed"]
        ]
        ar_only = [
            r["exercise_id"]
            for r in rows_sorted
            if r["agentrun"]["passed"] and not r["aider"]["passed"]
        ]
        ai_only = [
            r["exercise_id"]
            for r in rows_sorted
            if not r["agentrun"]["passed"] and r["aider"]["passed"]
        ]
        double_loss = [
            r["exercise_id"]
            for r in rows_sorted
            if not r["agentrun"]["passed"] and not r["aider"]["passed"]
        ]
        by_domain: dict[str, dict[str, int]] = defaultdict(
            lambda: {"total": 0, "agentrun_passed": 0, "aider_passed": 0}
        )
        for r in rows_sorted:
            d = by_domain[r["domain"]]
            d["total"] += 1
            if r["agentrun"]["passed"]:
                d["agentrun_passed"] += 1
            if r["aider"]["passed"]:
                d["aider_passed"] += 1
        ar_prompt = sum(r["agentrun"]["prompt_tokens"] for r in rows_sorted)
        ar_cached = sum(r["agentrun"]["cached_tokens"] for r in rows_sorted)
        ar_cache_pct = round((ar_cached / ar_prompt) * 100.0, 2) if ar_prompt > 0 else 0.0
        n = len(rows_sorted)
        return {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "benchmark": "Aider-AI/polyglot-benchmark (Python)",
            "model": args.llm_model,
            "disable_thinking": args.disable_thinking,
            "aider_version": aider_version,
            "total_tasks": n,
            "wall_seconds": wall_s,
            "leaked_containers": leaked,
            "summary": {
                "agentrun_passed": ar_pass,
                "agentrun_pass_rate_pct": round((ar_pass / n) * 100.0, 2) if n else 0.0,
                "aider_passed": ai_pass,
                "aider_pass_rate_pct": round((ai_pass / n) * 100.0, 2) if n else 0.0,
                "double_win_count": len(double_win),
                "agentrun_exclusive_count": len(ar_only),
                "aider_exclusive_count": len(ai_only),
                "double_loss_count": len(double_loss),
                "agentrun_exclusive_tasks": ar_only,
                "aider_exclusive_tasks": ai_only,
                "double_loss_tasks": double_loss,
                "agentrun_total_tokens": sum(r["agentrun"]["total_tokens"] for r in rows_sorted),
                "agentrun_prompt_cache_hit_pct": ar_cache_pct,
                "agentrun_avg_duration_ms": (
                    round(sum(r["agentrun"]["duration_ms"] for r in rows_sorted) / n, 1)
                    if n
                    else 0.0
                ),
                "aider_total_tokens": sum(r["aider"]["total_tokens"] for r in rows_sorted),
                "aider_avg_duration_ms": (
                    round(sum(r["aider"]["duration_ms"] for r in rows_sorted) / n, 1)
                    if n
                    else 0.0
                ),
            },
            "domain_breakdown": dict(by_domain),
            "tasks": rows_sorted,
        }

    def _checkpoint() -> None:
        snap = _build_report(
            list(completed_by_id.values()),
            wall_s=round(time.monotonic() - t_all, 2),
            leaked=0,
        )
        out_path.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="agentrun-polyglot-h2h-") as td:
        base_td = Path(td)
        # Configure Official Aider with identical temperature=0 & non-thinking settings,
        # while keeping Aider's own default edit_format (whole) for generic OpenAI models.
        model_settings_file = base_td / "aider_model_settings.yml"
        extra_params = (
            "    extra_body:\n      thinking:\n        type: disabled\n"
            if args.disable_thinking
            else ""
        )
        model_settings_file.write_text(
            f"- name: openai/{args.llm_model}\n"
            "  use_repo_map: false\n"
            "  extra_params:\n"
            "    temperature: 0\n"
            f"{extra_params}",
            encoding="utf-8",
        )

        def _run_pair(item: tuple[int, dict[str, Any]]) -> dict[str, Any]:
            idx, ex = item
            ex_td = base_td / ex["exercise_id"]
            orig_repo, tests_dir = _stage_clean_exercise(ex, ex_td)

            prev_row = completed_by_id.get(ex["exercise_id"]) or {}
            prev_ar = prev_row.get("agentrun")
            prev_ai = prev_row.get("aider")

            if _needs_retry(prev_ar, is_aider=False):
                ar_res = _run_agentrun_on_exercise(
                    ex=ex,
                    orig_repo=orig_repo,
                    tests_dir=tests_dir,
                    work_dir=ex_td,
                    base_url=args.llm_base_url,
                    model=args.llm_model,
                    max_turns=args.max_turns,
                    disable_thinking=args.disable_thinking,
                )
                if args.pause_seconds > 0:
                    time.sleep(args.pause_seconds)
            else:
                assert prev_ar is not None
                ar_res = prev_ar

            if _needs_retry(prev_ai, is_aider=True):
                ai_res = _run_aider_on_exercise(
                    ex=ex,
                    orig_repo=orig_repo,
                    tests_dir=tests_dir,
                    work_dir=ex_td,
                    aider_bin=aider_bin,
                    pytest_bin=pytest_bin,
                    base_url=args.llm_base_url,
                    model=args.llm_model,
                    model_settings_file=model_settings_file,
                )
                if args.pause_seconds > 0:
                    time.sleep(args.pause_seconds)
            else:
                assert prev_ai is not None
                ai_res = prev_ai

            print(
                f"[H2H {idx:02d}/{len(exercises)}] {ex['exercise_id']:26s} | "
                f"AgentRun={'PASS' if ar_res['passed'] else 'FAIL'} ({ar_res['turns']}t, "
                f"{ar_res['duration_ms']}ms) | "
                f"Aider={'PASS' if ai_res['passed'] else 'FAIL'} ({ai_res['duration_ms']}ms)",
                flush=True,
            )
            return {
                "exercise_id": ex["exercise_id"],
                "domain": ex["domain"],
                "agentrun": ar_res,
                "aider": ai_res,
            }

        pending = [
            (idx, ex)
            for idx, ex in enumerate(exercises, start=1)
            if _needs_retry(
                (completed_by_id.get(ex["exercise_id"]) or {}).get("agentrun"), is_aider=False
            )
            or _needs_retry(
                (completed_by_id.get(ex["exercise_id"]) or {}).get("aider"), is_aider=True
            )
        ]
        if args.workers <= 1:
            for item in pending:
                res = _run_pair(item)
                completed_by_id[res["exercise_id"]] = res
                _checkpoint()
        else:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [pool.submit(_run_pair, item) for item in pending]
                for fut in as_completed(futs):
                    res = fut.result()
                    completed_by_id[res["exercise_id"]] = res
                    _checkpoint()

    wall_s = round(time.monotonic() - t_all, 2)
    leaked = len(DockerSandbox().list_managed_containers())
    report = _build_report(list(completed_by_id.values()), wall_s=wall_s, leaked=leaked)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
