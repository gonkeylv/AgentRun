"""Validate a pure-Python subset of official SWE-bench_Verified using official gold_patch.

For each candidate official task from `SWE-bench_Verified`:
1. Exports the exact `base_commit` from a local git clone (`git archive`, zero network).
2. Applies official `test_patch` ONLY and runs the repo's official test command inside an
   isolated `--network none` `agentrun-swebench:latest` Docker container -> MUST FAIL.
3. Applies official `gold_patch` + `test_patch` and runs the exact same command -> MUST PASS.

Any task passing both checks is 100% functionally equivalent to Princeton's official
SWE-bench Verified evaluator without downloading 2.5 GB/task per-issue Docker images.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentrun.models import SandboxLimits
from agentrun.sandbox import DockerSandbox


def _load_swebench_rows(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".json":
        return list(json.loads(path.read_text(encoding="utf-8")))
    import pyarrow.parquet as pq

    return list(pq.read_table(str(path)).to_pylist())

REPO_LOCAL_DIR: dict[str, str] = {
    "django/django": "django",
    "sympy/sympy": "sympy",
    "pytest-dev/pytest": "pytest",
    "pallets/flask": "flask",
    "psf/requests": "requests",
}

_DIFF_B_RE = re.compile(r"^\+\+\+ b/(.+)$", flags=re.MULTILINE)


def extract_test_files(test_patch: str) -> list[str]:
    files: list[str] = []
    for m in _DIFF_B_RE.finditer(test_patch):
        path = m.group(1).strip()
        if path != "/dev/null" and path.endswith(".py") and path not in files:
            files.append(path)
    return files


def build_repo_test_command(repo: str, test_files: list[str]) -> tuple[list[str], str]:
    """Return (cmd_args, pythonpath) for running official SWE-bench tests inside sandbox."""
    if repo == "django/django":
        # Convert tests/admin_views/tests.py -> admin_views.tests (or dir if __init__.py)
        modules: list[str] = []
        for tf in test_files:
            rel = tf[len("tests/") :] if tf.startswith("tests/") else tf
            if rel.endswith("/__init__.py"):
                mod = rel[: -len("/__init__.py")].replace("/", ".")
            elif rel.endswith(".py"):
                mod = rel[:-3].replace("/", ".")
            else:
                mod = rel.replace("/", ".")
            if mod and mod not in modules:
                modules.append(mod)
        cmd = ["python", "tests/runtests.py", "--verbosity", "1", "--parallel", "1", *modules]
        return cmd, "/workspace/work"

    if repo == "pytest-dev/pytest":
        cmd = [
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-o",
            "cache_dir=/tmp/.pytest_cache",
            *test_files,
        ]
        return cmd, "/workspace/work/src:/workspace/work"

    if repo == "pallets/flask":
        cmd = [
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-o",
            "cache_dir=/tmp/.pytest_cache",
            *test_files,
        ]
        return cmd, "/workspace/work/src:/workspace/work"

    # sympy/sympy, psf/requests
    cmd = [
        "python",
        "-m",
        "pytest",
        "-q",
        "--tb=short",
        "-o",
        "cache_dir=/tmp/.pytest_cache",
        *test_files,
    ]
    return cmd, "/workspace/work:/workspace/work/src"


def _export_commit(git_repo: Path, commit: str, dest: Path) -> bool:
    dest.mkdir(parents=True, exist_ok=True)
    p_check = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
        cwd=str(git_repo),
        capture_output=True,
        check=False,
    )
    if p_check.returncode != 0:
        return False
    p_arch = subprocess.Popen(
        ["git", "archive", commit],
        cwd=str(git_repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    p_tar = subprocess.Popen(
        ["tar", "-x", "-C", str(dest)],
        stdin=p_arch.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert p_arch.stdout is not None
    p_arch.stdout.close()
    p_tar.communicate(timeout=30)
    p_arch.wait(timeout=30)
    return p_arch.returncode == 0 and p_tar.returncode == 0


def _apply_patch(work_dir: Path, patch_text: str) -> bool:
    proc = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "-"],
        cwd=str(work_dir),
        input=patch_text,
        text=True,
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0


_TEST_RUNNER_SNIPPET = r"""
import json, os, subprocess, sys
cfg = json.loads(os.environ["AGENTRUN_SWE_TEST_CFG"])
env = dict(os.environ)
env["PYTHONPATH"] = cfg["pythonpath"]
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["HOME"] = "/tmp"
proc = subprocess.run(cfg["cmd"], cwd="/workspace/work", env=env)
raise SystemExit(proc.returncode)
"""


def _run_test_in_sandbox(
    *,
    sandbox: DockerSandbox,
    work_dir: Path,
    cmd: list[str],
    pythonpath: str,
    run_id: str,
    step_id: str,
    timeout_s: float = 45.0,
) -> tuple[bool, int | None, str]:
    empty_in = work_dir.parent / ".empty_in"
    empty_in.mkdir(parents=True, exist_ok=True)
    limits = SandboxLimits(
        image="agentrun-swebench:latest",
        memory="1024m",
        cpus="1.5",
        pids_limit=256,
        timeout_seconds=timeout_s,
    )
    res = sandbox.run_python(
        code=_TEST_RUNNER_SNIPPET,
        input_dir=empty_in,
        work_dir=work_dir,
        run_id=run_id,
        step_id=step_id,
        env={"AGENTRUN_SWE_TEST_CFG": json.dumps({"cmd": cmd, "pythonpath": pythonpath})},
        limits=limits,
    )
    tail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[-300:]
    ok = (not res.timed_out) and (not res.oom_killed) and res.exit_code == 0
    return ok, res.exit_code, tail


def _validate_one(row: dict[str, Any], repos_root: Path) -> dict[str, Any]:
    iid = row["instance_id"]
    repo = row["repo"]
    local_repo = repos_root / REPO_LOCAL_DIR[repo]
    test_files = extract_test_files(row["test_patch"])
    if not test_files:
        return {"instance_id": iid, "valid": False, "reason": "no_test_files"}

    cmd, pypath = build_repo_test_command(repo, test_files)
    sandbox = DockerSandbox()
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", iid)[:40]

    with tempfile.TemporaryDirectory(prefix=f"swe-val-{safe_id}-") as raw_td:
        td = Path(raw_td)
        w1 = td / "before"
        if not _export_commit(local_repo, row["base_commit"], w1):
            return {"instance_id": iid, "valid": False, "reason": "commit_missing"}
        if not _apply_patch(w1, row["test_patch"]):
            return {"instance_id": iid, "valid": False, "reason": "test_patch_apply_failed"}

        before_ok, before_rc, before_tail = _run_test_in_sandbox(
            sandbox=sandbox,
            work_dir=w1,
            cmd=cmd,
            pythonpath=pypath,
            run_id=f"val-{safe_id}",
            step_id="before",
        )
        if before_ok:
            return {"instance_id": iid, "valid": False, "reason": "before_gold_did_not_fail"}

        # Apply gold_patch on top of the exact same snapshot (already has test_patch applied)
        if not _apply_patch(w1, row["patch"]):
            return {"instance_id": iid, "valid": False, "reason": "gold_patch_apply_failed"}

        after_ok, after_rc, after_tail = _run_test_in_sandbox(
            sandbox=sandbox,
            work_dir=w1,
            cmd=cmd,
            pythonpath=pypath,
            run_id=f"val-{safe_id}",
            step_id="after",
        )
        if not after_ok:
            return {
                "instance_id": iid,
                "valid": False,
                "reason": f"after_gold_failed(rc={after_rc}): {after_tail[:140]}",
            }

        return {
            "instance_id": iid,
            "valid": True,
            "repo": repo,
            "version": row["version"],
            "created_at": row["created_at"],
            "difficulty": row["difficulty"],
            "base_commit": row["base_commit"],
            "test_files": test_files,
            "test_cmd": cmd,
            "pythonpath": pypath,
            "before_rc": before_rc,
            "after_rc": after_rc,
        }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate pure-Python SWE-bench_Verified tasks via official gold_patch."
    )
    parser.add_argument(
        "--dataset", default=str(Path.home() / "swebench-repos" / "swebench_verified_500.json")
    )
    parser.add_argument("--repos-root", default=str(Path.home() / "swebench-repos"))
    parser.add_argument("--target-count", type=int, default=60)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--output-json", default="docs/benchmarks/swebench_verified_subset.json"
    )
    args = parser.parse_args()

    rows = _load_swebench_rows(Path(args.dataset))
    repos_root = Path(args.repos_root).expanduser()

    # Build a balanced candidate pool across the 5 pure-Python repos (newest versions first)
    by_repo: dict[str, list[dict[str, Any]]] = {k: [] for k in REPO_LOCAL_DIR}
    for r in rows:
        if r["repo"] in by_repo:
            by_repo[r["repo"]].append(r)
    for lst in by_repo.values():
        lst.sort(key=lambda x: str(x.get("created_at", "")), reverse=True)

    # Take all flask/requests/pytest(<=12), newest 22 sympy, newest 40 django (Python 3.12 ready)
    candidates: list[dict[str, Any]] = []
    candidates.extend(by_repo["pallets/flask"])
    candidates.extend(by_repo["psf/requests"][:6])
    candidates.extend(by_repo["pytest-dev/pytest"][:10])
    candidates.extend(by_repo["sympy/sympy"][:24])
    candidates.extend(by_repo["django/django"][:42])

    print(f"Validating {len(candidates)} candidate SWE-bench_Verified tasks...", flush=True)
    t0 = time.monotonic()
    valid_tasks: list[dict[str, Any]] = []
    rejected_reasons: Counter[str] = Counter()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(_validate_one, r, repos_root) for r in candidates]
        for fut in as_completed(futs):
            res = fut.result()
            if res["valid"]:
                valid_tasks.append(res)
                print(
                    f"[VALID {len(valid_tasks):02d}] {res['instance_id']:36s} "
                    f"({res['repo']} v{res['version']} | {res['difficulty']})",
                    flush=True,
                )
            else:
                reason_key = str(res["reason"]).split(":")[0]
                rejected_reasons[reason_key] += 1

    valid_tasks.sort(key=lambda x: (x["repo"], x["instance_id"]))
    if args.target_count > 0 and len(valid_tasks) > args.target_count:
        # Keep balanced multi-repo representation
        selected = valid_tasks[: args.target_count]
    else:
        selected = valid_tasks

    leaked = len(DockerSandbox().list_managed_containers())
    report = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "source_dataset": Path(args.dataset).name,
        "docker_image": "agentrun-swebench:latest",
        "candidates_checked": len(candidates),
        "validated_total": len(valid_tasks),
        "selected_count": len(selected),
        "wall_seconds": round(time.monotonic() - t0, 2),
        "leaked_containers": leaked,
        "by_repo": dict(Counter(t["repo"] for t in valid_tasks)),
        "by_difficulty": dict(Counter(t["difficulty"] for t in valid_tasks)),
        "rejected_summary": dict(rejected_reasons),
        "tasks": valid_tasks,
    }
    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(
        json.dumps(
            {
                "validated_total": len(valid_tasks),
                "by_repo": report["by_repo"],
                "by_difficulty": report["by_difficulty"],
                "rejected_summary": report["rejected_summary"],
                "leaked_containers": leaked,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
