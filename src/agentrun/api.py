"""FastAPI control-plane API for submitting runs, inspecting state/events/budgets, and artifacts."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from agentrun.dashboard import DASHBOARD_HTML
from agentrun.react_runner import _build_repo_manifest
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
) -> FastAPI:
    """Create a FastAPI application backed by SQLiteStore under data_dir."""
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

    app = FastAPI(
        title="AgentRun Control Plane",
        version="0.1.0",
        description="Durable, sandboxed background execution runtime for autonomous agents.",
    )
    app.state.store = store
    app.state.data_dir = root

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
        }

    @app.get("/benchmark-status")
    def benchmark_status() -> dict[str, Any]:
        """Return live checkpoint status of the Head-to-Head benchmark JSON if present."""
        repo_root = Path(__file__).resolve().parent.parent.parent
        candidates = [
            repo_root / "docs" / "benchmarks" / "polyglot_miniswe_h2h_glm45flash.json",
            repo_root / "docs" / "benchmarks" / "polyglot_h2h_glm45flash.json",
        ]
        for fp in candidates:
            if fp.is_file():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    return {"available": True, "source_file": fp.name, "report": data}
                except json.JSONDecodeError:
                    return {"available": False, "source_file": fp.name, "report": None}
        return {"available": False, "source_file": None, "report": None}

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
