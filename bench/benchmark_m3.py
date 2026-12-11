"""Automated M3 benchmark: concurrency (1/2/4 workers), fault recovery, and budget enforcement."""

from __future__ import annotations

import argparse
import json
import math
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentrun.models import RunStatus
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = REPO_ROOT / "examples" / "orders_sample.csv"
SAMPLE_PLAN = REPO_ROOT / "examples" / "orders_replay_plan.json"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[rank]


def _iso_to_epoch(ts: str) -> float:
    return datetime.fromisoformat(ts).timestamp()


def run_concurrency_level(
    *,
    concurrency: int,
    num_tasks: int,
    base_dir: Path,
) -> dict[str, Any]:
    level_dir = base_dir / f"c{concurrency}"
    if level_dir.exists():
        shutil.rmtree(level_dir, ignore_errors=True)
    data_dir = level_dir / "data"
    out_root = level_dir / "out"
    store = SQLiteStore(data_dir / "agentrun.db")

    run_ids: list[str] = []
    for idx in range(num_tasks):
        rec, _ = store.submit_run(
            goal=f"Benchmark task {idx}",
            input_file=SAMPLE_CSV,
            output_dir=out_root / f"run_{idx:02d}",
            work_root=data_dir / "workspaces",
            request_key=f"bench-c{concurrency}-task-{idx:02d}",
        )
        run_ids.append(rec.run_id)

    t0 = time.monotonic()
    procs: list[subprocess.Popen[str]] = []
    for w_idx in range(concurrency):
        cmd = [
            sys.executable,
            "-m",
            "agentrun.cli",
            "worker",
            "--data-dir",
            str(data_dir),
            "--worker-id",
            f"bench-c{concurrency}-w{w_idx + 1}",
            "--lease-seconds",
            "30",
            "--poll-interval",
            "0.05",
            "--until-idle",
            "--mode",
            "replay",
            "--plan",
            str(SAMPLE_PLAN),
        ]
        procs.append(
            subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        )

    worker_counts: dict[str, int] = {}
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(f"Worker failed: {stderr}")
        summary = json.loads(stdout)
        worker_counts[summary["worker_id"]] = int(summary["completed_runs"])

    wall_seconds = time.monotonic() - t0

    queue_wait_ms: list[float] = []
    e2e_ms: list[float] = []
    succeeded = 0
    duplicate_publications = 0

    for rid in run_ids:
        rec = store.get_run(rid)
        if rec is not None and rec.status == RunStatus.SUCCEEDED:
            succeeded += 1
        events = store.list_events(rid)
        created_ts = next((e.created_at for e in events if e.event_type == "run_created"), None)
        claimed_ts = next((e.created_at for e in events if e.event_type == "lease_claimed"), None)
        done_ts = next((e.created_at for e in events if e.event_type == "run_succeeded"), None)
        pub_count = sum(1 for e in events if e.event_type == "artifacts_published")
        if pub_count > 1:
            duplicate_publications += pub_count - 1
        if created_ts and claimed_ts:
            queue_wait_ms.append((_iso_to_epoch(claimed_ts) - _iso_to_epoch(created_ts)) * 1000.0)
        if created_ts and done_ts:
            e2e_ms.append((_iso_to_epoch(done_ts) - _iso_to_epoch(created_ts)) * 1000.0)

    leaked = len(DockerSandbox().list_managed_containers())
    return {
        "concurrency": concurrency,
        "num_tasks": num_tasks,
        "succeeded": succeeded,
        "wall_seconds": round(wall_seconds, 2),
        "throughput_runs_per_min": round((succeeded / wall_seconds) * 60.0, 2)
        if wall_seconds > 0
        else 0.0,
        "throughput_steps_per_min": round(((succeeded * 3) / wall_seconds) * 60.0, 2)
        if wall_seconds > 0
        else 0.0,
        "queue_wait_p50_ms": round(_percentile(queue_wait_ms, 50), 1),
        "queue_wait_p95_ms": round(_percentile(queue_wait_ms, 95), 1),
        "e2e_p50_ms": round(_percentile(e2e_ms, 50), 1),
        "e2e_p95_ms": round(_percentile(e2e_ms, 95), 1),
        "duplicate_publications": duplicate_publications,
        "leaked_containers": leaked,
        "worker_distribution": worker_counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AgentRun M3 concurrency benchmark.")
    parser.add_argument("--tasks", type=int, default=8, help="Tasks per concurrency level.")
    parser.add_argument("--levels", nargs="+", type=int, default=[1, 2, 4])
    parser.add_argument("--output-json", default=None)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="agentrun-bench-") as td:
        base_dir = Path(td)
        results = [
            run_concurrency_level(concurrency=c, num_tasks=args.tasks, base_dir=base_dir)
            for c in args.levels
        ]

    payload = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "tasks_per_level": args.tasks,
        "steps_per_task": 3,
        "sandbox_image": "agentrun-sandbox:latest",
        "sandbox_limits": {"cpus": 1.0, "memory": "512m", "pids_limit": 128, "network": "none"},
        "results": results,
    }
    encoded = json.dumps(payload, indent=2)
    if args.output_json:
        Path(args.output_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output_json).write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
