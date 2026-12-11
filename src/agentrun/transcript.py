"""Append-only execution transcript with dangling tool-call self-healing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from agentrun.models import ToolCall, ToolResult


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class TranscriptEntry(BaseModel):
    """Single immutable record in the append-only transcript."""

    seq: int
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_call: ToolCall | None = None
    tool_result: ToolResult | None = None
    timestamp_utc: str


class Transcript:
    """Append-only conversation and tool-execution transcript.

    Preserves prefix immutability (friendly to prompt caching) and provides
    crash-recovery self-healing for dangling tool_call entries that have no
    matching tool_result yet.
    """

    def __init__(self, entries: list[TranscriptEntry] | None = None) -> None:
        self._entries: list[TranscriptEntry] = list(entries) if entries else []

    @property
    def entries(self) -> tuple[TranscriptEntry, ...]:
        return tuple(self._entries)

    def _next_seq(self) -> int:
        return len(self._entries) + 1

    def append_message(
        self,
        role: Literal["system", "user", "assistant"],
        content: str,
    ) -> TranscriptEntry:
        entry = TranscriptEntry(
            seq=self._next_seq(),
            role=role,
            content=content,
            timestamp_utc=_utc_now_iso(),
        )
        self._entries.append(entry)
        return entry

    def append_tool_call(self, tool_call: ToolCall, content: str = "") -> TranscriptEntry:
        entry = TranscriptEntry(
            seq=self._next_seq(),
            role="assistant",
            content=content,
            tool_call=tool_call,
            timestamp_utc=_utc_now_iso(),
        )
        self._entries.append(entry)
        return entry

    def append_tool_result(self, tool_result: ToolResult) -> TranscriptEntry:
        entry = TranscriptEntry(
            seq=self._next_seq(),
            role="tool",
            content=tool_result.output if tool_result.ok else (tool_result.error_message or ""),
            tool_result=tool_result,
            timestamp_utc=_utc_now_iso(),
        )
        self._entries.append(entry)
        return entry

    def find_dangling_tool_calls(self) -> list[ToolCall]:
        """Return tool calls that do not yet have a corresponding tool_result."""
        resolved_ids = {
            e.tool_result.call_id for e in self._entries if e.tool_result is not None
        }
        return [
            e.tool_call
            for e in self._entries
            if e.tool_call is not None and e.tool_call.call_id not in resolved_ids
        ]

    def heal_dangling_tool_calls(
        self,
        reason: str = "Worker crashed before recording tool_result; healed on recovery.",
    ) -> list[ToolResult]:
        """Synthesize structured error tool_results for any dangling tool calls."""
        healed: list[ToolResult] = []
        for call in self.find_dangling_tool_calls():
            synthetic = ToolResult(
                call_id=call.call_id,
                tool_name=call.tool_name,
                ok=False,
                exit_code=None,
                output="",
                error_code="INTERRUPTED_TOOL_CALL",
                error_message=reason,
            )
            self.append_tool_result(synthetic)
            healed.append(synthetic)
        return healed

    def to_jsonl(self) -> str:
        if not self._entries:
            return ""
        return "\n".join(e.model_dump_json() for e in self._entries) + "\n"

    @classmethod
    def from_jsonl(cls, data: str) -> Transcript:
        entries = [
            TranscriptEntry.model_validate_json(line)
            for line in data.splitlines()
            if line.strip()
        ]
        return cls(entries=entries)
