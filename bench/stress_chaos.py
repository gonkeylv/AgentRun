"""Large-scale stress and SIGKILL chaos test suite for AgentRun.

Covers 4 heavy scenarios:
1. 100,000-row CSV (~7-8 MB) inside 512m and 128m memory-capped containers.
2. Live FastAPI server + 120 concurrent HTTP POSTs (60 unique + 60 duplicate keys)
   competing with 8 OS worker processes executing 180 Docker containers concurrently.
3. Multi-crash gauntlet: 3 consecutive abrupt crashes on the exact same run_id.
4. External SIGKILL chaos storm: randomly killing live workers (kill -9) mid-container
   across 20 queued runs and auditing completion, byte-exactness, duplicates, and orphan leaks.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from agentrun.models import RunStatus, SandboxLimits
from agentrun.planner import ReplayPlanner
from agentrun.runner import DurableRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"
ARTIFACTS = ("checks.json", "report.json", "summary.md")


def _generate_large_csv(path: Path, num_rows: int, seed: int = 42) -> None:
    rng = random.Random(seed)
    regions = ["North", "South", "East", "West", "Central"]
    categories = ["Compute", "Storage", "Network", "Database", "AI"]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["order_id", "order_date", "region", "category", "amount", "status"])
        for i in range(1, num_rows + 1):
            # Inject ~2% duplicate order_ids
            oid_num = i - 1 if (i > 1 and i % 50 == 0) else i
            oid = f"ORD-{oid_num:07d}"
            day = (i % 28) + 1
            date = f"2026-11-{day:02d}"
            region = "" if i % 100 == 0 else rng.choice(regions)
            category = rng.choice(categories)
            if i % 200 == 0:
                amount = ""
                status = "pending"
            elif i % 250 == 0:
                amount = f"-{rng.uniform(10.0, 200.0):.2f}"
                status = "refunded"
            elif i % 120 == 0:
                amount = f"{rng.uniform(5100.0, 12000.0):.2f}"
                status = "completed"
            else:
                amount = f"{rng.uniform(25.0, 2500.0):.2f}"
                status = "completed"
            writer.writerow([oid, date, region, category, amount, status])


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _artifact_bytes(out_dir: Path) -> dict[str, bytes]:
    return {name: (out_dir / name).read_bytes() for name in ARTIFACTS}


def suite_1_large_csv(base_dir: Path, rows: int = 100_000) -> dict[str, Any]:
    suite_dir = base_dir / "suite1_large_csv"
    suite_dir.mkdir(parents=True, exist_ok=True)
    csv_path = suite_dir / f"orders_{rows}.csv"
    _generate_large_csv(csv_path, num_rows=rows)
    csv_mb = round(csv_path.stat().st_size / (1024 * 1024), 2)

    results: list[dict[str, Any]] = []
    for mem_limit in ("512m", "128m"):
        data_dir = suite_dir / f"data_{mem_limit}"
        out_dir = suite_dir / f"out_{mem_limit}"
        store = SQLiteStore(data_dir / "agentrun.db")
        limits = SandboxLimits(memory=mem_limit, timeout_seconds=60.0)
        sandbox = DockerSandbox(default_limits=limits)
        runner = DurableRunner(
            store=store,
            sandbox=sandbox,
            planner=ReplayPlanner(),
            work_root=data_dir / "workspaces",
            limits=limits,
        )
        run_id, _ = runner.submit(
            input_csv=csv_path,
            goal=f"Analyze {rows}-row CSV under {mem_limit} cap",
            output_dir=out_dir,
            request_key=f"large-{rows}-{mem_limit}",
        )
        t0 = time.monotonic()
        res = runner.execute_run(run_id)
        total_ms = int((time.monotonic() - t0) * 1000)
        step_durations = {s.step_id: s.tool_result.duration_ms for s in res.steps}
        results.append(
            {
                "memory_limit": mem_limit,
                "status": res.status.value,
                "verified": res.verification.passed if res.verification else False,
                "total_ms": total_ms,
                "step_durations_ms": step_durations,
                "error": res.error,
                "leaked_containers": len(sandbox.list_managed_containers(run_id=run_id)),
            }
        )

    return {
        "rows": rows,
        "csv_size_mb": csv_mb,
        "runs": results,
        "passed": all(
            r["status"] == "succeeded" and r["verified"] and r["leaked_containers"] == 0
            for r in results
        ),
    }


def suite_2_api_and_8_worker_storm(
    base_dir: Path,
    num_unique_tasks: int = 60,
    num_workers: int = 8,
) -> dict[str, Any]:
    suite_dir = base_dir / "suite2_storm"
    data_dir = suite_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    port = _free_port()

    # Pre-initialize DB before spawning server & workers
    store = SQLiteStore(data_dir / "agentrun.db")

    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "agentrun.cli",
            "serve",
            "--data-dir",
            str(data_dir),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    worker_procs: list[subprocess.Popen[str]] = []
    http_errors: list[str] = []
    t0 = time.monotonic()

    try:
        # Wait for FastAPI health
        base_url = f"http://127.0.0.1:{port}"
        ready = False
        for _ in range(50):
            try:
                r = httpx.get(f"{base_url}/health", timeout=2.0)
                if r.status_code == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.1)
        if not ready:
            raise RuntimeError("FastAPI server failed to start.")

        # Spawn 8 persistent OS worker processes BEFORE HTTP storm so DB contention is maximal
        for w in range(num_workers):
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "agentrun.cli",
                    "worker",
                    "--data-dir",
                    str(data_dir),
                    "--worker-id",
                    f"storm-w{w + 1}",
                    "--lease-seconds",
                    "25",
                    "--poll-interval",
                    "0.05",
                    "--mode",
                    "replay",
                    "--plan",
                    str(SAMPLE_PLAN),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            worker_procs.append(proc)

        # Fire 2 * num_unique_tasks concurrent HTTP POSTs (each key sent twice simultaneously)
        csv_text = SAMPLE_CSV.read_text(encoding="utf-8")
        requests_plan = [
            (f"storm-key-{i:03d}", i) for i in range(num_unique_tasks)
        ] * 2
        random.Random(7).shuffle(requests_plan)

        def _post_one(item: tuple[str, int]) -> tuple[int, str | None, bool | None]:
            key, idx = item
            try:
                with httpx.Client(timeout=30.0) as client:
                    resp = client.post(
                        f"{base_url}/runs",
                        headers={"Idempotency-Key": key},
                        json={
                            "goal": f"Storm task {idx}",
                            "input_filename": "orders_sample.csv",
                            "input_csv_content": csv_text,
                        },
                    )
                if resp.status_code not in (200, 201):
                    return resp.status_code, None, None
                body = resp.json()
                return resp.status_code, body["run_id"], bool(body["created"])
            except Exception as exc:
                http_errors.append(str(exc))
                return 0, None, None

        t_http_start = time.monotonic()
        with ThreadPoolExecutor(max_workers=32) as pool:
            http_results = list(pool.map(_post_one, requests_plan))
        http_elapsed_s = round(time.monotonic() - t_http_start, 2)

        status_201 = sum(1 for code, _, _ in http_results if code == 201)
        status_200 = sum(1 for code, _, _ in http_results if code == 200)
        status_err = sum(1 for code, _, _ in http_results if code not in (200, 201))
        run_ids = {rid for _, rid, _ in http_results if rid is not None}

        # Wait until all submitted runs reach terminal status
        deadline = time.monotonic() + 180.0
        while time.monotonic() < deadline:
            runs = store.list_runs()
            if len(runs) >= num_unique_tasks and all(
                r.status not in (RunStatus.PENDING, RunStatus.RUNNING) for r in runs
            ):
                break
            time.sleep(0.25)

        total_wall_s = round(time.monotonic() - t0, 2)

        runs = store.list_runs()
        succeeded = sum(1 for r in runs if r.status == RunStatus.SUCCEEDED)
        failed = [
            {"run_id": r.run_id, "status": r.status.value, "error": r.error}
            for r in runs
            if r.status != RunStatus.SUCCEEDED
        ]
        dup_pubs = 0
        worker_counts: dict[str, int] = {}
        for r in runs:
            evs = store.list_events(r.run_id)
            pub_cnt = sum(1 for e in evs if e.event_type == "artifacts_published")
            if pub_cnt > 1:
                dup_pubs += pub_cnt - 1
            for e in evs:
                if e.event_type == "lease_claimed":
                    wid = str(e.payload.get("worker_id", "unknown"))
                    worker_counts[wid] = worker_counts.get(wid, 0) + 1

        # Check if any worker process crashed unexpectedly
        crashed_workers = []
        for idx, proc in enumerate(worker_procs):
            if proc.poll() is not None:
                _, err_txt = proc.communicate(timeout=5)
                crashed_workers.append(
                    {
                        "worker": f"storm-w{idx + 1}",
                        "code": proc.returncode,
                        "stderr": err_txt[-500:],
                    }
                )

        leaked = len(DockerSandbox().list_managed_containers())
        return {
            "num_unique_tasks": num_unique_tasks,
            "total_http_requests": len(requests_plan),
            "num_workers": num_workers,
            "http_elapsed_s": http_elapsed_s,
            "http_201": status_201,
            "http_200_dedup": status_200,
            "http_errors_count": status_err + len(http_errors),
            "http_error_samples": http_errors[:5],
            "distinct_run_ids": len(run_ids),
            "succeeded": succeeded,
            "failed_samples": failed[:5],
            "crashed_workers": crashed_workers,
            "duplicate_publications": dup_pubs,
            "wall_seconds": total_wall_s,
            "throughput_runs_per_min": round((succeeded / total_wall_s) * 60.0, 2)
            if total_wall_s > 0
            else 0.0,
            "worker_distribution": worker_counts,
            "leaked_containers": leaked,
            "passed": (
                status_err == 0
                and len(http_errors) == 0
                and len(run_ids) == num_unique_tasks
                and succeeded == num_unique_tasks
                and dup_pubs == 0
                and len(crashed_workers) == 0
                and leaked == 0
            ),
        }
    finally:
        for proc in worker_procs:
            if proc.poll() is None:
                proc.terminate()
        for proc in worker_procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server_proc.kill()


def suite_3_multi_crash_same_run(base_dir: Path) -> dict[str, Any]:
    suite_dir = base_dir / "suite3_multicrash"
    b_data = suite_dir / "base_data"
    b_out = suite_dir / "base_out"
    b_store = SQLiteStore(b_data / "agentrun.db")
    b_runner = DurableRunner(
        store=b_store,
        sandbox=DockerSandbox(),
        planner=ReplayPlanner(plan_path=SAMPLE_PLAN),
        work_root=b_data / "workspaces",
    )
    b_id, _ = b_runner.submit(
        input_csv=SAMPLE_CSV, goal="Baseline", output_dir=b_out, request_key="mc-base"
    )
    assert b_runner.execute_run(b_id).status == RunStatus.SUCCEEDED
    baseline = _artifact_bytes(b_out)

    data_dir = suite_dir / "mc_data"
    out_dir = suite_dir / "mc_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    rec, _ = store.submit_run(
        goal="Triple crash same run",
        input_file=SAMPLE_CSV,
        output_dir=out_dir,
        work_root=data_dir / "workspaces",
        request_key="mc-triple",
    )

    def _run_resume(fp: str | None = None, fs: str | None = None) -> int:
        cmd = [
            sys.executable,
            "-m",
            "agentrun.cli",
            "resume",
            "--data-dir",
            str(data_dir),
            "--run-id",
            rec.run_id,
            "--mode",
            "replay",
            "--plan",
            str(SAMPLE_PLAN),
        ]
        if fp:
            cmd.extend(["--fault-point", fp])
        if fs:
            cmd.extend(["--fault-step", fs])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        return proc.returncode

    c1 = _run_resume("after_tool_call_before_tool_result", "step_1_inspect")
    c2 = _run_resume("after_step_artifact_staged_before_commit", "step_2_analyze")
    c3 = _run_resume("after_final_publish_before_run_commit", None)
    final_code = _run_resume()

    final_run = store.get_run(rec.run_id)
    tx = store.load_transcript(rec.run_id)
    leaked = len(DockerSandbox().list_managed_containers(run_id=rec.run_id))
    byte_match = _artifact_bytes(out_dir) == baseline if out_dir.is_dir() else False
    return {
        "crash_exit_codes": [c1, c2, c3],
        "final_exit_code": final_code,
        "final_status": final_run.status.value if final_run else "missing",
        "dangling_calls_remaining": len(tx.find_dangling_tool_calls()),
        "byte_exact_match": byte_match,
        "step_attempts": {s.step_id: s.attempt_count for s in store.list_steps(rec.run_id)},
        "leaked_containers": leaked,
        "passed": (
            [c1, c2, c3] == [137, 137, 137]
            and final_code == 0
            and final_run is not None
            and final_run.status == RunStatus.SUCCEEDED
            and len(tx.find_dangling_tool_calls()) == 0
            and byte_match
            and leaked == 0
        ),
    }


def suite_4_sigkill_chaos_storm(
    base_dir: Path,
    num_tasks: int = 20,
    num_workers: int = 4,
    num_kills: int = 6,
) -> dict[str, Any]:
    suite_dir = base_dir / "suite4_chaos"
    suite_dir.mkdir(parents=True, exist_ok=True)
    # 5,000-row CSV so containers stay busy long enough to be caught mid-execution by SIGKILL
    chaos_csv = suite_dir / "chaos_orders.csv"
    _generate_large_csv(chaos_csv, num_rows=5000, seed=99)

    # Compute baseline
    b_data = suite_dir / "base_data"
    b_out = suite_dir / "base_out"
    b_store = SQLiteStore(b_data / "agentrun.db")
    b_runner = DurableRunner(
        store=b_store,
        sandbox=DockerSandbox(),
        planner=ReplayPlanner(),
        work_root=b_data / "workspaces",
    )
    b_id, _ = b_runner.submit(
        input_csv=chaos_csv, goal="Chaos baseline", output_dir=b_out, request_key="chaos-base"
    )
    assert b_runner.execute_run(b_id).status == RunStatus.SUCCEEDED
    baseline = _artifact_bytes(b_out)

    data_dir = suite_dir / "chaos_data"
    out_root = suite_dir / "chaos_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    run_ids: list[str] = []
    for i in range(num_tasks):
        rec, _ = store.submit_run(
            goal=f"Chaos task {i}",
            input_file=chaos_csv,
            output_dir=out_root / f"run_{i:02d}",
            work_root=data_dir / "workspaces",
            request_key=f"chaos-task-{i:02d}",
        )
        run_ids.append(rec.run_id)

    worker_seq = 0
    active_workers: list[tuple[str, subprocess.Popen[str]]] = []

    def _spawn_chaos_worker() -> tuple[str, subprocess.Popen[str]]:
        nonlocal worker_seq
        worker_seq += 1
        wid = f"chaos-w{worker_seq}"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agentrun.cli",
                "worker",
                "--data-dir",
                str(data_dir),
                "--worker-id",
                wid,
                "--lease-seconds",
                "4.0",
                "--poll-interval",
                "0.1",
                "--mode",
                "replay",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return wid, proc

    kills_executed = 0
    rng = random.Random(123)
    t0 = time.monotonic()

    try:
        for _ in range(num_workers):
            active_workers.append(_spawn_chaos_worker())

        # Randomly SIGKILL live workers while tasks are mid-flight, then replace them
        while kills_executed < num_kills:
            time.sleep(0.9)
            pending_or_running = store.count_pending_or_active_runs()
            if pending_or_running == 0:
                break
            alive = [(wid, p) for wid, p in active_workers if p.poll() is None]
            if not alive:
                break
            victim_wid, victim_proc = rng.choice(alive)
            os.kill(victim_proc.pid, signal.SIGKILL)
            victim_proc.wait(timeout=5)
            kills_executed += 1
            active_workers = [(w, p) for w, p in active_workers if w != victim_wid]
            active_workers.append(_spawn_chaos_worker())

        # Wait for replacement & surviving workers to drain all runs (including lease takeovers)
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            if store.count_pending_or_active_runs() == 0:
                break
            time.sleep(0.25)

        elapsed_s = round(time.monotonic() - t0, 2)

        # Give any in-flight docker rm -f a tiny settle beat before auditing leaks
        time.sleep(1.0)

        succeeded = 0
        byte_matches = 0
        dup_pubs = 0
        dangling_total = 0
        reclaimed_leases = 0
        healed_calls = 0
        reaped_orphans = 0

        for rid in run_ids:
            rec = store.get_run(rid)
            if rec is not None and rec.status == RunStatus.SUCCEEDED:
                succeeded += 1
                if _artifact_bytes(Path(rec.output_dir)) == baseline:
                    byte_matches += 1
            evs = store.list_events(rid)
            pub_cnt = sum(1 for e in evs if e.event_type == "artifacts_published")
            if pub_cnt > 1:
                dup_pubs += pub_cnt - 1
            reclaimed_leases += sum(1 for e in evs if e.event_type == "lease_reclaimed")
            healed_calls += sum(1 for e in evs if e.event_type == "tool_call_healed")
            reaped_orphans += sum(
                len(e.payload.get("containers", []))
                for e in evs
                if e.event_type == "orphan_containers_reaped"
            )
            dangling_total += len(store.load_transcript(rid).find_dangling_tool_calls())

        leaked_names = DockerSandbox().list_managed_containers()
        return {
            "num_tasks": num_tasks,
            "num_workers": num_workers,
            "sigkills_executed": kills_executed,
            "elapsed_s": elapsed_s,
            "succeeded": succeeded,
            "byte_exact_matches": byte_matches,
            "reclaimed_leases": reclaimed_leases,
            "healed_dangling_calls": healed_calls,
            "orphan_containers_reaped": reaped_orphans,
            "dangling_calls_remaining": dangling_total,
            "duplicate_publications": dup_pubs,
            "leaked_containers_count": len(leaked_names),
            "leaked_container_samples": leaked_names[:10],
            "passed": (
                succeeded == num_tasks
                and byte_matches == num_tasks
                and dup_pubs == 0
                and dangling_total == 0
                and len(leaked_names) == 0
            ),
        }
    finally:
        for _, proc in active_workers:
            if proc.poll() is None:
                proc.terminate()
        for _, proc in active_workers:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AgentRun large-scale stress & chaos suite.")
    parser.add_argument("--large-rows", type=int, default=100_000)
    parser.add_argument("--storm-tasks", type=int, default=60)
    parser.add_argument("--storm-workers", type=int, default=8)
    parser.add_argument("--chaos-tasks", type=int, default=20)
    parser.add_argument("--chaos-kills", type=int, default=6)
    parser.add_argument("--output-json", default=None)
    args = parser.parse_args()

    # Clean up any leftover containers from prior manual experiments before starting
    sb = DockerSandbox()
    for name in sb.list_managed_containers():
        sb.cleanup_container(name)

    with tempfile.TemporaryDirectory(prefix="agentrun-stress-") as td:
        base = Path(td)
        s1 = suite_1_large_csv(base, rows=args.large_rows)
        s2 = suite_2_api_and_8_worker_storm(
            base, num_unique_tasks=args.storm_tasks, num_workers=args.storm_workers
        )
        s3 = suite_3_multi_crash_same_run(base)
        s4 = suite_4_sigkill_chaos_storm(
            base, num_tasks=args.chaos_tasks, num_workers=4, num_kills=args.chaos_kills
        )

    report = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "suite_1_large_csv": s1,
        "suite_2_api_8_worker_storm": s2,
        "suite_3_multi_crash_same_run": s3,
        "suite_4_sigkill_chaos_storm": s4,
        "all_passed": bool(s1["passed"] and s2["passed"] and s3["passed"] and s4["passed"]),
    }

    encoded = json.dumps(report, indent=2)
    if args.output_json:
        Path(args.output_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output_json).write_text(encoded + "\n", encoding="utf-8")
    print(encoded)

    # Clean up any leaked containers if suite 4 exposed a leak bug, so host stays tidy
    if not s4["passed"]:
        for name in sb.list_managed_containers():
            sb.cleanup_container(name)

    shutil.rmtree(base, ignore_errors=True)
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
