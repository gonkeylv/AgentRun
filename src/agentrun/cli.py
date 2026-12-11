"""Command-line interface for AgentRun."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from agentrun.models import RunStatus, SandboxLimits
from agentrun.planner import OpenAICompatPlanner, Planner, ReplayPlanner
from agentrun.runner import AgentRunner
from agentrun.sandbox import DockerSandbox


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


def _cmd_run(args: argparse.Namespace) -> int:
    limits = SandboxLimits(
        image=args.image,
        cpus=args.cpus,
        memory=args.memory,
        pids_limit=args.pids_limit,
        timeout_seconds=args.timeout,
    )
    sandbox = DockerSandbox(default_limits=limits)

    planner: Planner
    if args.mode == "replay":
        plan_path = Path(args.plan) if args.plan else None
        planner = ReplayPlanner(plan_path=plan_path)
    else:
        planner = OpenAICompatPlanner(
            base_url=args.llm_base_url,
            model=args.llm_model,
        )

    runner = AgentRunner(sandbox=sandbox, planner=planner, limits=limits)
    result = runner.run(
        input_csv=Path(args.input),
        goal=args.goal,
        output_dir=Path(args.output),
    )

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
    return 0 if result.status == RunStatus.SUCCEEDED else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentrun", description="AgentRun CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("sandbox-check", help="Verify Docker sandbox image and cleanup.")
    p_check.add_argument("--image", default="agentrun-sandbox:latest")
    p_check.set_defaults(func=_cmd_sandbox_check)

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
    p_run.add_argument("--mode", choices=["replay", "llm"], default="replay")
    p_run.add_argument("--plan", default=None, help="Optional ReplayPlanner JSON plan path.")
    p_run.add_argument("--llm-base-url", default=None)
    p_run.add_argument("--llm-model", default=None)
    p_run.add_argument("--image", default="agentrun-sandbox:latest")
    p_run.add_argument("--cpus", type=float, default=1.0)
    p_run.add_argument("--memory", default="512m")
    p_run.add_argument("--pids-limit", type=int, default=128)
    p_run.add_argument("--timeout", type=float, default=30.0)
    p_run.set_defaults(func=_cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
