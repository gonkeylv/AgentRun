"""Step 3 tests: 30-task coding benchmark integrity and CodeAtlas read-only tool gateway."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from agentrun.codeatlas_tool import CodeAtlasGatewayTool
from agentrun.llm_client import LLMResponse, ScriptedToolClient
from agentrun.models import RunStatus, ToolCall
from agentrun.react_runner import CodingReActRunner
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "bench"))
from coding_tasks import TASKS  # noqa: E402


def test_all_30_benchmark_tasks_unique_and_fail_before_fix(tmp_path: Path) -> None:
    assert len(TASKS) == 30
    ids = [t.task_id for t in TASKS]
    assert len(set(ids)) == 30
    domains = {t.domain for t in TASKS}
    assert len(domains) == 6

    # Verify every single task repo fails its own public test suite before any fix
    for task in TASKS:
        repo_dir, hidden_dir = task.materialize(tmp_path)
        assert (repo_dir / "tests" / "test_public.py").is_file()
        assert (hidden_dir / "test_hidden.py").is_file()
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-o", "cache_dir=/tmp/.pytest_bench_check"],
            cwd=str(repo_dir),
            env={"PYTHONPATH": f"{repo_dir}:{repo_dir / 'src'}"},
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode != 0, (
            f"Task {task.task_id} unexpectedly passed BEFORE fixing!\n{proc.stdout}"
        )


def test_codeatlas_readonly_gateway_inside_coding_react_loop(tmp_path: Path) -> None:
    # Spin up a tiny local HTTP stub mimicking CodeAtlas POST /search
    received_queries: list[str] = []

    class _StubCodeAtlas(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/search":
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received_queries.append(str(body.get("query", "")))
            reply = json.dumps(
                {
                    "results": [
                        {
                            "path": "src/paginator.py",
                            "start_line": 4,
                            "end_line": 9,
                            "symbol": "paginate_meta",
                            "score": 0.94,
                            "snippet": "start = page * page_size  # off-by-one bug",
                        }
                    ]
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _StubCodeAtlas)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        task = next(t for t in TASKS if t.task_id == "t16_paginator")
        repo_dir, hidden_dir = task.materialize(tmp_path)
        data_dir = tmp_path / "ca_data"
        out_dir = tmp_path / "ca_out"
        store = SQLiteStore(data_dir / "agentrun.db")

        gateway = CodeAtlasGatewayTool(base_url=f"http://127.0.0.1:{port}")
        client = ScriptedToolClient(
            responses=[
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="ca_1",
                            tool_name="codeatlas_search",
                            arguments={"query": "where is pagination start offset computed"},
                        )
                    ],
                    total_tokens=110,
                ),
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="ca_2",
                            tool_name="edit_file",
                            arguments={
                                "path": "src/paginator.py",
                                "old_text": (
                                    "    start = page * page_size\n"
                                    "    total_pages = len(items) // page_size"
                                ),
                                "new_text": (
                                    "    start = (page - 1) * page_size\n"
                                    "    total_pages = (len(items) + page_size - 1) // page_size"
                                ),
                            },
                        )
                    ],
                    total_tokens=140,
                ),
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            call_id="ca_3",
                            tool_name="finish",
                            arguments={"summary": "Located via CodeAtlas and fixed paginator."},
                        )
                    ],
                    total_tokens=90,
                ),
            ]
        )

        runner = CodingReActRunner(
            store=store,
            sandbox=DockerSandbox(),
            llm_client=client,
            work_root=data_dir / "workspaces",
            codeatlas_gateway=gateway,
        )
        run_id, _ = runner.submit(
            repo_dir=repo_dir,
            goal=task.goal,
            output_dir=out_dir,
            hidden_tests_dir=hidden_dir,
            request_key="codeatlas-demo-1",
        )
        res = runner.execute_run(run_id)
        assert res.status == RunStatus.SUCCEEDED, res.error
        assert received_queries == ["where is pagination start offset computed"]
        assert (out_dir / "solution.patch").is_file()
        assert DockerSandbox().list_managed_containers(run_id=run_id) == []
    finally:
        server.shutdown()
        server.server_close()
