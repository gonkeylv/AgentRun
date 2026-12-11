"""Command-line interface for AgentRun."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import cast

from agentrun.models import RunResult, RunStatus, SandboxLimits
from agentrun.planner import OpenAICompatPlanner, Planner, ReplayPlanner
from agentrun.runner import AgentRunner, DurableRunner, FaultInjector, FaultPoint
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore
from agentrun.worker import Worker

_FAULT_POINTS = (
    "after_tool_call_before_tool_result",
    "after_step_artifact_staged_before_commit",
    "after_step_commit_before_next_step",
    "after_final_publish_before_run_commit",
)


def _make_planner(args: argparse.Namespace) -> Planner:
    if args.mode == "replay":
        plan_path = Path(args.plan) if args.plan else None
        return ReplayPlanner(plan_path=plan_path)
    return OpenAICompatPlanner(
        base_url=args.llm_base_url,
        model=args.llm_model,
    )


def _make_limits(args: argparse.Namespace) -> SandboxLimits:
    return SandboxLimits(
        image=args.image,
        cpus=args.cpus,
        memory=args.memory,
        pids_limit=args.pids_limit,
        timeout_seconds=args.timeout,
    )


def _make_fault_injector(args: argparse.Namespace) -> FaultInjector | None:
    if not getattr(args, "fault_point", None):
        return None
    return FaultInjector(
        point=cast(FaultPoint, args.fault_point),
        target_step=args.fault_step,
        mode="exit",
    )


def _cmd_sandbox_check(args: argparse.Namespace) -> int:
    limits = SandboxLimits(image=args.image, timeout_seconds=15.0)
    sandbox = DockerSandbox(default_limits=limits)
    ok, detail = sandbox.check_available(args.image)
    if not ok:
        print(f"[FAIL] {detail}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="agentrun-check-") as td:
        root = Path(td)
        in_dir = root / "in"
        work_dir = root / "work"
        in_dir.mkdir()
        work_dir.mkdir()
        (in_dir / "probe.txt").write_text("hello", encoding="utf-8")

        res = sandbox.run_python(
            code="print('agentrun-sandbox-ok')",
            input_dir=in_dir,
            work_dir=work_dir,
            run_id="check",
            step_id="smoke",
        )
        leaked = sandbox.list_managed_containers(run_id="check")
        if res.exit_code != 0 or "agentrun-sandbox-ok" not in res.stdout or leaked:
            print(
                f"[FAIL] Sandbox smoke test failed: exit={res.exit_code}, "
                f"stdout={res.stdout!r}, stderr={res.stderr!r}, leaked={leaked}",
                file=sys.stderr,
            )
            return 1

    print(
        f"[OK] Sandbox image '{args.image}' verified "
        f"({res.duration_ms} ms, 0 leaked containers)."
    )
    return 0


def _print_result(result: RunResult) -> None:
    print(
        json.dumps(
            {
                "run_id": result.run_id,
                "status": result.status.value,
                "planner": result.plan.planner_name if result.plan else None,
                "model": result.plan.model_name if result.plan else None,
                "steps": len(result.steps),
                "verified": result.verification.passed if result.verification else False,
                "output_dir": result.output_dir,
                "duration_ms": result.duration_ms,
                "error": result.error,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def _cmd_submit(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).resolve()
    store = SQLiteStore(data_dir / "agentrun.db")
    rec, created = store.submit_run(
        goal=args.goal,
        input_file=Path(args.input),
        output_dir=Path(args.output),
        work_root=data_dir / "workspaces",
        request_key=args.request_key,
        max_calls=args.max_calls,
        max_tokens=args.max_tokens,
        deadline_seconds=args.deadline,
    )
    print(
        json.dumps(
            {
                "run_id": rec.run_id,
                "created": created,
                "status": rec.status.value,
                "request_key": rec.request_key,
                "output_dir": rec.output_dir,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    limits = _make_limits(args)
    sandbox = DockerSandbox(default_limits=limits)
    planner = _make_planner(args)

    if args.data_dir:
        data_dir = Path(args.data_dir).resolve()
        store = SQLiteStore(data_dir / "agentrun.db")
        runner = DurableRunner(
            store=store,
            sandbox=sandbox,
            planner=planner,
            work_root=data_dir / "workspaces",
            limits=limits,
            fault_injector=_make_fault_injector(args),
            step_token_cost=args.step_token_cost,
        )
        run_id, _ = runner.submit(
            input_csv=Path(args.input),
            goal=args.goal,
            output_dir=Path(args.output),
            request_key=args.request_key,
            max_calls=args.max_calls,
            max_tokens=args.max_tokens,
            deadline_seconds=args.deadline,
        )
        result = runner.execute_run(run_id)
    else:
        stateless = AgentRunner(sandbox=sandbox, planner=planner, limits=limits)
        result = stateless.run(
            input_csv=Path(args.input),
            goal=args.goal,
            output_dir=Path(args.output),
        )

    _print_result(result)
    return 0 if result.status == RunStatus.SUCCEEDED else 1


def _cmd_resume(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).resolve()
    store = SQLiteStore(data_dir / "agentrun.db")
    limits = _make_limits(args)
    sandbox = DockerSandbox(default_limits=limits)
    planner = _make_planner(args)
    runner = DurableRunner(
        store=store,
        sandbox=sandbox,
        planner=planner,
        work_root=data_dir / "workspaces",
        limits=limits,
        fault_injector=_make_fault_injector(args),
        step_token_cost=args.step_token_cost,
    )
    result = runner.execute_run(args.run_id)
    _print_result(result)
    return 0 if result.status == RunStatus.SUCCEEDED else 1


def _cmd_worker(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).resolve()
    store = SQLiteStore(data_dir / "agentrun.db")
    limits = _make_limits(args)
    sandbox = DockerSandbox(default_limits=limits)
    planner = _make_planner(args)
    worker = Worker(
        store=store,
        sandbox=sandbox,
        planner=planner,
        work_root=data_dir / "workspaces",
        worker_id=args.worker_id,
        lease_seconds=args.lease_seconds,
        poll_interval=args.poll_interval,
        limits=limits,
        fault_injector=_make_fault_injector(args),
        step_token_cost=args.step_token_cost,
    )
    if args.until_idle:
        results = worker.run_until_idle(
            max_runs=args.max_runs,
            wait_for_active_leases=not args.no_wait_active,
        )
    else:
        results = worker.run_forever()

    print(
        json.dumps(
            {
                "worker_id": worker.worker_id,
                "completed_runs": len(results),
                "run_ids": [r.run_id for r in results],
                "statuses": [r.status.value for r in results],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from agentrun.api import create_app

    app = create_app(data_dir=Path(args.data_dir))
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _add_runtime_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--mode", choices=["replay", "llm"], default="replay")
    parser.add_argument("--plan", default=None, help="Optional ReplayPlanner JSON plan path.")
    parser.add_argument("--llm-base-url", default=None)
    parser.add_argument("--llm-model", default=None)
    parser.add_argument("--image", default="agentrun-sandbox:latest")
    parser.add_argument("--cpus", type=float, default=1.0)
    parser.add_argument("--memory", default="512m")
    parser.add_argument("--pids-limit", type=int, default=128)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--fault-point", choices=_FAULT_POINTS, default=None)
    parser.add_argument("--fault-step", default=None)
    parser.add_argument("--step-token-cost", type=int, default=0)


def _add_budget_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-calls", type=int, default=20)
    parser.add_argument("--max-tokens", type=int, default=None)
    parser.add_argument("--deadline", type=float, default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentrun", description="AgentRun CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("sandbox-check", help="Verify Docker sandbox image and cleanup.")
    p_check.add_argument("--image", default="agentrun-sandbox:latest")
    p_check.set_defaults(func=_cmd_sandbox_check)

    p_submit = sub.add_parser("submit", help="Idempotently enqueue a durable run in SQLite.")
    p_submit.add_argument("--data-dir", required=True)
    p_submit.add_argument("--input", required=True)
    p_submit.add_argument("--output", required=True)
    p_submit.add_argument("--request-key", default=None)
    p_submit.add_argument(
        "--goal",
        default=(
            "Inspect CSV quality, clean duplicates/anomalies, "
            "compute regional stats, and write summary."
        ),
    )
    _add_budget_args(p_submit)
    p_submit.set_defaults(func=_cmd_submit)

    p_run = sub.add_parser("run", help="Run a CSV analysis task inside the isolated sandbox.")
    p_run.add_argument("--input", required=True, help="Path to input CSV file.")
    p_run.add_argument(
        "--goal",
        default=(
            "Inspect CSV quality, clean duplicates/anomalies, "
            "compute regional stats, and write summary."
        ),
    )
    p_run.add_argument(
        "--output", required=True, help="Directory for verified published artifacts."
    )
    p_run.add_argument(
        "--data-dir",
        default=None,
        help="Enable SQLite WAL durable mode under this directory.",
    )
    p_run.add_argument(
        "--request-key",
        default=None,
        help="Idempotency key for deduplicated submission (requires --data-dir).",
    )
    _add_budget_args(p_run)
    _add_runtime_args(p_run)
    p_run.set_defaults(func=_cmd_run)

    p_resume = sub.add_parser("resume", help="Resume a crashed or pending durable run.")
    p_resume.add_argument("--data-dir", required=True, help="SQLite WAL data directory.")
    p_resume.add_argument("--run-id", required=True, help="Run ID to resume.")
    _add_runtime_args(p_resume)
    p_resume.set_defaults(func=_cmd_resume)

    p_worker = sub.add_parser("worker", help="Run a background queue worker consuming leased runs.")
    p_worker.add_argument("--data-dir", required=True)
    p_worker.add_argument("--worker-id", default=None)
    p_worker.add_argument("--lease-seconds", type=float, default=15.0)
    p_worker.add_argument("--poll-interval", type=float, default=0.15)
    p_worker.add_argument("--until-idle", action="store_true")
    p_worker.add_argument("--no-wait-active", action="store_true")
    p_worker.add_argument("--max-runs", type=int, default=None)
    _add_runtime_args(p_worker)
    p_worker.set_defaults(func=_cmd_worker)

    p_serve = sub.add_parser("serve", help="Start the AgentRun FastAPI control plane.")
    p_serve.add_argument("--data-dir", required=True)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
