"""FastAPI control-plane API for submitting runs, inspecting state/events/budgets, and artifacts."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from agentrun.codeatlas_tool import CodeAtlasGatewayTool
from agentrun.dashboard import DASHBOARD_HTML
from agentrun.llm_client import OpenAICompatToolClient, ToolCallingClient
from agentrun.models import SandboxLimits
from agentrun.react_runner import CodingReActRunner, _build_repo_manifest
from agentrun.runner import LeaseLostError
from agentrun.sandbox import DockerSandbox
from agentrun.storage import SQLiteStore

_SAFE_ARTIFACT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class SubmitRunRequest(BaseModel):
    """Request body for submitting a new durable AgentRun job."""

    goal: str = (
        "Inspect CSV quality, clean duplicates/anomalies, "
        "compute regional stats, and write summary."
    )
    input_file: str | None = None
    input_filename: str | None = None
    input_csv_content: str | None = None
    request_key: str | None = None
    max_calls: int = Field(default=20, ge=1, le=500)
    max_tokens: int | None = Field(default=None, ge=1)
    deadline_seconds: float | None = Field(default=None, gt=0)


class SubmitCodingRunRequest(BaseModel):
    """Request body for dispatching a background Coding Agent job (Mini Codex Cloud)."""

    repo_dir: str
    goal: str
    hidden_tests_dir: str | None = None
    request_key: str | None = None
    max_calls: int = Field(default=20, ge=1, le=500)
    max_tokens: int | None = Field(default=80000, ge=1)
    deadline_seconds: float | None = Field(default=None, gt=0)


def create_app(
    *,
    data_dir: Path,
    sandbox: DockerSandbox | None = None,
    auto_worker: bool = False,
    llm_base_url: str | None = None,
    llm_model: str | None = None,
    llm_client: ToolCallingClient | None = None,
    sandbox_image: str | None = None,
    codeatlas_url: str | None = None,
    max_turns: int = 16,
    poll_interval: float = 0.5,
) -> FastAPI:
    """Create a FastAPI application backed by SQLiteStore under data_dir.

    When `auto_worker=True`, a built-in background Coding Worker thread automatically claims
    queued `/coding-runs` jobs via SQLite WAL transactional leases (`lease_epoch` Fencing),
    executes them inside `--network none` Docker sandboxes, and publishes verified patches.
    """
    root = Path(data_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    store = SQLiteStore(root / "agentrun.db")
    uploads_dir = root / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    outputs_root = root / "outputs"
    outputs_root.mkdir(parents=True, exist_ok=True)
    work_root = root / "workspaces"
    work_root.mkdir(parents=True, exist_ok=True)
    sb = sandbox or DockerSandbox()

    eff_base_url = (
        llm_base_url
        or os.environ.get("AGENTRUN_LLM_BASE_URL")
        or "https://api.deepseek.com/v1"
    )
    eff_model = llm_model or os.environ.get("AGENTRUN_LLM_MODEL") or "deepseek-flash"
    eff_image = (
        sandbox_image or os.environ.get("AGENTRUN_SANDBOX_IMAGE") or "agentrun-sandbox:latest"
    )
    eff_codeatlas_url = (codeatlas_url or os.environ.get("AGENTRUN_CODEATLAS_URL") or "").strip()
    eff_codeatlas_url_opt: str | None = eff_codeatlas_url.rstrip("/") if eff_codeatlas_url else None
    worker_state: dict[str, Any] = {
        "enabled": auto_worker,
        "worker_id": "coding-worker-auto",
        "model": eff_model if auto_worker else None,
        "base_url": eff_base_url if auto_worker else None,
        "sandbox_image": eff_image,
        "codeatlas_url": eff_codeatlas_url_opt,
        "active_run_id": None,
        "completed_runs": 0,
        "last_error": None,
    }
    stop_event = threading.Event()
    worker_thread: threading.Thread | None = None

    def _coding_worker_loop() -> None:
        client_obj = llm_client or OpenAICompatToolClient(
            base_url=eff_base_url,
            model=eff_model,
            timeout_seconds=120.0,
        )
        limits = SandboxLimits(
            image=eff_image,
            timeout_seconds=60.0,
            max_output_bytes=16384,
        )
        gateway = (
            CodeAtlasGatewayTool(base_url=eff_codeatlas_url_opt)
            if eff_codeatlas_url_opt
            else None
        )
        runner = CodingReActRunner(
            store=store,
            sandbox=sb,
            llm_client=client_obj,
            work_root=work_root,
            limits=limits,
            max_turns=max_turns,
            compact_threshold_tokens=64000,
            protect_tests=True,
            codeatlas_gateway=gateway,
        )
        wid = str(worker_state["worker_id"])
        while not stop_event.is_set():
            claimed = store.claim_next_run(wid, lease_seconds=30.0)
            if claimed is None:
                stop_event.wait(poll_interval)
                continue
            events = store.list_events(claimed.run_id)
            cfg_ev = next((ev for ev in events if ev.event_type == "coding_run_configured"), None)
            if cfg_ev is None:
                store.release_lease(claimed.run_id, wid, lease_epoch=claimed.lease_epoch)
                stop_event.wait(poll_interval)
                continue
            worker_state["active_run_id"] = claimed.run_id
            worker_state["last_error"] = None
            try:
                if gateway is not None and eff_codeatlas_url_opt is not None:
                    orig_repo = str(cfg_ev.payload.get("original_repo") or "")
                    if orig_repo:
                        gateway.default_repository = orig_repo
                        try:
                            idx_resp = httpx.post(
                                f"{eff_codeatlas_url_opt}/index",
                                json={"repository": orig_repo},
                                timeout=180.0,
                            )
                            idx_resp.raise_for_status()
                            idx_body = idx_resp.json()
                            store.append_event(
                                claimed.run_id,
                                "codeatlas_indexed",
                                {
                                    "repository": orig_repo,
                                    "url": eff_codeatlas_url_opt,
                                    "files": idx_body.get("files_indexed")
                                    or idx_body.get("file_count"),
                                    "chunks": idx_body.get("chunks_indexed")
                                    or idx_body.get("chunk_count"),
                                },
                            )
                        except Exception as idx_exc:
                            store.append_event(
                                claimed.run_id,
                                "codeatlas_indexed",
                                {
                                    "repository": orig_repo,
                                    "url": eff_codeatlas_url_opt,
                                    "error": f"{type(idx_exc).__name__}: {idx_exc}",
                                },
                            )
                runner.execute_run(
                    claimed.run_id,
                    worker_id=wid,
                    lease_seconds=30.0,
                    lease_epoch=claimed.lease_epoch,
                )
                worker_state["completed_runs"] = int(worker_state["completed_runs"]) + 1
            except LeaseLostError:
                # Fenced out cleanly (e.g. user clicked Stop / Cancel)
                sb.cleanup_run_containers(claimed.run_id)
            except Exception as exc:  # pragma: no cover - defensive background loop
                worker_state["last_error"] = f"{type(exc).__name__}: {exc}"
            finally:
                worker_state["active_run_id"] = None

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        nonlocal worker_thread
        if auto_worker:
            stop_event.clear()
            worker_thread = threading.Thread(
                target=_coding_worker_loop,
                name="agentrun-auto-coding-worker",
                daemon=True,
            )
            worker_thread.start()
        try:
            yield
        finally:
            if auto_worker:
                stop_event.set()
                if worker_thread is not None:
                    worker_thread.join(timeout=5.0)

    app = FastAPI(
        title="AgentRun Control Plane",
        version="0.2.0",
        description="Durable, sandboxed background execution runtime for autonomous agents.",
        lifespan=_lifespan,
    )
    app.state.store = store
    app.state.data_dir = root
    app.state.worker_state = worker_state

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(content=DASHBOARD_HTML)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "journal_mode": store.journal_mode(),
            "pending_or_active_runs": store.count_pending_or_active_runs(),
            "managed_containers": len(sb.list_managed_containers()),
            "auto_worker": dict(worker_state),
        }

    @app.get("/benchmark-status")
    def benchmark_status() -> dict[str, Any]:
        """Return latest SWE-bench 51-task 3-way A/B/C (or Polyglot H2H) benchmark JSON."""
        repo_root = Path(__file__).resolve().parent.parent.parent
        candidates = [
            repo_root / "docs" / "benchmarks" / "swebench_abc_deepseek_flash.json",
            repo_root / "docs" / "benchmarks" / "polyglot_miniswe_h2h_glm45flash.json",
            repo_root / "docs" / "benchmarks" / "polyglot_h2h_glm45flash.json",
        ]
        for fp in candidates:
            if fp.is_file():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    kind = "swebench_abc" if "swebench" in fp.name else "polyglot_h2h"
                    return {
                        "available": True,
                        "kind": kind,
                        "source_file": fp.name,
                        "report": data,
                    }
                except json.JSONDecodeError:
                    return {
                        "available": False,
                        "kind": None,
                        "source_file": fp.name,
                        "report": None,
                    }
        return {"available": False, "kind": None, "source_file": None, "report": None}

    @app.post("/runs")
    def submit_run(
        req: SubmitRunRequest,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        eff_key = idempotency_key or req.request_key

        # Fast-path idempotency lookup before writing any uploaded CSV
        if eff_key is not None:
            existing = store.get_run_by_request_key(eff_key)
            if existing is not None:
                response.status_code = 200
                return {
                    "run_id": existing.run_id,
                    "created": False,
                    "status": existing.status.value,
                    "request_key": existing.request_key,
                    "output_dir": existing.output_dir,
                }

        if req.input_csv_content is not None:
            fname = req.input_filename or "input.csv"
            if not _SAFE_ARTIFACT_RE.match(fname) or ".." in fname:
                raise HTTPException(status_code=400, detail=f"Invalid input_filename: {fname}")
            upload_subdir = uploads_dir / uuid.uuid4().hex[:12]
            upload_subdir.mkdir(parents=True, exist_ok=True)
            input_path = upload_subdir / fname
            input_path.write_text(req.input_csv_content, encoding="utf-8")
        elif req.input_file is not None:
            input_path = Path(req.input_file).resolve()
            if not input_path.is_file():
                raise HTTPException(
                    status_code=400, detail=f"input_file not found: {req.input_file}"
                )
        else:
            raise HTTPException(
                status_code=400,
                detail="Either 'input_file' or 'input_csv_content' must be provided.",
            )

        run_id = f"run-{uuid.uuid4().hex[:12]}"
        output_dir = outputs_root / run_id
        record, created = store.submit_run(
            goal=req.goal,
            input_file=input_path,
            output_dir=output_dir,
            work_root=work_root,
            request_key=eff_key,
            run_id=run_id,
            max_calls=req.max_calls,
            max_tokens=req.max_tokens,
            deadline_seconds=req.deadline_seconds,
        )
        response.status_code = 201 if created else 200
        return {
            "run_id": record.run_id,
            "created": created,
            "status": record.status.value,
            "request_key": record.request_key,
            "output_dir": record.output_dir,
        }

    @app.post("/coding-runs")
    def submit_coding_run(
        req: SubmitCodingRunRequest,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        eff_key = idempotency_key or req.request_key
        if eff_key is not None:
            existing = store.get_run_by_request_key(eff_key)
            if existing is not None:
                response.status_code = 200
                return {
                    "run_id": existing.run_id,
                    "created": False,
                    "status": existing.status.value,
                    "request_key": existing.request_key,
                    "output_dir": existing.output_dir,
                }

        repo_resolved = Path(req.repo_dir).resolve()
        if not repo_resolved.is_dir():
            raise HTTPException(status_code=400, detail=f"repo_dir not found: {req.repo_dir}")
        hidden_resolved: Path | None = None
        if req.hidden_tests_dir:
            hidden_resolved = Path(req.hidden_tests_dir).resolve()
            if not hidden_resolved.is_dir():
                raise HTTPException(
                    status_code=400,
                    detail=f"hidden_tests_dir not found: {req.hidden_tests_dir}",
                )

        run_id = f"crun-{uuid.uuid4().hex[:12]}"
        output_dir = outputs_root / run_id
        manifest = _build_repo_manifest(repo_resolved, work_root / "_manifests")
        record, created = store.submit_run(
            goal=req.goal,
            input_file=manifest,
            output_dir=output_dir,
            work_root=work_root,
            request_key=eff_key,
            run_id=run_id,
            max_calls=req.max_calls,
            max_tokens=req.max_tokens,
            deadline_seconds=req.deadline_seconds,
        )
        if created:
            store.append_event(
                record.run_id,
                "coding_run_configured",
                {
                    "original_repo": str(repo_resolved),
                    "hidden_tests_dir": str(hidden_resolved) if hidden_resolved else None,
                },
            )
        response.status_code = 201 if created else 200
        return {
            "run_id": record.run_id,
            "created": created,
            "status": record.status.value,
            "request_key": record.request_key,
            "output_dir": record.output_dir,
        }

    @app.get("/runs")
    def list_runs() -> dict[str, Any]:
        runs = store.list_runs()
        return {
            "count": len(runs),
            "runs": [
                {
                    "run_id": r.run_id,
                    "request_key": r.request_key,
                    "status": r.status.value,
                    "goal": r.goal,
                    "created_at": r.created_at,
                    "updated_at": r.updated_at,
                }
                for r in runs
            ],
        }

    @app.get("/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        rec = store.get_run(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        budget = store.get_budget(run_id)
        steps = store.list_steps(run_id)
        artifacts = store.get_artifacts(run_id, stage="published")
        return {
            "run_id": rec.run_id,
            "request_key": rec.request_key,
            "status": rec.status.value,
            "goal": rec.goal,
            "input_file": rec.input_file,
            "output_dir": rec.output_dir,
            "lease_owner": rec.lease_owner,
            "lease_epoch": rec.lease_epoch,
            "error": rec.error,
            "verification": rec.verification.model_dump() if rec.verification else None,
            "budget": budget.model_dump() if budget else None,
            "steps": [
                {
                    "step_id": s.step_id,
                    "status": s.status.value,
                    "attempt_count": s.attempt_count,
                    "produced_artifacts": s.produced_artifacts,
                }
                for s in steps
            ],
            "artifacts": [a.model_dump() for a in artifacts],
            "created_at": rec.created_at,
            "updated_at": rec.updated_at,
        }

    @app.post("/runs/{run_id}/cancel")
    def cancel_run(run_id: str) -> dict[str, Any]:
        """Stop a pending or running job, bump its fencing epoch, and reap active containers."""
        try:
            rec, cancelled = store.cancel_run(run_id, reason="用户手动停止任务 (Cancelled by user)")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}") from exc
        reaped = sb.cleanup_run_containers(run_id)
        return {
            "run_id": rec.run_id,
            "cancelled": cancelled,
            "status": rec.status.value,
            "lease_epoch": rec.lease_epoch,
            "reaped_containers": reaped,
        }

    @app.delete("/runs/{run_id}")
    def delete_run(run_id: str) -> dict[str, Any]:
        """Stop any active container for run_id and delete its SQLite records and local dirs."""
        reaped = sb.cleanup_run_containers(run_id)
        rec = store.delete_run(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        for folder in (Path(rec.output_dir), Path(rec.work_dir)):
            try:
                resolved = folder.resolve()
                if resolved.is_relative_to(root) and resolved.exists():
                    shutil.rmtree(resolved, ignore_errors=True)
            except OSError:
                pass
        return {
            "run_id": run_id,
            "deleted": True,
            "reaped_containers": reaped,
        }

    @app.get("/runs/{run_id}/events")
    def get_run_events(run_id: str) -> dict[str, Any]:
        if store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        events = store.list_events(run_id)
        return {
            "run_id": run_id,
            "count": len(events),
            "events": [e.model_dump() for e in events],
        }

    @app.get("/runs/{run_id}/budget")
    def get_run_budget(run_id: str) -> dict[str, Any]:
        budget = store.get_budget(run_id)
        if budget is None:
            raise HTTPException(status_code=404, detail=f"Budget not found for run: {run_id}")
        return budget.model_dump()

    @app.get("/runs/{run_id}/artifacts/{artifact_name}")
    def download_artifact(run_id: str, artifact_name: str) -> FileResponse:
        if not _SAFE_ARTIFACT_RE.match(artifact_name) or ".." in artifact_name:
            raise HTTPException(status_code=400, detail="Invalid artifact name.")
        rec = store.get_run(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        out_dir = Path(rec.output_dir).resolve()
        candidate = (out_dir / artifact_name).resolve()
        if candidate.parent != out_dir or not candidate.is_file():
            raise HTTPException(
                status_code=404,
                detail=f"Artifact '{artifact_name}' not available for run '{run_id}'.",
            )
        return FileResponse(path=str(candidate), filename=artifact_name)

    return app
