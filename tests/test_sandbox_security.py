"""Docker sandbox security boundary and resource isolation tests."""

from __future__ import annotations

from pathlib import Path

from agentrun.models import SandboxLimits, ToolCall
from agentrun.sandbox import DockerSandbox
from agentrun.tools import ToolRegistry


def _sandbox_with_limits(**overrides: object) -> DockerSandbox:
    limits = SandboxLimits(**overrides)  # type: ignore[arg-type]
    return DockerSandbox(default_limits=limits)


def test_sandbox_readonly_input_and_rootfs_blocked(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    work_dir = tmp_path / "work"
    in_dir.mkdir()
    work_dir.mkdir()
    input_file = in_dir / "data.csv"
    input_file.write_text("a,b\n1,2\n", encoding="utf-8")

    sandbox = _sandbox_with_limits(timeout_seconds=15.0)
    registry = ToolRegistry(sandbox)

    # Attempt to overwrite read-only input mount
    res_in = registry.execute(
        ToolCall(
            call_id="sec-ro-in",
            tool_name="run_python",
            arguments={"code": "open('/workspace/input/data.csv', 'w').write('hacked')"},
        ),
        input_dir=in_dir,
        work_dir=work_dir,
        run_id="sec-ro",
        step_id="write-input",
    )
    assert res_in.ok is False
    assert res_in.error_code == "SANDBOX_NONZERO_EXIT"
    assert input_file.read_text(encoding="utf-8") == "a,b\n1,2\n"

    # Attempt to write outside /workspace/work on read-only rootfs
    res_root = registry.execute(
        ToolCall(
            call_id="sec-ro-root",
            tool_name="run_python",
            arguments={"code": "open('/root_escape.txt', 'w').write('nope')"},
        ),
        input_dir=in_dir,
        work_dir=work_dir,
        run_id="sec-ro",
        step_id="write-root",
    )
    assert res_root.ok is False
    assert res_root.error_code == "SANDBOX_NONZERO_EXIT"
    assert sandbox.list_managed_containers(run_id="sec-ro") == []


def test_sandbox_network_disabled(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    work_dir = tmp_path / "work"
    in_dir.mkdir()
    work_dir.mkdir()

    sandbox = _sandbox_with_limits(timeout_seconds=15.0, network="none")
    registry = ToolRegistry(sandbox)

    res = registry.execute(
        ToolCall(
            call_id="sec-net",
            tool_name="run_python",
            arguments={
                "code": (
                    "import socket; "
                    "s = socket.create_connection(('1.1.1.1', 80), timeout=2); "
                    "print('CONNECTED')"
                )
            },
        ),
        input_dir=in_dir,
        work_dir=work_dir,
        run_id="sec-net",
        step_id="net-probe",
    )
    assert res.ok is False
    assert res.error_code == "SANDBOX_NONZERO_EXIT"
    assert "CONNECTED" not in res.output
    assert sandbox.list_managed_containers(run_id="sec-net") == []


def test_sandbox_timeout_kills_and_cleans_container(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    work_dir = tmp_path / "work"
    in_dir.mkdir()
    work_dir.mkdir()

    sandbox = _sandbox_with_limits(timeout_seconds=2.0)
    registry = ToolRegistry(sandbox)

    res = registry.execute(
        ToolCall(
            call_id="sec-timeout",
            tool_name="run_python",
            arguments={"code": "import time; time.sleep(30)"},
        ),
        input_dir=in_dir,
        work_dir=work_dir,
        run_id="sec-timeout",
        step_id="sleep",
    )
    assert res.ok is False
    assert res.error_code == "SANDBOX_TIMEOUT"
    assert sandbox.list_managed_containers(run_id="sec-timeout") == []


def test_sandbox_memory_limit_oom_kills_and_cleans_container(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    work_dir = tmp_path / "work"
    in_dir.mkdir()
    work_dir.mkdir()

    sandbox = _sandbox_with_limits(memory="64m", timeout_seconds=15.0)
    registry = ToolRegistry(sandbox)

    res = registry.execute(
        ToolCall(
            call_id="sec-oom",
            tool_name="run_python",
            arguments={"code": "buf = bytearray(160 * 1024 * 1024); print(len(buf))"},
        ),
        input_dir=in_dir,
        work_dir=work_dir,
        run_id="sec-oom",
        step_id="alloc",
    )
    assert res.ok is False
    assert res.error_code == "SANDBOX_OOM"
    assert sandbox.list_managed_containers(run_id="sec-oom") == []


def test_sandbox_pids_limit_blocks_fork_storm(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    work_dir = tmp_path / "work"
    in_dir.mkdir()
    work_dir.mkdir()

    sandbox = _sandbox_with_limits(pids_limit=24, timeout_seconds=15.0)
    registry = ToolRegistry(sandbox)

    res = registry.execute(
        ToolCall(
            call_id="sec-pids",
            tool_name="run_python",
            arguments={
                "code": (
                    "import threading, time; "
                    "ts = [threading.Thread(target=time.sleep, args=(5,)) for _ in range(64)]; "
                    "[t.start() for t in ts]"
                )
            },
        ),
        input_dir=in_dir,
        work_dir=work_dir,
        run_id="sec-pids",
        step_id="thread-storm",
    )
    assert res.ok is False
    assert res.error_code == "SANDBOX_NONZERO_EXIT"
    assert sandbox.list_managed_containers(run_id="sec-pids") == []

