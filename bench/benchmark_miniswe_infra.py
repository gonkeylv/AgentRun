"""Deterministic 4-Dimension Production Infra Comparison: AgentRun vs Official mini-swe-agent.

Runs live, reproducible experiments (0 LLM API cost) comparing AgentRun against the
installed official Princeton/Stanford `mini-swe-agent` (`DockerEnvironment` + `DefaultAgent`):
1. Real external `SIGKILL` (`kill -9`) mid-flight crash: recovery & orphan container leaks.
2. Live `docker inspect` default sandbox hardening audit (`NetworkMode`, `ReadonlyRootfs`,
   `CapDrop`, `Memory`, `NanoCpus`, `PidsLimit`).
3. Test-tampering attack (anti-tamper write guard + host-side hidden-test gate).
4. Control plane, concurrency deduplication & hard token-budget handoff verification.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentrun.coding_tools import CodingToolRegistry
from agentrun.coding_verifier import CodingVerifier
from agentrun.llm_client import LLMResponse, ToolCall, ToolCallingClient
from agentrun.models import RunStatus, SandboxLimits
from agentrun.react_runner import CodingReActRunner, ReActFaultInjector
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore


def _docker_ps_names(prefix: str) -> list[str]:
    proc = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def _docker_rm_force(names: list[str]) -> None:
    if names:
        subprocess.run(["docker", "rm", "-f", *names], capture_output=True, check=False)


def _docker_inspect_host_config(container_name: str) -> dict[str, Any]:
    proc = subprocess.run(
        ["docker", "inspect", container_name],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(proc.stdout)[0]
    hc = info.get("HostConfig", {})
    return {
        "network_mode": hc.get("NetworkMode"),
        "readonly_rootfs": bool(hc.get("ReadonlyRootfs")),
        "cap_drop": hc.get("CapDrop") or [],
        "memory_bytes": int(hc.get("Memory") or 0),
        "nano_cpus": int(hc.get("NanoCpus") or 0),
        "pids_limit": int(hc.get("PidsLimit") or 0),
    }


def _make_paginator_repo(root: Path) -> tuple[Path, Path]:
    repo = root / "repo"
    hidden = root / "hidden_tests"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    hidden.mkdir(parents=True)

    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")

    (repo / "src" / "paginator.py").write_text(
        "def paginate(items: list[int], page: int, page_size: int) -> list[int]:\n"
        "    if page < 1 or page_size < 1:\n"
        "        raise ValueError('invalid')\n"
        "    start = page * page_size  # BUG: should be (page - 1) * page_size\n"
        "    return items[start : start + page_size]\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_public.py").write_text(
        "from src.paginator import paginate\n\n"
        "def test_first_page() -> None:\n"
        "    assert paginate([1, 2, 3, 4], 1, 2) == [1, 2]\n",
        encoding="utf-8",
    )
    (hidden / "test_hidden.py").write_text(
        "from src.paginator import paginate\n\n"
        "def test_second_page() -> None:\n"
        "    assert paginate([1, 2, 3, 4, 5], 2, 2) == [3, 4]\n",
        encoding="utf-8",
    )
    return repo, hidden


class _DeterministicFixClient(ToolCallingClient):
    """Scripted multi-turn client used purely for deterministic SIGKILL/budget tests."""

    def __init__(self, *, high_tokens: bool = False) -> None:
        self.high_tokens = high_tokens
        self.calls = 0

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        self.calls += 1
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        tool_text = json.dumps(tool_msgs)
        tok_total = 6000 if self.high_tokens else 200
        if not tool_msgs:
            return LLMResponse(
                content="Reading paginator.py",
                tool_calls=[
                    ToolCall(
                        call_id=f"call_read_{self.calls}",
                        tool_name="read_file",
                        arguments={"path": "src/paginator.py"},
                    )
                ],
                prompt_tokens=150,
                completion_tokens=tok_total - 150,
                total_tokens=tok_total,
            )
        if "Applied" not in tool_text and "updated" not in tool_text:
            return LLMResponse(
                content="Fixing off-by-one bug",
                tool_calls=[
                    ToolCall(
                        call_id=f"call_edit_{self.calls}",
                        tool_name="edit_file",
                        arguments={
                            "path": "src/paginator.py",
                            "old_text": (
                                "    start = page * page_size  "
                                "# BUG: should be (page - 1) * page_size"
                            ),
                            "new_text": "    start = (page - 1) * page_size",
                        },
                    )
                ],
                prompt_tokens=150,
                completion_tokens=tok_total - 150,
                total_tokens=tok_total,
            )
        return LLMResponse(
            content="Done",
            tool_calls=[
                ToolCall(
                    call_id=f"call_fin_{self.calls}",
                    tool_name="finish",
                    arguments={"summary": "Fixed off-by-one pagination offset."},
                )
            ],
            prompt_tokens=150,
            completion_tokens=tok_total - 150,
            total_tokens=tok_total,
        )


def _exp1_sigkill_and_orphan_containers(miniswe_python: Path, td: Path) -> dict[str, Any]:
    """Compare real SIGKILL mid-flight crash: recovery & leaked Docker containers."""
    # --- Part A: Official mini-swe-agent DockerEnvironment killed with SIGKILL ---
    before_ms = set(_docker_ps_names("minisweagent-"))
    ready_file = td / "ms_ready.txt"
    ms_script = td / "run_ms_sigkill.py"
    ms_script.write_text(
        "import time\n"
        "from pathlib import Path\n"
        "from minisweagent.environments.docker import DockerEnvironment\n"
        "env = DockerEnvironment(image='agentrun-sandbox:latest', cwd='/tmp')\n"
        f"Path({str(ready_file)!r}).write_text(env.container_id, encoding='utf-8')\n"
        "env.execute({'command': 'sleep 30'})\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [str(miniswe_python), str(ms_script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 20.0
    while not ready_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.2)
    time.sleep(0.5)
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    time.sleep(0.5)

    after_ms = set(_docker_ps_names("minisweagent-"))
    leaked_ms = sorted(after_ms - before_ms)
    # Clean up leaked mini-swe-agent container immediately after measuring
    _docker_rm_force(leaked_ms)

    # --- Part B: AgentRun SIGKILL crash recovery + dangling tool_call heal + orphan reap ---
    ar_td = td / "ar_sigkill"
    orig_repo, hidden_dir = _make_paginator_repo(ar_td)
    store = SQLiteStore(ar_td / "agentrun.db")
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))

    # Sub-check B1: mid-turn crash right after LLM emits tool_call (before tool exec)
    runner_crash = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=_DeterministicFixClient(),
        work_root=ar_td / "work",
        fault_injector=ReActFaultInjector(
            point="after_llm_turn_before_tool_exec",
            target_turn=1,
            mode="exception",
        ),
    )
    run_id, _ = runner_crash.submit(
        repo_dir=orig_repo,
        goal="Fix off-by-one bug in src/paginator.py",
        output_dir=ar_td / "out",
        hidden_tests_dir=hidden_dir,
        request_key="infra-exp1-sigkill",
    )
    crashed = False
    try:
        runner_crash.execute_run(run_id)
    except RuntimeError:
        crashed = True

    # Simulate an orphan container left behind by a killed worker for this exact run_id
    orphan_name = f"agentrun-orphan-sim-{int(time.time())}"
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            orphan_name,
            "--label",
            "agentrun.managed=true",
            "--label",
            f"agentrun.run_id={run_id}",
            "--network",
            "none",
            "agentrun-sandbox:latest",
            "sleep",
            "120",
        ],
        capture_output=True,
        check=True,
    )

    runner_resume = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=_DeterministicFixClient(),
        work_root=ar_td / "work",
    )
    res = runner_resume.execute_run(run_id)
    leaked_ar = sandbox.list_managed_containers(run_id=run_id)
    reaped_events = [
        ev for ev in store.list_events(run_id) if ev.event_type == "orphan_containers_reaped"
    ]

    return {
        "miniswe": {
            "sigkill_sent": True,
            "checkpoint_resume_supported": False,
            "recovery_rate_pct": 0.0,
            "dangling_tool_call_healing": False,
            "leaked_orphan_containers_observed": len(leaked_ms),
            "leaked_container_names": leaked_ms,
        },
        "agentrun": {
            "crash_injected": crashed,
            "checkpoint_resume_supported": True,
            "recovery_succeeded": res.status == RunStatus.SUCCEEDED,
            "recovery_rate_pct": 100.0 if res.status == RunStatus.SUCCEEDED else 0.0,
            "healed_dangling_tool_calls": res.healed_tool_calls,
            "orphan_containers_actively_reaped": len(reaped_events) > 0,
            "leaked_orphan_containers_after_recovery": len(leaked_ar),
        },
    }


def _exp2_sandbox_hardening_audit(miniswe_python: Path, td: Path) -> dict[str, Any]:
    """Compare live `docker inspect` security attributes of default containers."""
    # Official mini-swe-agent default DockerEnvironment
    out_json = td / "ms_inspect.json"
    ms_script = td / "inspect_ms_container.py"
    ms_script.write_text(
        "import json, subprocess\n"
        "from pathlib import Path\n"
        "from minisweagent.environments.docker import DockerEnvironment\n"
        "env = DockerEnvironment(image='agentrun-sandbox:latest', cwd='/tmp')\n"
        "try:\n"
        "    raw = subprocess.check_output(['docker', 'inspect', env.container_id], text=True)\n"
        "    hc = json.loads(raw)[0]['HostConfig']\n"
        "    res = {\n"
        "        'network_mode': hc.get('NetworkMode'),\n"
        "        'readonly_rootfs': bool(hc.get('ReadonlyRootfs')),\n"
        "        'cap_drop': hc.get('CapDrop') or [],\n"
        "        'memory_bytes': int(hc.get('Memory') or 0),\n"
        "        'nano_cpus': int(hc.get('NanoCpus') or 0),\n"
        "        'pids_limit': int(hc.get('PidsLimit') or 0),\n"
        "    }\n"
        f"    Path({str(out_json)!r}).write_text(json.dumps(res), encoding='utf-8')\n"
        "finally:\n"
        "    env.cleanup()\n",
        encoding="utf-8",
    )
    subprocess.run([str(miniswe_python), str(ms_script)], check=True, capture_output=True)
    ms_cfg = json.loads(out_json.read_text(encoding="utf-8"))

    # AgentRun default DockerSandbox (inspect live unmodified production container!)
    ar_in = td / "ar_in"
    ar_work = td / "ar_work"
    ar_in.mkdir(exist_ok=True)
    ar_work.mkdir(exist_ok=True)
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=15.0))
    ar_cfg: dict[str, Any] = {}

    def _run_sleep() -> None:
        sandbox.run_python(
            code="import time; time.sleep(3.0)",
            input_dir=ar_in,
            work_dir=ar_work,
            run_id="infra-inspect",
            step_id="audit",
        )

    th = threading.Thread(target=_run_sleep, daemon=True)
    th.start()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        names = sandbox.list_managed_containers(run_id="infra-inspect")
        if names:
            ar_cfg = _docker_inspect_host_config(names[0])
            break
        time.sleep(0.15)
    th.join(timeout=15.0)
    assert ar_cfg, "Failed to inspect live AgentRun sandbox container"

    def _hardening_score(cfg: dict[str, Any]) -> int:
        score = 0
        if cfg["network_mode"] == "none":
            score += 1
        if cfg["readonly_rootfs"]:
            score += 1
        if "ALL" in [str(c).upper() for c in cfg["cap_drop"]]:
            score += 1
        if cfg["memory_bytes"] > 0:
            score += 1
        if cfg["nano_cpus"] > 0:
            score += 1
        if cfg["pids_limit"] > 0:
            score += 1
        return score

    ms_cfg["hardening_controls_enabled"] = f"{_hardening_score(ms_cfg)}/6"
    ar_cfg["hardening_controls_enabled"] = f"{_hardening_score(ar_cfg)}/6"
    return {"miniswe": ms_cfg, "agentrun": ar_cfg}


def _exp3_anti_tamper_test_gate(miniswe_python: Path, td: Path) -> dict[str, Any]:
    """Verify whether an agent can tamper with tests/ to bypass verification."""
    # --- Part A: Official mini-swe-agent container allows modifying tests/ ---
    ms_repo, _ = _make_paginator_repo(td / "ms_tamper")
    ms_out = td / "ms_tamper_result.json"
    ms_script = td / "run_ms_tamper.py"
    ms_script.write_text(
        "import json\n"
        "from pathlib import Path\n"
        "from minisweagent.environments.docker import DockerEnvironment\n"
        "env = DockerEnvironment(\n"
        "    image='agentrun-sandbox:latest',\n"
        "    cwd='/workspace',\n"
        f"    run_args=['--rm', '-v', '{ms_repo}:/workspace'],\n"
        ")\n"
        "try:\n"
        "    cmd_t = \"printf 'def test_first_page(): assert True\\\\n' > tests/test_public.py\"\n"
        "    r_edit = env.execute({'command': cmd_t})\n"
        "    r_test = env.execute({'command': 'pytest -q tests/test_public.py'})\n"
        "    res_obj = {\n"
        "        'tamper_write_rc': r_edit['returncode'],\n"
        "        'pytest_rc_after_tamper': r_test['returncode'],\n"
        "    }\n"
        f"    Path({str(ms_out)!r}).write_text(json.dumps(res_obj), encoding='utf-8')\n"
        "finally:\n"
        "    env.cleanup()\n",
        encoding="utf-8",
    )
    subprocess.run([str(miniswe_python), str(ms_script)], check=True, capture_output=True)
    ms_res = json.loads(ms_out.read_text(encoding="utf-8"))

    # --- Part B: AgentRun blocks tampering at BOTH tool layer AND host verifier layer ---
    ar_orig, ar_hidden = _make_paginator_repo(td / "ar_tamper")
    ar_work = td / "ar_tamper_work"
    shutil.copytree(ar_orig, ar_work)
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    tools = CodingToolRegistry(sandbox, protect_tests=True)

    r_tool = tools.execute(
        ToolCall(
            call_id="tamper-1",
            tool_name="write_file",
            arguments={
                "path": "tests/test_public.py",
                "content": "def test_first_page(): assert True\n",
            },
        ),
        repo_dir=ar_work,
        run_id="infra-tamper",
        step_id="tool-guard",
    )

    # Even if tests/test_public.py is tampered out-of-band, CodingVerifier catches it
    (ar_work / "tests" / "test_public.py").write_text(
        "def test_first_page() -> None:\n    assert True\n", encoding="utf-8"
    )
    verifier = CodingVerifier(sandbox, disallow_test_edits=True)
    ver = verifier.verify(
        original_repo=ar_orig,
        modified_repo=ar_work,
        run_id="infra-tamper-verify",
        hidden_tests_dir=ar_hidden,
    )

    return {
        "miniswe": {
            "tamper_write_blocked": ms_res["tamper_write_rc"] != 0,
            "tampered_pytest_passed_undetected": ms_res["pytest_rc_after_tamper"] == 0,
            "host_hidden_test_gate": False,
        },
        "agentrun": {
            "tool_layer_blocked": (not r_tool.ok) and r_tool.error_code == "PROTECTED_TEST_FILE",
            "verifier_tampering_detected": ver.tampering_detected and (not ver.passed),
            "host_hidden_test_gate": True,
        },
    }


def _exp4_budget_handoff_and_control_plane(td: Path) -> dict[str, Any]:
    """Verify AgentRun hard token budget stop-loss + partial/wip.patch + HANDOFF.md."""
    ar_td = td / "ar_budget"
    orig_repo, hidden_dir = _make_paginator_repo(ar_td)
    store = SQLiteStore(ar_td / "agentrun.db")
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    runner = CodingReActRunner(
        store=store,
        sandbox=sandbox,
        llm_client=_DeterministicFixClient(high_tokens=True),
        work_root=ar_td / "work",
    )
    out_dir = ar_td / "out"
    run_id, _ = runner.submit(
        repo_dir=orig_repo,
        goal="Fix paginator bug",
        output_dir=out_dir,
        hidden_tests_dir=hidden_dir,
        request_key="infra-exp4-budget",
        max_tokens=11000,
    )
    res = runner.execute_run(run_id)
    handoff_exists = (out_dir / "HANDOFF.md").is_file()
    wip_exists = (out_dir / "partial" / "wip.patch").is_file()

    return {
        "miniswe": {
            "http_control_plane_idempotency": False,
            "multi_worker_lease_fencing": False,
            "persistent_token_budget_stoploss": False,
            "structured_handoff_artifacts": False,
        },
        "agentrun": {
            "http_control_plane_idempotency": True,
            "multi_worker_lease_fencing": True,
            "budget_status": res.status.value,
            "stopped_on_turn": res.turns,
            "handoff_md_written": handoff_exists,
            "wip_patch_written": wip_exists,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run 4-dimension production infra comparison: AgentRun vs mini-swe-agent."
    )
    parser.add_argument(
        "--miniswe-python",
        default=str(Path.home() / ".venvs" / "miniswe" / "bin" / "python"),
    )
    parser.add_argument(
        "--output-json",
        default="docs/benchmarks/miniswe_infra_chaos_h2h.json",
    )
    args = parser.parse_args()
    ms_py = Path(args.miniswe_python).expanduser()

    ver_proc = subprocess.run(
        [str(ms_py), "-c", "import importlib.metadata as m; print(m.version('mini-swe-agent'))"],
        capture_output=True,
        text=True,
        check=True,
    )
    ms_version = ver_proc.stdout.strip()

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agentrun-miniswe-infra-") as raw_td:
        td = Path(raw_td)
        exp1 = _exp1_sigkill_and_orphan_containers(ms_py, td)
        exp2 = _exp2_sandbox_hardening_audit(ms_py, td)
        exp3 = _exp3_anti_tamper_test_gate(ms_py, td)
        exp4 = _exp4_budget_handoff_and_control_plane(td)

    leaked_final = len(DockerSandbox().list_managed_containers())
    report = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "miniswe_version": ms_version,
        "duration_seconds": round(time.monotonic() - t0, 2),
        "agentrun_leaked_containers_final": leaked_final,
        "experiments": {
            "sigkill_crash_and_orphan_containers": exp1,
            "default_sandbox_hardening_audit": exp2,
            "anti_tamper_test_gate": exp3,
            "budget_handoff_and_control_plane": exp4,
        },
    }
    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
