"""Isolated runner executing Official SWE-agent/mini-swe-agent on one coding exercise.

Invoked inside `~/.venvs/miniswe/bin/python` by `bench/benchmark_miniswe_polyglot_h2h.py`
so `mini-swe-agent` runs with its exact native `DefaultAgent`, `DockerEnvironment`,
`LitellmModel`, and built-in `default.yaml` templates without dependency conflicts.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from minisweagent.agents.default import DefaultAgent
from minisweagent.config import get_config_from_spec
from minisweagent.environments.docker import DockerEnvironment
from minisweagent.models.litellm_model import LitellmModel


def _extract_token_totals(messages: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Sum prompt, completion, and cached tokens from mini-swe-agent trajectory extras."""
    prompt_total = 0
    completion_total = 0
    cached_total = 0
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        extra = msg.get("extra") or {}
        resp = extra.get("response") or {}
        usage = resp.get("usage") or {}
        prompt_total += int(usage.get("prompt_tokens") or 0)
        completion_total += int(usage.get("completion_tokens") or 0)
        details = usage.get("prompt_tokens_details") or {}
        cached_total += int(
            details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0
        )
    return prompt_total, completion_total, cached_total


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-repo", required=True)
    parser.add_argument("--tests-dir", default="")
    parser.add_argument("--prompt-file", required=True)
    parser.add_argument("--result-json", required=True)
    parser.add_argument("--llm-base-url", required=True)
    parser.add_argument("--llm-model", required=True)
    parser.add_argument("--step-limit", type=int, default=10)
    parser.add_argument("--docker-image", default="agentrun-sandbox:latest")
    parser.add_argument("--disable-thinking", action="store_true")
    args = parser.parse_args()

    api_key = os.environ.get("AGENTRUN_LLM_API_KEY", "")
    os.environ["OPENAI_API_KEY"] = api_key
    os.environ["OPENAI_API_BASE"] = args.llm_base_url
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

    prompt_text = Path(args.prompt_file).read_text(encoding="utf-8")
    if args.tests_dir:
        task_text = (
            f"{prompt_text}\n\n"
            "You are inside `/workspace/work`. To run the official pytest suite against your "
            "solution, run:\n"
            "PYTHONPATH=/workspace/work pytest -q --tb=short -o cache_dir=/tmp/.pytest_cache "
            "/workspace/input\n"
            "Do NOT modify anything outside `/workspace/work`. Once all tests pass, finish with "
            "`echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`."
        )
    else:
        task_text = (
            f"{prompt_text}\n\n"
            "You are inside `/workspace/work` (the repository root). Explore the codebase, "
            "reproduce and fix the issue, run relevant existing tests inside the repository, "
            "and when finished issue `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`."
        )

    cfg = get_config_from_spec("mini")
    agent_cfg = dict(cfg.get("agent") or {})
    agent_cfg.pop("agent_class", None)
    agent_cfg["step_limit"] = args.step_limit
    agent_cfg["cost_limit"] = 0.0
    agent_cfg["wall_time_limit_seconds"] = 360

    model_cfg = dict(cfg.get("model") or {})
    model_cfg.pop("model_class", None)
    model_kwargs = dict(model_cfg.get("model_kwargs") or {})
    model_kwargs["temperature"] = 0
    model_kwargs["api_base"] = args.llm_base_url
    model_kwargs["api_key"] = api_key
    model_kwargs["timeout"] = 120
    model_kwargs["num_retries"] = 5
    if args.disable_thinking:
        model_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    model_cfg["model_kwargs"] = model_kwargs
    model_cfg["model_name"] = f"openai/{args.llm_model}"
    model_cfg["cost_tracking"] = "ignore_errors"

    env_cfg = dict(cfg.get("environment") or {})
    env_cfg.pop("environment_class", None)
    env_cfg["image"] = args.docker_image
    env_cfg["cwd"] = "/workspace/work"
    env_cfg["timeout"] = 45 if not args.tests_dir else 25
    run_args = [
        "--rm",
        "-v",
        f"{Path(args.work_repo).resolve()}:/workspace/work",
    ]
    if args.tests_dir:
        run_args.extend(["-v", f"{Path(args.tests_dir).resolve()}:/workspace/input:ro"])
    env_cfg["run_args"] = run_args

    t0 = time.monotonic()
    env = DockerEnvironment(**env_cfg)
    status = "completed"
    exit_status = ""
    err_msg: str | None = None
    steps = 0
    prompt_tok = 0
    comp_tok = 0
    cached_tok = 0
    try:
        model = LitellmModel(**model_cfg)
        agent = DefaultAgent(model, env, **agent_cfg)
        out = agent.run(task_text)
        exit_status = str(out.get("exit_status") or "")
        steps = sum(1 for m in agent.messages if m.get("role") == "assistant")
        prompt_tok, comp_tok, cached_tok = _extract_token_totals(agent.messages)
    except Exception as exc:
        status = "error"
        err_msg = f"{type(exc).__name__}: {exc}"
    finally:
        env.cleanup()

    payload = {
        "status": status,
        "exit_status": exit_status,
        "steps": steps,
        "prompt_tokens": prompt_tok,
        "completion_tokens": comp_tok,
        "cached_tokens": cached_tok,
        "total_tokens": prompt_tok + comp_tok,
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "error": err_msg,
    }
    Path(args.result_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
