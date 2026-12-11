"""Planners for AgentRun: deterministic ReplayPlanner and OpenAI-compatible LLM planner."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx

from agentrun.models import ExecutionPlan, StepSpec, ToolCall


class Planner(ABC):
    """Abstract planner interface producing a structured ExecutionPlan."""

    @abstractmethod
    def create_plan(
        self,
        *,
        goal: str,
        input_filename: str,
        csv_preview: str,
        available_tools: list[dict[str, Any]],
    ) -> ExecutionPlan:
        """Produce a validated multi-step execution plan."""


class ReplayPlanner(Planner):
    """Deterministic zero-cost planner for repeatable tests, fault injection, and benchmarks."""

    def __init__(self, plan_path: Path | None = None, plan: ExecutionPlan | None = None) -> None:
        self._plan_path = plan_path
        self._fixed_plan = plan

    def create_plan(
        self,
        *,
        goal: str,
        input_filename: str,
        csv_preview: str,
        available_tools: list[dict[str, Any]],
    ) -> ExecutionPlan:
        if self._fixed_plan is not None:
            return self._fixed_plan.model_copy(deep=True)

        if self._plan_path is not None:
            raw = self._plan_path.read_text(encoding="utf-8")
            return ExecutionPlan.model_validate_json(raw)

        # Build a deterministic 3-step plan inferred from the CSV header
        reader = csv.reader(io.StringIO(csv_preview))
        columns = next(reader, [])
        id_col = "order_id" if "order_id" in columns else (columns[0] if columns else "id")
        group_col = (
            "region" if "region" in columns else (columns[1] if len(columns) > 1 else id_col)
        )
        amount_col = (
            "amount" if "amount" in columns else (columns[-1] if columns else "amount")
        )

        return ExecutionPlan(
            planner_name="replay",
            model_name="deterministic-replay-v1",
            goal=goal,
            steps=[
                StepSpec(
                    step_id="step_1_inspect",
                    description="Inspect CSV schema, duplicates, and missing values.",
                    tool_call=ToolCall(
                        call_id="call_step_1",
                        tool_name="inspect_csv",
                        arguments={
                            "input_file": input_filename,
                            "id_column": id_col,
                            "required_columns": columns,
                            "output_file": "checks.json",
                        },
                    ),
                    expected_artifacts=["checks.json"],
                ),
                StepSpec(
                    step_id="step_2_analyze",
                    description="Clean duplicates/invalid values and compute grouped statistics.",
                    tool_call=ToolCall(
                        call_id="call_step_2",
                        tool_name="analyze_csv",
                        arguments={
                            "input_file": input_filename,
                            "id_column": id_col,
                            "group_by": group_col,
                            "amount_column": amount_col,
                            "anomaly_threshold": 5000.0,
                            "output_file": "report.json",
                        },
                    ),
                    expected_artifacts=["report.json"],
                ),
                StepSpec(
                    step_id="step_3_summarize",
                    description="Generate Markdown summary from checks.json and report.json.",
                    tool_call=ToolCall(
                        call_id="call_step_3",
                        tool_name="generate_summary",
                        arguments={
                            "checks_file": "checks.json",
                            "report_file": "report.json",
                            "title": "AgentRun Analysis Summary",
                            "output_file": "summary.md",
                        },
                    ),
                    expected_artifacts=["summary.md"],
                ),
            ],
        )


def _extract_json_object(text: str) -> dict[str, Any]:
    """Extract a JSON object from raw text or Markdown fenced blocks."""
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL)
    if fence:
        stripped = fence.group(1)
    else:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start != -1 and end != -1 and end > start:
            stripped = stripped[start : end + 1]
    data = json.loads(stripped)
    if not isinstance(data, dict):
        raise ValueError("LLM plan response must be a JSON object.")
    return data


class OpenAICompatPlanner(Planner):
    """Planner calling any OpenAI-compatible /chat/completions API (Ollama, BigModel, OpenAI)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("AGENTRUN_LLM_BASE_URL") or "http://127.0.0.1:11434/v1"
        ).rstrip("/")
        self.model = model or os.environ.get("AGENTRUN_LLM_MODEL") or "qwen2.5:7b-instruct"
        self._api_key = api_key or os.environ.get("AGENTRUN_LLM_API_KEY") or "ollama"
        self.timeout_seconds = timeout_seconds

    def create_plan(
        self,
        *,
        goal: str,
        input_filename: str,
        csv_preview: str,
        available_tools: list[dict[str, Any]],
    ) -> ExecutionPlan:
        # Expose only the structured CSV tools to keep small local models highly reliable
        allowed_names = {"inspect_csv", "analyze_csv", "generate_summary"}
        planning_tools = [t for t in available_tools if t["name"] in allowed_names]
        system_prompt = (
            "You are AgentRun's planning engine. Output ONLY a valid JSON object (no prose) "
            "representing a 3-step plan that uses the allowed tools to produce checks.json, "
            "report.json, and summary.md.\n"
            "Required JSON shape:\n"
            "{\n"
            '  "steps": [\n'
            "    {\n"
            '      "step_id": "step_1_inspect",\n'
            '      "description": "...",\n'
            '      "tool_call": {\n'
            '        "call_id": "call_1",\n'
            '        "tool_name": "inspect_csv",\n'
            '        "arguments": {\n'
            '          "input_file": "<filename>", "id_column": "...",\n'
            '          "required_columns": [...], "output_file": "checks.json"\n'
            "        }\n"
            "      },\n"
            '      "expected_artifacts": ["checks.json"]\n'
            "    },\n"
            "    {\n"
            '      "step_id": "step_2_analyze",\n'
            '      "description": "...",\n'
            '      "tool_call": {\n'
            '        "call_id": "call_2",\n'
            '        "tool_name": "analyze_csv",\n'
            '        "arguments": {\n'
            '          "input_file": "<filename>", "id_column": "...", "group_by": "...",\n'
            '          "amount_column": "...", "anomaly_threshold": 5000.0,\n'
            '          "output_file": "report.json"\n'
            "        }\n"
            "      },\n"
            '      "expected_artifacts": ["report.json"]\n'
            "    },\n"
            "    {\n"
            '      "step_id": "step_3_summarize",\n'
            '      "description": "...",\n'
            '      "tool_call": {\n'
            '        "call_id": "call_3",\n'
            '        "tool_name": "generate_summary",\n'
            '        "arguments": {\n'
            '          "checks_file": "checks.json", "report_file": "report.json",\n'
            '          "title": "...", "output_file": "summary.md"\n'
            "        }\n"
            "      },\n"
            '      "expected_artifacts": ["summary.md"]\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "Rules:\n"
            "- Use exact column names from the CSV preview.\n"
            "- Output files MUST be checks.json, report.json, and summary.md.\n"
            "- Never invent tool names outside the provided tool list."
        )
        user_prompt = (
            f"Goal: {goal}\n"
            f"Input filename: {input_filename}\n"
            f"Allowed tools:\n{json.dumps(planning_tools, indent=2)}\n\n"
            f"CSV preview (header + sample rows):\n{csv_preview}"
        )

        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"

        with httpx.Client(timeout=self.timeout_seconds) as client:
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code == 400 and "response_format" in resp.text:
                payload.pop("response_format", None)
                resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            body = resp.json()

        content = body["choices"][0]["message"]["content"]
        parsed = _extract_json_object(content)
        parsed["planner_name"] = "openai_compat"
        parsed["model_name"] = self.model
        parsed["goal"] = goal
        return ExecutionPlan.model_validate(parsed)
