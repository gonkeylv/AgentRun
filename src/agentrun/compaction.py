"""Prompt-cache-friendly Context Compaction for long multi-turn ReAct sessions."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from agentrun.llm_client import validate_openai_tool_protocol


class CompactionStats(BaseModel):
    """Measured token savings from one context compaction pass."""

    compacted: bool
    tokens_before: int
    tokens_after: int
    tokens_saved: int
    messages_folded: int


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Fast deterministic token estimator (~3.5 UTF-8 bytes per token + role framing)."""
    total = 0
    for msg in messages:
        serialized = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        total += max(4, int(len(serialized.encode("utf-8")) / 3.5) + 4)
    return total


def _find_safe_tail_start(messages: list[dict[str, Any]], desired_start: int) -> int:
    """Adjust tail cut index so we never split an assistant(tool_calls) from its tool results."""
    idx = max(2, min(desired_start, len(messages)))
    # Move backward while landing on a role='tool' message so its parent assistant stays included
    while idx > 2 and idx < len(messages) and messages[idx].get("role") == "tool":
        idx -= 1
    return idx


def _summarize_folded_turns(folded: list[dict[str, Any]]) -> str:
    """Deterministically distill older tool turns into compact structured working memory."""
    inspected_files: list[str] = []
    edited_files: list[str] = []
    test_outcomes: list[str] = []
    healed_calls: list[str] = []
    other_notes: list[str] = []

    call_lookup: dict[str, tuple[str, dict[str, Any]]] = {}
    for msg in folded:
        role = msg.get("role")
        if role == "assistant":
            for tc in msg.get("tool_calls") or []:
                tcid = str(tc.get("id") or "")
                fn = tc.get("function") or {}
                tname = str(fn.get("name") or "")
                try:
                    targs = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    targs = {}
                call_lookup[tcid] = (tname, targs if isinstance(targs, dict) else {})
                if tname == "read_file" and targs.get("path"):
                    p = str(targs["path"])
                    if p not in inspected_files:
                        inspected_files.append(p)
                elif tname in ("edit_file", "write_file") and targs.get("path"):
                    p = str(targs["path"])
                    if p not in edited_files:
                        edited_files.append(p)
        elif role == "tool":
            tcid = str(msg.get("tool_call_id") or "")
            tname, _ = call_lookup.get(tcid, (str(msg.get("name") or "tool"), {}))
            content = str(msg.get("content") or "")
            first_line = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
            if "INTERRUPTED_TOOL_CALL" in content:
                healed_calls.append(f"{tcid} ({tname})")
            elif tname == "run_pytest":
                test_outcomes.append(first_line[:160] or "(pytest output omitted)")
            elif tname in ("edit_file", "write_file"):
                other_notes.append(f"{tname}: {first_line[:140]}")

    lines = [
        "[Context Compaction Summary — earlier turns folded to preserve token budget]",
        f"- Folded messages: {len(folded)}",
        f"- Files read: {', '.join(inspected_files) if inspected_files else 'none'}",
        f"- Files modified: {', '.join(edited_files) if edited_files else 'none'}",
    ]
    if test_outcomes:
        lines.append("- Earlier pytest runs:")
        for item in test_outcomes[-4:]:
            lines.append(f"  - {item}")
    if healed_calls:
        lines.append(f"- Recovered interrupted calls: {', '.join(healed_calls)}")
    if other_notes:
        lines.append("- Key edit results:")
        for note in other_notes[-4:]:
            lines.append(f"  - {note}")
    return "\n".join(lines)


def compact_messages(
    messages: list[dict[str, Any]],
    *,
    max_context_tokens: int,
    keep_recent_messages: int = 4,
) -> tuple[list[dict[str, Any]], CompactionStats]:
    """Compact middle conversation turns while preserving immutable prefix and valid tool pairing.

    Prefix invariant: messages[0] (system) and messages[1] (initial user goal) are never mutated,
    keeping the prompt cache prefix intact.
    """
    tokens_before = estimate_messages_tokens(messages)
    if tokens_before <= max_context_tokens or len(messages) <= keep_recent_messages + 2:
        return messages, CompactionStats(
            compacted=False,
            tokens_before=tokens_before,
            tokens_after=tokens_before,
            tokens_saved=0,
            messages_folded=0,
        )

    desired_tail_start = len(messages) - keep_recent_messages
    tail_start = _find_safe_tail_start(messages, desired_tail_start)
    folded = messages[2:tail_start]
    if len(folded) < 2:
        return messages, CompactionStats(
            compacted=False,
            tokens_before=tokens_before,
            tokens_after=tokens_before,
            tokens_saved=0,
            messages_folded=0,
        )

    summary_msg = {
        "role": "user",
        "content": _summarize_folded_turns(folded),
    }
    compacted = [*messages[:2], summary_msg, *messages[tail_start:]]
    validate_openai_tool_protocol(compacted)
    tokens_after = estimate_messages_tokens(compacted)
    return compacted, CompactionStats(
        compacted=True,
        tokens_before=tokens_before,
        tokens_after=tokens_after,
        tokens_saved=max(0, tokens_before - tokens_after),
        messages_folded=len(folded),
    )
