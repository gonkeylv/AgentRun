"""Core data models for AgentRun."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class SandboxLimits(BaseModel):
    """Resource and isolation limits enforced on every sandbox container."""

    image: str = "agentrun-sandbox:latest"
    cpus: float = Field(default=1.0, gt=0)
    memory: str = "512m"
    pids_limit: int = Field(default=128, ge=16)
    timeout_seconds: float = Field(default=30.0, gt=0)
    network: str = "none"
    read_only_root: bool = True
    tmpfs_size: str = "64m"
    max_output_bytes: int = Field(default=8192, ge=256)


class SandboxExecResult(BaseModel):
    """Structured result from a single sandboxed command execution."""

    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    oom_killed: bool = False
    truncated: bool = False
    duration_ms: int = 0
    container_name: str = ""


class ToolCall(BaseModel):
    """A single structured tool invocation emitted by a planner."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """Never-throw structured result of a tool invocation."""

    call_id: str
    tool_name: str
    ok: bool
    exit_code: int | None = None
    output: str = ""
    error_code: str | None = None
    error_message: str | None = None
    truncated: bool = False
    duration_ms: int = 0
    container_name: str | None = None


class StepSpec(BaseModel):
    """Declarative specification for one execution step in a plan."""

    step_id: str
    description: str
    tool_call: ToolCall
    expected_artifacts: list[str] = Field(default_factory=list)


class ExecutionPlan(BaseModel):
    """Ordered multi-step plan produced by a planner."""

    planner_name: str
    model_name: str
    goal: str
    steps: list[StepSpec] = Field(min_length=1)


class StepExecutionRecord(BaseModel):
    """Recorded execution outcome of a single plan step."""

    step_id: str
    status: StepStatus
    tool_call: ToolCall
    tool_result: ToolResult
    produced_artifacts: list[str] = Field(default_factory=list)


class ArtifactRecord(BaseModel):
    """Metadata for a verified and published output artifact."""

    name: str
    path: str
    sha256: str
    size_bytes: int


class VerificationResult(BaseModel):
    """Outcome of host-side independent verification."""

    passed: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checked_artifacts: list[str] = Field(default_factory=list)


class RunResult(BaseModel):
    """Final outcome of an AgentRun execution."""

    run_id: str
    status: RunStatus
    goal: str
    input_file: str
    plan: ExecutionPlan | None = None
    steps: list[StepExecutionRecord] = Field(default_factory=list)
    verification: VerificationResult | None = None
    artifacts: list[ArtifactRecord] = Field(default_factory=list)
    output_dir: str | None = None
    duration_ms: int = 0
    error: str | None = None
