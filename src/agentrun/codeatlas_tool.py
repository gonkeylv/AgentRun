"""Host-mediated read-only CodeAtlas /search tool adapter for AgentRun.

Keeps Docker sandboxes strictly `--network none`: the host validates query parameters,
invokes CodeAtlas's read-only HTTP /search endpoint, truncates the response deterministically,
and wraps all failures as Never-Throw ToolResult objects.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError

from agentrun.models import ToolCall, ToolResult
from agentrun.sandbox import truncate_utf8


class CodeAtlasSearchArgs(BaseModel):
    query: str = Field(
        min_length=1, max_length=500, description="Natural-language or symbol query."
    )
    repo: str | None = Field(
        default=None, max_length=300, description="Optional repository path/id."
    )
    top_k: int = Field(
        default=6, ge=1, le=20, description="Number of ranked code snippets to return."
    )


class CodeAtlasGatewayTool:
    """Read-only host gateway invoking an external CodeAtlas v0.21 HTTP service."""

    TOOL_NAME = "codeatlas_search"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        default_repository: str | None = None,
        timeout_seconds: float = 15.0,
        max_output_bytes: int = 10240,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("AGENTRUN_CODEATLAS_URL") or "http://127.0.0.1:8000"
        ).rstrip("/")
        self.default_repository = default_repository
        self.timeout_seconds = timeout_seconds
        self.max_output_bytes = max_output_bytes

    def describe_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.TOOL_NAME,
                "description": (
                    "Read-only hybrid code search via CodeAtlas (Tree-sitter + BM25 + Vector + "
                    "Call-Graph RRF over host gateway). Prefer this first in large repositories "
                    "to locate the exact file paths, symbols, and line ranges for a bug."
                ),
                "parameters": CodeAtlasSearchArgs.model_json_schema(),
            },
        }

    def execute(self, tool_call: ToolCall) -> ToolResult:
        """Validate arguments and perform a bounded read-only CodeAtlas /search request."""
        started = time.monotonic()
        if tool_call.tool_name != self.TOOL_NAME:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="TOOL_NOT_ALLOWED",
                error_message=f"Expected tool '{self.TOOL_NAME}', got '{tool_call.tool_name}'.",
            )

        cleaned = {k: v for k, v in tool_call.arguments.items() if v is not None}
        try:
            args = CodeAtlasSearchArgs.model_validate(cleaned)
        except ValidationError as exc:
            msg, trunc = truncate_utf8(str(exc), 2048)
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=self.TOOL_NAME,
                ok=False,
                error_code="INVALID_ARGUMENTS",
                error_message=msg,
                truncated=trunc,
            )

        effective_repo = self.default_repository or args.repo
        payload: dict[str, Any] = {"query": args.query, "top_k": args.top_k}
        if effective_repo:
            payload["repository"] = effective_repo
            payload["repo"] = effective_repo

        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.post(f"{self.base_url}/search", json=payload)
                resp.raise_for_status()
                body = resp.json()
        except Exception as exc:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=self.TOOL_NAME,
                ok=False,
                error_code="CODEATLAS_UNAVAILABLE",
                error_message=f"CodeAtlas /search request failed: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        hits = body.get("results") or body.get("hits") or []
        formatted: list[dict[str, Any]] = []
        for item in hits[: args.top_k]:
            if not isinstance(item, dict):
                continue
            entry: dict[str, Any] = {
                "path": item.get("path") or item.get("file_path") or "",
                "start_line": item.get("start_line"),
                "end_line": item.get("end_line"),
                "symbol": item.get("symbol") or item.get("name"),
                "score": item.get("score"),
                "snippet": str(item.get("snippet") or item.get("content") or "")[:650],
            }
            for rk in ("lexical_rank", "vector_rank", "graph_rank"):
                if item.get(rk) is not None:
                    entry[rk] = item[rk]
            formatted.append(entry)

        raw_out = json.dumps({"query": args.query, "hits": formatted}, indent=2, ensure_ascii=False)
        clipped, trunc = truncate_utf8(raw_out, self.max_output_bytes)
        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=self.TOOL_NAME,
            ok=True,
            exit_code=0,
            output=clipped,
            truncated=trunc,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
