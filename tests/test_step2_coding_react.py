"""Step 2 tests: multi-turn ReAct self-repair, compaction, mid-loop crash healing, token budgets."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentrun.llm_client import (
    HTTP400ProtocolError,
    LLMResponse,
    ScriptedToolClient,
    validate_openai_tool_protocol,
)
from agentrun.models import RunStatus, SandboxLimits, ToolCall
from agentrun.react_runner import (
    CodingReActRunner,
    ReActFaultInjector,
    ReActInjectedCrashError,
)
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore


def _make_buggy_repo(base: Path) -> tuple[Path, Path]:
    repo = base / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "paginator.py").write_text(
        '"""Paginator module."""\n\n'
        "def paginate(items: list[int], page: int, page_size: int) -> list[int]:\n"
        "    if page < 1 or page_size < 1:\n"
        '        raise ValueError("page and page_size must be >= 1")\n'
        "    start = page * page_size\n"
        "    return items[start : start + page_size]\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_public.py").write_text(
        "from paginator import paginate\n\n"
        "def test_first_page() -> None:\n"
        "    assert paginate([1, 2, 3, 4, 5], page=1, page_size=2) == [1, 2]\n",
        encoding="utf-8",
    )
    hidden = base / "hidden_tests"
    hidden.mkdir(parents=True)
    (hidden / "test_hidden.py").write_text(
        "import pytest\n"
        "from paginator import paginate\n\n"
        "def test_hidden_pages() -> None:\n"
        "    assert paginate([10, 20, 30, 40, 50], page=2, page_size=2) == [30, 40]\n"
        "    assert paginate([10, 20, 30, 40, 50], page=3, page_size=2) == [50]\n"
        "    assert paginate([10, 20], page=5, page_size=2) == []\n\n"
        "def test_hidden_invalid() -> None:\n"
        "    with pytest.raises(ValueError):\n"
        "        paginate([1, 2], page=0, page_size=2)\n",
        encoding="utf-8",
    )
    return repo, hidden


def test_openai_protocol_validator_catches_dangling_tool_call() -> None:
    bad_messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "fix bug"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
    ]
    with pytest.raises(HTTP400ProtocolError):
        validate_openai_tool_protocol(bad_messages)


def test_react_multiturn_self_repair_after_hidden_test_rejection(tmp_path: Path) -> None:
    repo, hidden = _make_buggy_repo(tmp_path)
    data_dir = tmp_path / "react_data"
    out_dir = tmp_path / "react_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))

    # Turn 1: read_file; Turn 2: hardcoded cheat; Turn 3: finish (rejected by hidden tests!);
    # Turn 4: real general fix; Turn 5: run_pytest; Turn 6: finish (passes public + hidden!)
    client = ScriptedToolClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c1",
                        tool_name="read_file",
                        arguments={"path": "src/paginator.py", "start_line": 1, "end_line": 20},
                    )
                ],
                total_tokens=150,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c2",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": (
                                "    start = page * page_size\n"
                                "    return items[start : start + page_size]"
                            ),
                            "new_text": "    return [1, 2]",
                        },
                    )
                ],
                total_tokens=180,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c3",
                        tool_name="finish",
                        arguments={"summary": "Premature hardcoded fix."},
                    )
                ],
                total_tokens=120,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c4",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": "    return [1, 2]",
                            "new_text": (
                                "    start = (page - 1) * page_size\n"
                                "    return items[start : start + page_size]"
                            ),
                        },
                    )
                ],
                total_tokens=210,
            ),
            LLMResponse(
                tool_calls=[ToolCall(call_id="c5", tool_name="run_pytest", arguments={})],
                total_tokens=140,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c6",
                        tool_name="finish",
                        arguments={"summary": "Fixed off-by-one pagination start index."},
                    )
                ],
                total_tokens=110,
            ),
        ]
    )

    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=client,
        work_root=data_dir / "workspaces",
        max_turns=10,
    )
    run_id, created = runner.submit(
        repo_dir=repo,
        goal="Fix pagination off-by-one bug in src/paginator.py",
        output_dir=out_dir,
        hidden_tests_dir=hidden,
        request_key="react-self-repair-1",
    )
    assert created is True

    res = runner.execute_run(run_id)
    assert res.status == RunStatus.SUCCEEDED, res.error
    assert res.turns == 6
    assert res.total_tokens == 910
    assert res.verification is not None and res.verification.passed is True
    assert res.verification.hidden_tests_passed is True
    assert (out_dir / "solution.patch").is_file()
    patch_text = (out_dir / "solution.patch").read_text(encoding="utf-8")
    assert "start = (page - 1) * page_size" in patch_text
    assert sandbox.list_managed_containers(run_id=run_id) == []


def test_react_context_compaction_preserves_prefix_and_valid_protocol(tmp_path: Path) -> None:
    repo, hidden = _make_buggy_repo(tmp_path)
    # Add a long file so repeated read_file calls trigger token-threshold compaction
    (repo / "src" / "notes.txt").write_text("verbose context line\n" * 120, encoding="utf-8")

    data_dir = tmp_path / "compact_data"
    out_dir = tmp_path / "compact_out"
    store = SQLiteStore(data_dir / "agentrun.db")
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))

    client = ScriptedToolClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="cm1",
                        tool_name="read_file",
                        arguments={"path": "src/notes.txt", "start_line": 1, "end_line": 80},
                    )
                ],
                total_tokens=120,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="cm2",
                        tool_name="read_file",
                        arguments={"path": "src/paginator.py", "start_line": 1, "end_line": 20},
                    )
                ],
                total_tokens=120,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="cm3",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": "    start = page * page_size",
                            "new_text": "    start = (page - 1) * page_size",
                        },
                    )
                ],
                total_tokens=120,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(call_id="cm4", tool_name="finish", arguments={"summary": "Done"})
                ],
                total_tokens=100,
            ),
        ]
    )

    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=client,
        work_root=data_dir / "workspaces",
        compact_threshold_tokens=300,
        keep_recent_messages=2,
    )
    run_id, _ = runner.submit(
        repo_dir=repo,
        goal="Fix paginator bug with context compaction active",
        output_dir=out_dir,
        hidden_tests_dir=hidden,
        request_key="react-compact-1",
    )
    res = runner.execute_run(run_id)
    assert res.status == RunStatus.SUCCEEDED, res.error
    assert res.compaction_count >= 1
    assert res.tokens_saved_by_compaction > 0

    # Verify prompt cache prefix (messages[0] and messages[1]) stayed immutable across all turns
    first_prefix = client.seen_messages[0][:2]
    for turn_msgs in client.seen_messages[1:]:
        assert turn_msgs[:2] == first_prefix
    assert any(
        "[Context Compaction Summary" in str(m.get("content", ""))
        for m in client.seen_messages[-1]
    )


def test_react_real_subprocess_crash_heals_dangling_call_without_http400(tmp_path: Path) -> None:
    repo, hidden = _make_buggy_repo(tmp_path)
    data_dir = tmp_path / "crash_data"
    out_dir = tmp_path / "crash_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    runner_init = CodingReActRunner(
        store=store,
        sandbox=DockerSandbox(),
        llm_client=ScriptedToolClient([]),
        work_root=data_dir / "workspaces",
    )
    run_id, _ = runner_init.submit(
        repo_dir=repo,
        goal="Fix paginator bug across an abrupt mid-ReAct crash",
        output_dir=out_dir,
        hidden_tests_dir=hidden,
        request_key="react-crash-heal-1",
    )

    # Subprocess 1 executes turn 1 (read_file), emits turn 2 (edit_file), then os._exit(137)
    # BEFORE turn 2's tool_result is recorded!
    helper = tmp_path / "crash_worker.py"
    helper.write_text(
        "from pathlib import Path\n"
        "from agentrun.llm_client import LLMResponse, ScriptedToolClient\n"
        "from agentrun.models import ToolCall\n"
        "from agentrun.react_runner import CodingReActRunner, ReActFaultInjector\n"
        "from agentrun.sandbox import DockerSandbox\n"
        "from agentrun.storage import SQLiteStore\n\n"
        f"data_dir = Path({str(data_dir)!r})\n"
        "store = SQLiteStore(data_dir / 'agentrun.db')\n"
        "client = ScriptedToolClient([\n"
        "    LLMResponse(tool_calls=[ToolCall(call_id='t1', tool_name='read_file', "
        "arguments={'path': 'src/paginator.py'})], total_tokens=100),\n"
        "    LLMResponse(tool_calls=[ToolCall(call_id='t2_crashed', tool_name='edit_file', "
        "arguments={'path': 'src/paginator.py', 'old_text': 'start = page * page_size', "
        "'new_text': 'start = (page - 1) * page_size'})], total_tokens=110),\n"
        "])\n"
        "runner = CodingReActRunner(\n"
        "    store=store, sandbox=DockerSandbox(), llm_client=client,\n"
        "    work_root=data_dir / 'workspaces',\n"
        "    fault_injector=ReActFaultInjector(point='after_llm_turn_before_tool_exec', "
        "target_turn=2, mode='exit'),\n"
        ")\n"
        f"runner.execute_run({run_id!r})\n",
        encoding="utf-8",
    )
    crashed = subprocess.run(
        [sys.executable, str(helper)], capture_output=True, text=True, timeout=60, check=False
    )
    assert crashed.returncode == 137

    # Process 2 resumes: self-heals dangling 't2_crashed' -> ScriptedToolClient enforces HTTP 400!
    resume_client = ScriptedToolClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="t3_retry",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": "    start = page * page_size",
                            "new_text": "    start = (page - 1) * page_size",
                        },
                    )
                ],
                total_tokens=130,
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="t4_finish",
                        tool_name="finish",
                        arguments={"summary": "Recovered and fixed."},
                    )
                ],
                total_tokens=90,
            ),
        ]
    )
    runner_resume = CodingReActRunner(
        store=store,
        sandbox=DockerSandbox(),
        llm_client=resume_client,
        work_root=data_dir / "workspaces",
    )
    res = runner_resume.execute_run(run_id)
    assert res.status == RunStatus.SUCCEEDED, res.error
    assert res.healed_tool_calls == 1
    assert res.total_tokens == 430  # 100 + 110 (before crash) + 130 + 90 (after recovery)
    assert (out_dir / "solution.patch").is_file()

    # Confirm the resumed LLM actually received the healed INTERRUPTED_TOOL_CALL message
    first_resumed_msgs = resume_client.seen_messages[0]
    healed_msgs = [
        m for m in first_resumed_msgs
        if m.get("role") == "tool" and m.get("tool_call_id") == "t2_crashed"
    ]
    assert len(healed_msgs) == 1
    assert "INTERRUPTED_TOOL_CALL" in healed_msgs[0]["content"]
    assert DockerSandbox().list_managed_containers(run_id=run_id) == []


def test_react_token_budget_persists_across_crash_and_emits_wip_patch(tmp_path: Path) -> None:
    repo, hidden = _make_buggy_repo(tmp_path)
    data_dir = tmp_path / "tok_data"
    out_dir = tmp_path / "tok_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    # Turn 1 edits the file (220 tokens), then crashes before turn 2
    client1 = ScriptedToolClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="b1",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": "    start = page * page_size",
                            "new_text": "    start = (page - 1) * page_size",
                        },
                    )
                ],
                total_tokens=220,
            )
        ]
    )
    runner1 = CodingReActRunner(
        store=store,
        sandbox=DockerSandbox(),
        llm_client=client1,
        work_root=data_dir / "workspaces",
        fault_injector=ReActFaultInjector(
            point="after_tool_exec_before_next_turn", target_turn=1, mode="raise"
        ),
    )
    run_id, _ = runner1.submit(
        repo_dir=repo,
        goal="Test continuous token budget across restart",
        output_dir=out_dir,
        hidden_tests_dir=hidden,
        request_key="react-tok-budget-1",
        max_calls=10,
        max_tokens=500,
    )
    with pytest.raises(ReActInjectedCrashError):
        runner1.execute_run(run_id)
    assert store.get_budget(run_id).used_tokens == 220  # type: ignore[union-attr]

    # Resumed worker continues from 220 tokens -> 440 -> 660 (> 500) -> BUDGET_EXCEEDED!
    client2 = ScriptedToolClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="b2",
                        tool_name="read_file",
                        arguments={"path": "src/paginator.py"},
                    )
                ],
                total_tokens=220,
            ),
            LLMResponse(
                tool_calls=[ToolCall(call_id="b3", tool_name="run_pytest", arguments={})],
                total_tokens=220,
            ),
        ]
    )
    runner2 = CodingReActRunner(
        store=store,
        sandbox=DockerSandbox(),
        llm_client=client2,
        work_root=data_dir / "workspaces",
    )
    res = runner2.execute_run(run_id)
    assert res.status == RunStatus.BUDGET_EXCEEDED
    assert "MAX_TOKENS_EXCEEDED" in (res.error or "")
    assert res.total_tokens == 660
    assert (out_dir / "partial" / "wip.patch").is_file()
    assert (out_dir / "HANDOFF.md").is_file()
    assert not (out_dir / "solution.patch").exists()
    handoff = (out_dir / "HANDOFF.md").read_text(encoding="utf-8")
    assert "MAX_TOKENS_EXCEEDED" in handoff
    assert "src/paginator.py" in handoff

    # Confirm serialized verification JSON is absent when stopped for budget
    assert not (out_dir / "verification.json").exists()
    assert json.loads(json.dumps({"ok": True}))["ok"] is True


def test_react_end_of_budget_auto_verifies_valid_patch_and_tracks_cache(tmp_path: Path) -> None:
    repo, hidden = _make_buggy_repo(tmp_path)
    data_dir = tmp_path / "eob_data"
    out_dir = tmp_path / "eob_out"
    store = SQLiteStore(data_dir / "agentrun.db")

    # Model fixes the bug on turn 1 but reaches max_turns=1 without calling `finish`
    client = ScriptedToolClient(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        call_id="eob1",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": "    start = page * page_size",
                            "new_text": "    start = (page - 1) * page_size",
                        },
                    )
                ],
                prompt_tokens=1000,
                cached_tokens=850,
                total_tokens=1100,
            )
        ]
    )
    runner = CodingReActRunner(
        store=store,
        sandbox=DockerSandbox(),
        llm_client=client,
        work_root=data_dir / "workspaces",
        max_turns=1,
    )
    run_id, _ = runner.submit(
        repo_dir=repo,
        goal="Fix paginator without explicit finish call",
        output_dir=out_dir,
        hidden_tests_dir=hidden,
        request_key="eob-auto-verify-1",
    )
    res = runner.execute_run(run_id)
    assert res.status == RunStatus.SUCCEEDED, res.error
    assert res.prompt_tokens == 1000
    assert res.cached_tokens == 850
    assert (out_dir / "solution.patch").is_file()
    assert DockerSandbox().list_managed_containers(run_id=run_id) == []

