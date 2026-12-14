"""OpenAI-compatible multi-turn tool-calling LLM clients with real token usage tracking."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any

import httpx
from pydantic import BaseModel, Field

from agentrun.models import ToolCall


class HTTP400ProtocolError(RuntimeError):
    """Raised when message history violates OpenAI tool_call/tool_result pairing rules."""


def validate_openai_tool_protocol(messages: list[dict[str, Any]]) -> None:
    """Enforce OpenAI's strict tool_call <-> tool_result adjacency contract.

    Every assistant message containing tool_calls must be immediately followed by
    role='tool' messages covering every tool_call_id, and no orphan role='tool'
    message may appear without a preceding assistant tool_call.
    """
    pending_ids: set[str] = set()
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        if role == "tool":
            tcid = str(msg.get("tool_call_id") or "")
            if not pending_ids or tcid not in pending_ids:
                raise HTTP400ProtocolError(
                    f"HTTP 400: Orphan tool message at index {idx} "
                    f"(tool_call_id='{tcid}', expected one of {sorted(pending_ids)})."
                )
            pending_ids.remove(tcid)
            continue

        if pending_ids:
            raise HTTP400ProtocolError(
                f"HTTP 400: Assistant tool_calls {sorted(pending_ids)} were not answered "
                f"by role='tool' messages before message index {idx} (role='{role}')."
            )

        if role == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                tcid = str(tc.get("id") or "")
                if not tcid:
                    raise HTTP400ProtocolError(
                        f"HTTP 400: Missing tool_call id in assistant message at index {idx}."
                    )
                pending_ids.add(tcid)

    if pending_ids:
        raise HTTP400ProtocolError(
            f"HTTP 400: Trailing dangling tool_calls without tool responses: "
            f"{sorted(pending_ids)}."
        )


class LLMResponse(BaseModel):
    """Normalized multi-turn LLM response including tool calls and token accounting."""

    content: str = ""
    reasoning_content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model_name: str = ""
    finish_reason: str | None = None


class ToolCallingClient(ABC):
    """Abstract chat-completions client supporting multi-turn function/tool calling."""

    @abstractmethod
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        """Execute one chat completion turn and return normalized response + token usage."""


def _parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"_raw": raw}
    except json.JSONDecodeError:
        return {"_malformed_json": raw}


def _extract_fallback_tool_call(content: str, allowed_names: set[str]) -> list[ToolCall]:
    """Fallback parser if a small local model emits a JSON tool call in content text."""
    stripped = content.strip()
    if not stripped:
        return []
    candidates: list[str] = []
    for match in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL):
        candidates.append(match.group(1))
    if not candidates and stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)

    calls: list[ToolCall] = []
    for blob in candidates:
        try:
            obj = json.loads(blob)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        name = obj.get("name") or obj.get("tool_name")
        args = obj.get("arguments")
        if isinstance(name, str) and name in allowed_names:
            calls.append(
                ToolCall(
                    call_id=f"call_{uuid.uuid4().hex[:8]}",
                    tool_name=name,
                    arguments=_parse_tool_arguments(args),
                )
            )
    return calls


class OpenAICompatToolClient(ToolCallingClient):
    """OpenAI-compatible /v1/chat/completions client (Ollama, BigModel, DeepSeek, OpenAI)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 120.0,
        disable_thinking: bool = False,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("AGENTRUN_LLM_BASE_URL") or "http://127.0.0.1:11434/v1"
        ).rstrip("/")
        self.model = model or os.environ.get("AGENTRUN_LLM_MODEL") or "qwen2.5:7b-instruct"
        self._api_key = api_key or os.environ.get("AGENTRUN_LLM_API_KEY") or "ollama"
        self.timeout_seconds = timeout_seconds
        self.disable_thinking = disable_thinking

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        validate_openai_tool_protocol(messages)

        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }
        if self.disable_thinking:
            payload["thinking"] = {"type": "disabled"}
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"

        with httpx.Client(timeout=self.timeout_seconds) as client:
            resp: httpx.Response | None = None
            last_exc: Exception | None = None
            for attempt in range(6):
                try:
                    resp = client.post(url, headers=headers, json=payload)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    if attempt < 5:
                        time.sleep(2.0 * (2**attempt))
                        continue
                    raise
                if resp.status_code == 400 and "thinking" in resp.text and "thinking" in payload:
                    payload.pop("thinking", None)
                    resp = client.post(url, headers=headers, json=payload)
                if resp.status_code == 400 and "tool_choice" in resp.text:
                    payload.pop("tool_choice", None)
                    resp = client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 5:
                    time.sleep(2.0 * (2**attempt))
                    continue
                break
            if resp is None:
                assert last_exc is not None
                raise last_exc
            resp.raise_for_status()
            body = resp.json()

        choice = body["choices"][0]
        msg = choice.get("message") or {}
        content = str(msg.get("content") or "")
        raw_rc = msg.get("reasoning_content")
        reasoning_content = str(raw_rc) if raw_rc is not None else None
        raw_tcs = msg.get("tool_calls") or []

        parsed_calls: list[ToolCall] = []
        for item in raw_tcs:
            fn = item.get("function") or {}
            cid = str(item.get("id") or f"call_{uuid.uuid4().hex[:8]}")
            tname = str(fn.get("name") or "")
            targs = _parse_tool_arguments(fn.get("arguments"))
            if tname:
                parsed_calls.append(ToolCall(call_id=cid, tool_name=tname, arguments=targs))

        if not parsed_calls and content:
            allowed = {str(t["function"]["name"]) for t in tools if "function" in t}
            parsed_calls = _extract_fallback_tool_call(content, allowed)

        usage = body.get("usage") or {}
        prompt_tok = int(usage.get("prompt_tokens") or 0)
        prompt_details = usage.get("prompt_tokens_details") or {}
        cached_tok = int(
            prompt_details.get("cached_tokens")
            or usage.get("prompt_cache_hit_tokens")
            or 0
        )
        comp_tok = int(usage.get("completion_tokens") or 0)
        total_tok = int(usage.get("total_tokens") or (prompt_tok + comp_tok))
        if total_tok == 0:
            # Conservative fallback estimate only when provider omits usage metadata
            approx = (len(json.dumps(messages, ensure_ascii=False)) + len(content)) // 4
            total_tok = max(1, approx)

        return LLMResponse(
            content=content,
            reasoning_content=reasoning_content,
            tool_calls=parsed_calls,
            prompt_tokens=prompt_tok,
            cached_tokens=cached_tok,
            completion_tokens=comp_tok,
            total_tokens=total_tok,
            model_name=str(body.get("model") or self.model),
            finish_reason=choice.get("finish_reason"),
        )


class ScriptedToolClient(ToolCallingClient):
    """Deterministic test client enforcing strict OpenAI HTTP 400 tool-call protocol rules."""

    def __init__(
        self,
        responses: list[LLMResponse],
        *,
        model_name: str = "scripted-react-v1",
    ) -> None:
        self._responses = list(responses)
        self.model_name = model_name
        self.seen_messages: list[list[dict[str, Any]]] = []
        self._cursor = 0

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        # Enforce exact OpenAI protocol contract so dangling tool calls fail with HTTP 400
        validate_openai_tool_protocol(messages)
        self.seen_messages.append([dict(m) for m in messages])
        if self._cursor >= len(self._responses):
            return LLMResponse(
                content="No more scripted turns.",
                tool_calls=[
                    ToolCall(
                        call_id=f"call_auto_finish_{self._cursor}",
                        tool_name="finish",
                        arguments={"summary": "Scripted turns exhausted."},
                    )
                ],
                total_tokens=20,
                model_name=self.model_name,
            )
        resp = self._responses[self._cursor]
        self._cursor += 1
        if not resp.model_name:
            return resp.model_copy(update={"model_name": self.model_name})
        return resp
