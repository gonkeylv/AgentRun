"""SQLite WAL persistence layer for runs, step checkpoints, events, artifacts, and budgets."""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from agentrun.models import (
    ArtifactRecord,
    ExecutionPlan,
    RunStatus,
    StepStatus,
    ToolCall,
    ToolResult,
    VerificationResult,
)
from agentrun.transcript import Transcript


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_step_input_hash(
    *,
    step_id: str,
    tool_call: ToolCall,
    input_sha256: str,
) -> str:
    """Deterministic content hash identifying a step's exact inputs."""
    canonical = json.dumps(
        {
            "step_id": step_id,
            "tool_name": tool_call.tool_name,
            "arguments": tool_call.arguments,
            "input_sha256": input_sha256,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RunRecord(BaseModel):
    """Persisted run state in SQLite."""

    run_id: str
    request_key: str | None = None
    goal: str
    input_file: str
    input_sha256: str
    output_dir: str
    work_dir: str
    status: RunStatus
    plan: ExecutionPlan | None = None
    verification: VerificationResult | None = None
    error: str | None = None
    lease_owner: str | None = None
    lease_expires_at: float | None = None
    lease_epoch: int = 0
    created_at: str
    updated_at: str


class StepCheckpointRecord(BaseModel):
    """Persisted step checkpoint keyed by (run_id, step_id, input_hash)."""

    run_id: str
    step_id: str
    input_hash: str
    seq: int
    description: str
    tool_call: ToolCall
    tool_result: ToolResult | None = None
    status: StepStatus
    attempt_count: int = 0
    produced_artifacts: list[str] = Field(default_factory=list)
    updated_at: str


class EventRecord(BaseModel):
    """Append-only event ledger entry."""

    event_id: int
    run_id: str
    step_id: str | None = None
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class BudgetRecord(BaseModel):
    """Persisted execution budget for a run."""

    run_id: str
    max_calls: int = 20
    used_calls: int = 0
    max_tokens: int | None = None
    used_tokens: int = 0
    deadline_epoch: float | None = None
    updated_at: str


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    request_key TEXT UNIQUE,
    goal TEXT NOT NULL,
    input_file TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    work_dir TEXT NOT NULL,
    status TEXT NOT NULL,
    plan_json TEXT,
    verification_json TEXT,
    error TEXT,
    lease_owner TEXT,
    lease_expires_at REAL,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_status_lease
    ON runs (status, lease_expires_at);

CREATE TABLE IF NOT EXISTS steps (
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    seq INTEGER NOT NULL,
    description TEXT NOT NULL,
    tool_call_json TEXT NOT NULL,
    tool_result_json TEXT,
    status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    produced_artifacts_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, step_id, input_hash),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_steps_run_seq
    ON steps (run_id, seq);

CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    step_id TEXT,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_events_run_id
    ON events (run_id, event_id);

CREATE TABLE IF NOT EXISTS artifacts (
    run_id TEXT NOT NULL,
    name TEXT NOT NULL,
    stage TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, name, stage),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS budgets (
    run_id TEXT PRIMARY KEY,
    max_calls INTEGER NOT NULL DEFAULT 20,
    used_calls INTEGER NOT NULL DEFAULT 0,
    max_tokens INTEGER,
    used_tokens INTEGER NOT NULL DEFAULT 0,
    deadline_epoch REAL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);
"""


class RunStore(ABC):
    """Abstract persistence backend (swappable with Postgres in production)."""

    @abstractmethod
    def submit_run(
        self,
        *,
        goal: str,
        input_file: Path,
        output_dir: Path,
        work_root: Path,
        request_key: str | None = None,
        run_id: str | None = None,
        max_calls: int = 20,
        max_tokens: int | None = None,
        deadline_seconds: float | None = None,
    ) -> tuple[RunRecord, bool]:
        """Idempotently create or return an existing run for request_key."""

    @abstractmethod
    def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a run by ID."""

    @abstractmethod
    def get_run_by_request_key(self, request_key: str) -> RunRecord | None:
        """Fetch a run by its idempotency request_key."""


class SQLiteStore(RunStore):
    """Crash-safe SQLite WAL storage engine."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,  # Explicit transaction management
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=15000;")
        return conn

    @contextmanager
    def _transaction(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            stmt = "BEGIN IMMEDIATE;" if immediate else "BEGIN;"
            for attempt in range(6):
                try:
                    conn.execute(stmt)
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or attempt == 5:
                        raise
                    time.sleep(0.02 * (2**attempt) + random.uniform(0.0, 0.02))
            yield conn
            conn.execute("COMMIT;")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA_SQL)
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(runs);").fetchall()
            }
            if "lease_epoch" not in cols:
                conn.execute(
                    "ALTER TABLE runs ADD COLUMN lease_epoch INTEGER NOT NULL DEFAULT 0;"
                )
        finally:
            conn.close()

    def journal_mode(self) -> str:
        conn = self._connect()
        try:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""
        finally:
            conn.close()

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            request_key=row["request_key"],
            goal=row["goal"],
            input_file=row["input_file"],
            input_sha256=row["input_sha256"],
            output_dir=row["output_dir"],
            work_dir=row["work_dir"],
            status=RunStatus(row["status"]),
            plan=ExecutionPlan.model_validate_json(row["plan_json"])
            if row["plan_json"]
            else None,
            verification=VerificationResult.model_validate_json(row["verification_json"])
            if row["verification_json"]
            else None,
            error=row["error"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            lease_epoch=int(row["lease_epoch"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_step(row: sqlite3.Row) -> StepCheckpointRecord:
        return StepCheckpointRecord(
            run_id=row["run_id"],
            step_id=row["step_id"],
            input_hash=row["input_hash"],
            seq=row["seq"],
            description=row["description"],
            tool_call=ToolCall.model_validate_json(row["tool_call_json"]),
            tool_result=ToolResult.model_validate_json(row["tool_result_json"])
            if row["tool_result_json"]
            else None,
            status=StepStatus(row["status"]),
            attempt_count=row["attempt_count"],
            produced_artifacts=json.loads(row["produced_artifacts_json"]),
            updated_at=row["updated_at"],
        )

    def submit_run(
        self,
        *,
        goal: str,
        input_file: Path,
        output_dir: Path,
        work_root: Path,
        request_key: str | None = None,
        run_id: str | None = None,
        max_calls: int = 20,
        max_tokens: int | None = None,
        deadline_seconds: float | None = None,
    ) -> tuple[RunRecord, bool]:
        input_path = Path(input_file).resolve()
        if not input_path.is_file():
            raise FileNotFoundError(f"Input file does not exist: {input_path}")

        input_sha = compute_file_sha256(input_path)
        new_run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        out_path = Path(output_dir).resolve()
        work_dir = (Path(work_root).resolve() / new_run_id).resolve()
        now = _utc_now_iso()
        deadline_epoch = (time.time() + deadline_seconds) if deadline_seconds is not None else None

        with self._transaction(immediate=True) as conn:
            if request_key is not None:
                existing = conn.execute(
                    "SELECT * FROM runs WHERE request_key = ?", (request_key,)
                ).fetchone()
                if existing is not None:
                    return self._row_to_run(existing), False

            conn.execute(
                """
                INSERT INTO runs (
                    run_id, request_key, goal, input_file, input_sha256,
                    output_dir, work_dir, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_run_id,
                    request_key,
                    goal,
                    str(input_path),
                    input_sha,
                    str(out_path),
                    str(work_dir),
                    RunStatus.PENDING.value,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO budgets (
                    run_id, max_calls, used_calls, max_tokens, used_tokens,
                    deadline_epoch, updated_at
                ) VALUES (?, ?, 0, ?, 0, ?, ?)
                """,
                (new_run_id, max_calls, max_tokens, deadline_epoch, now),
            )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, NULL, ?, ?, ?)
                """,
                (
                    new_run_id,
                    "run_created",
                    json.dumps(
                        {
                            "request_key": request_key,
                            "input_file": str(input_path),
                            "input_sha256": input_sha,
                        }
                    ),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (new_run_id,)).fetchone()
            assert row is not None
            return self._row_to_run(row), True

    def get_run(self, run_id: str) -> RunRecord | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row is not None else None
        finally:
            conn.close()

    def get_run_by_request_key(self, request_key: str) -> RunRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM runs WHERE request_key = ?", (request_key,)
            ).fetchone()
            return self._row_to_run(row) if row is not None else None
        finally:
            conn.close()

    def list_runs(self) -> list[RunRecord]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM runs ORDER BY created_at ASC").fetchall()
            return [self._row_to_run(r) for r in rows]
        finally:
            conn.close()

    def save_plan(self, run_id: str, plan: ExecutionPlan) -> None:
        now = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE runs SET plan_json = ?, status = ?, updated_at = ? WHERE run_id = ?",
                (plan.model_dump_json(), RunStatus.RUNNING.value, now, run_id),
            )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    "plan_recorded",
                    json.dumps(
                        {
                            "planner_name": plan.planner_name,
                            "model_name": plan.model_name,
                            "step_ids": [s.step_id for s in plan.steps],
                        }
                    ),
                    now,
                ),
            )

    def update_run_status(
        self,
        run_id: str,
        status: RunStatus,
        *,
        verification: VerificationResult | None = None,
        error: str | None = None,
        event_type: str | None = None,
        event_payload: dict[str, Any] | None = None,
    ) -> None:
        now = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    verification_json = COALESCE(?, verification_json),
                    error = ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    status.value,
                    verification.model_dump_json() if verification is not None else None,
                    error,
                    now,
                    run_id,
                ),
            )
            if event_type:
                conn.execute(
                    """
                    INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                    VALUES (?, NULL, ?, ?, ?)
                    """,
                    (run_id, event_type, json.dumps(event_payload or {}), now),
                )

    def get_step(
        self, run_id: str, step_id: str, input_hash: str
    ) -> StepCheckpointRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM steps
                WHERE run_id = ? AND step_id = ? AND input_hash = ?
                """,
                (run_id, step_id, input_hash),
            ).fetchone()
            return self._row_to_step(row) if row is not None else None
        finally:
            conn.close()

    def list_steps(self, run_id: str) -> list[StepCheckpointRecord]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM steps WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
            return [self._row_to_step(r) for r in rows]
        finally:
            conn.close()

    def begin_step_attempt(
        self,
        *,
        run_id: str,
        step_id: str,
        input_hash: str,
        seq: int,
        description: str,
        tool_call: ToolCall,
    ) -> int:
        """Mark step running, increment attempt_count, and persist tool_call event atomically."""
        now = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            existing = conn.execute(
                """
                SELECT attempt_count FROM steps
                WHERE run_id = ? AND step_id = ? AND input_hash = ?
                """,
                (run_id, step_id, input_hash),
            ).fetchone()
            if existing is None:
                attempt = 1
                conn.execute(
                    """
                    INSERT INTO steps (
                        run_id, step_id, input_hash, seq, description,
                        tool_call_json, status, attempt_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        step_id,
                        input_hash,
                        seq,
                        description,
                        tool_call.model_dump_json(),
                        StepStatus.RUNNING.value,
                        attempt,
                        now,
                    ),
                )
            else:
                attempt = int(existing["attempt_count"]) + 1
                conn.execute(
                    """
                    UPDATE steps
                    SET tool_call_json = ?, status = ?, attempt_count = ?, updated_at = ?
                    WHERE run_id = ? AND step_id = ? AND input_hash = ?
                    """,
                    (
                        tool_call.model_dump_json(),
                        StepStatus.RUNNING.value,
                        attempt,
                        now,
                        run_id,
                        step_id,
                        input_hash,
                    ),
                )

            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    step_id,
                    "tool_call_recorded",
                    json.dumps(
                        {
                            "attempt": attempt,
                            "input_hash": input_hash,
                            "description": description,
                            "tool_call": tool_call.model_dump(),
                        }
                    ),
                    now,
                ),
            )
            return attempt

    def record_tool_result_event(
        self,
        *,
        run_id: str,
        step_id: str,
        tool_result: ToolResult,
        healed: bool = False,
    ) -> None:
        now = _utc_now_iso()
        event_type = "tool_call_healed" if healed else "tool_result_recorded"
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    step_id,
                    event_type,
                    json.dumps({"tool_result": tool_result.model_dump()}),
                    now,
                ),
            )

    def commit_step(
        self,
        *,
        run_id: str,
        step_id: str,
        input_hash: str,
        status: StepStatus,
        tool_result: ToolResult,
        produced_artifacts: list[ArtifactRecord],
    ) -> None:
        """Atomically commit step completion state and staged artifact records."""
        now = _utc_now_iso()
        artifact_names = [a.name for a in produced_artifacts]
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                UPDATE steps
                SET tool_result_json = ?,
                    status = ?,
                    produced_artifacts_json = ?,
                    updated_at = ?
                WHERE run_id = ? AND step_id = ? AND input_hash = ?
                """,
                (
                    tool_result.model_dump_json(),
                    status.value,
                    json.dumps(artifact_names),
                    now,
                    run_id,
                    step_id,
                    input_hash,
                ),
            )
            for art in produced_artifacts:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO artifacts (
                        run_id, name, stage, path, sha256, size_bytes, created_at
                    ) VALUES (?, ?, 'staged', ?, ?, ?, ?)
                    """,
                    (run_id, art.name, art.path, art.sha256, art.size_bytes, now),
                )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    step_id,
                    "step_committed",
                    json.dumps(
                        {
                            "input_hash": input_hash,
                            "status": status.value,
                            "produced_artifacts": artifact_names,
                        }
                    ),
                    now,
                ),
            )

    def record_published_artifacts(
        self, run_id: str, artifacts: list[ArtifactRecord]
    ) -> None:
        now = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            for art in artifacts:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO artifacts (
                        run_id, name, stage, path, sha256, size_bytes, created_at
                    ) VALUES (?, ?, 'published', ?, ?, ?, ?)
                    """,
                    (run_id, art.name, art.path, art.sha256, art.size_bytes, now),
                )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    "artifacts_published",
                    json.dumps({"artifacts": [a.name for a in artifacts]}),
                    now,
                ),
            )

    def get_artifacts(self, run_id: str, stage: str = "published") -> list[ArtifactRecord]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT name, path, sha256, size_bytes
                FROM artifacts
                WHERE run_id = ? AND stage = ?
                ORDER BY name ASC
                """,
                (run_id, stage),
            ).fetchall()
            return [
                ArtifactRecord(
                    name=r["name"],
                    path=r["path"],
                    sha256=r["sha256"],
                    size_bytes=r["size_bytes"],
                )
                for r in rows
            ]
        finally:
            conn.close()

    def append_event(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        step_id: str | None = None,
    ) -> None:
        now = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, step_id, event_type, json.dumps(payload or {}), now),
            )

    def list_events(self, run_id: str) -> list[EventRecord]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY event_id ASC",
                (run_id,),
            ).fetchall()
            return [
                EventRecord(
                    event_id=r["event_id"],
                    run_id=r["run_id"],
                    step_id=r["step_id"],
                    event_type=r["event_type"],
                    payload=json.loads(r["payload_json"]),
                    created_at=r["created_at"],
                )
                for r in rows
            ]
        finally:
            conn.close()

    def load_transcript(self, run_id: str) -> Transcript:
        """Reconstruct append-only Transcript from persisted SQLite events."""
        run = self.get_run(run_id)
        tx = Transcript()
        if run is not None:
            tx.append_message(
                "user", f"Goal: {run.goal}\nInput: {Path(run.input_file).name}"
            )
        for ev in self.list_events(run_id):
            if ev.event_type == "tool_call_recorded":
                tc = ToolCall.model_validate(ev.payload["tool_call"])
                tx.append_tool_call(tc, content=str(ev.payload.get("description", "")))
            elif ev.event_type in ("tool_result_recorded", "tool_call_healed"):
                tr = ToolResult.model_validate(ev.payload["tool_result"])
                tx.append_tool_result(tr)
        return tx

    def get_budget(self, run_id: str) -> BudgetRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            return self._row_to_budget(row)
        finally:
            conn.close()

    @staticmethod
    def _row_to_budget(row: sqlite3.Row) -> BudgetRecord:
        return BudgetRecord(
            run_id=row["run_id"],
            max_calls=row["max_calls"],
            used_calls=row["used_calls"],
            max_tokens=row["max_tokens"],
            used_tokens=row["used_tokens"],
            deadline_epoch=row["deadline_epoch"],
            updated_at=row["updated_at"],
        )

    def claim_next_run(
        self,
        worker_id: str,
        *,
        lease_seconds: float = 30.0,
    ) -> RunRecord | None:
        """Atomically claim the oldest pending run or an expired running lease."""
        now_epoch = time.time()
        expires_at = now_epoch + lease_seconds
        now_iso = _utc_now_iso()

        with self._transaction(immediate=True) as conn:
            row = conn.execute(
                """
                SELECT * FROM runs
                WHERE status = ?
                   OR (status = ? AND (lease_expires_at IS NULL OR lease_expires_at <= ?))
                ORDER BY
                    CASE WHEN status = ? THEN 0 ELSE 1 END,
                    created_at ASC
                LIMIT 1
                """,
                (
                    RunStatus.PENDING.value,
                    RunStatus.RUNNING.value,
                    now_epoch,
                    RunStatus.PENDING.value,
                ),
            ).fetchone()
            if row is None:
                return None

            run_id = str(row["run_id"])
            prev_status = str(row["status"])
            prev_owner = row["lease_owner"]
            new_epoch = int(row["lease_epoch"]) + 1
            reclaimed = prev_status == RunStatus.RUNNING.value and prev_owner is not None

            conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    lease_owner = ?,
                    lease_expires_at = ?,
                    lease_epoch = ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (RunStatus.RUNNING.value, worker_id, expires_at, new_epoch, now_iso, run_id),
            )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    "lease_reclaimed" if reclaimed else "lease_claimed",
                    json.dumps(
                        {
                            "worker_id": worker_id,
                            "previous_owner": prev_owner,
                            "lease_epoch": new_epoch,
                            "lease_expires_at": expires_at,
                        }
                    ),
                    now_iso,
                ),
            )
            updated = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            assert updated is not None
            return self._row_to_run(updated)

    def renew_lease(
        self,
        run_id: str,
        worker_id: str,
        *,
        lease_seconds: float = 30.0,
        lease_epoch: int | None = None,
    ) -> bool:
        """Extend an active lease only if still owned by worker_id (and matching lease_epoch)."""
        expires_at = time.time() + lease_seconds
        now_iso = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            if lease_epoch is not None:
                cur = conn.execute(
                    """
                    UPDATE runs
                    SET lease_expires_at = ?, updated_at = ?
                    WHERE run_id = ? AND lease_owner = ? AND lease_epoch = ? AND status = ?
                    """,
                    (
                        expires_at,
                        now_iso,
                        run_id,
                        worker_id,
                        lease_epoch,
                        RunStatus.RUNNING.value,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE runs
                    SET lease_expires_at = ?, updated_at = ?
                    WHERE run_id = ? AND lease_owner = ? AND status = ?
                    """,
                    (expires_at, now_iso, run_id, worker_id, RunStatus.RUNNING.value),
                )
            return cur.rowcount == 1

    def verify_lease(
        self,
        run_id: str,
        worker_id: str,
        lease_epoch: int,
    ) -> bool:
        """Fencing check: return True iff worker_id still holds the active lease_epoch."""
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT 1 FROM runs
                WHERE run_id = ? AND lease_owner = ? AND lease_epoch = ? AND status = ?
                """,
                (run_id, worker_id, lease_epoch, RunStatus.RUNNING.value),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def release_lease(
        self,
        run_id: str,
        worker_id: str,
        *,
        lease_epoch: int | None = None,
    ) -> None:
        """Clear lease fields if currently owned by worker_id (and matching lease_epoch)."""
        now_iso = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            if lease_epoch is not None:
                conn.execute(
                    """
                    UPDATE runs
                    SET lease_owner = NULL, lease_expires_at = NULL, updated_at = ?
                    WHERE run_id = ? AND lease_owner = ? AND lease_epoch = ?
                    """,
                    (now_iso, run_id, worker_id, lease_epoch),
                )
            else:
                conn.execute(
                    """
                    UPDATE runs
                    SET lease_owner = NULL, lease_expires_at = NULL, updated_at = ?
                    WHERE run_id = ? AND lease_owner = ?
                    """,
                    (now_iso, run_id, worker_id),
                )

    def count_pending_or_active_runs(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM runs WHERE status IN (?, ?)",
                (RunStatus.PENDING.value, RunStatus.RUNNING.value),
            ).fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def reserve_budget(
        self,
        run_id: str,
        *,
        call_delta: int = 1,
        token_delta: int = 0,
        step_id: str | None = None,
    ) -> tuple[bool, str | None, BudgetRecord]:
        """Atomically verify hard limits and pre-debit persistent call/token budget."""
        now_epoch = time.time()
        now_iso = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM budgets WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"Budget record missing for run_id: {run_id}")
            budget = self._row_to_budget(row)

            if budget.deadline_epoch is not None and now_epoch >= budget.deadline_epoch:
                return False, "DEADLINE_EXCEEDED", budget
            if budget.used_calls + call_delta > budget.max_calls:
                return False, "MAX_CALLS_EXCEEDED", budget
            if (
                budget.max_tokens is not None
                and (
                    budget.used_tokens >= budget.max_tokens
                    or budget.used_tokens + token_delta > budget.max_tokens
                )
            ):
                return False, "MAX_TOKENS_EXCEEDED", budget

            new_calls = budget.used_calls + call_delta
            new_tokens = budget.used_tokens + token_delta
            conn.execute(
                """
                UPDATE budgets
                SET used_calls = ?, used_tokens = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (new_calls, new_tokens, now_iso, run_id),
            )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    step_id,
                    "budget_debited",
                    json.dumps(
                        {
                            "call_delta": call_delta,
                            "token_delta": token_delta,
                            "used_calls": new_calls,
                            "max_calls": budget.max_calls,
                            "used_tokens": new_tokens,
                            "max_tokens": budget.max_tokens,
                        }
                    ),
                    now_iso,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            assert updated is not None
            return True, None, self._row_to_budget(updated)

    def record_token_usage(
        self,
        run_id: str,
        tokens: int,
        *,
        step_id: str | None = None,
    ) -> tuple[bool, BudgetRecord]:
        """Persist actual LLM token usage and report whether max_tokens remains within limit."""
        now_iso = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM budgets WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"Budget record missing for run_id: {run_id}")
            budget = self._row_to_budget(row)
            new_tokens = budget.used_tokens + max(0, tokens)
            conn.execute(
                "UPDATE budgets SET used_tokens = ?, updated_at = ? WHERE run_id = ?",
                (new_tokens, now_iso, run_id),
            )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    step_id,
                    "tokens_recorded",
                    json.dumps(
                        {
                            "tokens": tokens,
                            "used_tokens": new_tokens,
                            "max_tokens": budget.max_tokens,
                        }
                    ),
                    now_iso,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            assert updated is not None
            out = self._row_to_budget(updated)
            within_limit = out.max_tokens is None or out.used_tokens <= out.max_tokens
            return within_limit, out

    def cancel_run(
        self, run_id: str, *, reason: str = "Cancelled by user"
    ) -> tuple[RunRecord, bool]:
        """Atomically cancel a pending/running job and bump lease_epoch to fence any live worker."""
        now = _utc_now_iso()
        with self._transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown run_id: {run_id}")
            rec = self._row_to_run(row)
            if rec.status in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.BUDGET_EXCEEDED):
                return rec, False
            new_epoch = rec.lease_epoch + 1
            conn.execute(
                """
                UPDATE runs
                SET status = ?, error = ?, lease_owner = NULL, lease_expires_at = NULL,
                    lease_epoch = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (RunStatus.FAILED.value, reason, new_epoch, now, run_id),
            )
            conn.execute(
                """
                INSERT INTO events (run_id, step_id, event_type, payload_json, created_at)
                VALUES (?, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    "run_cancelled",
                    json.dumps(
                        {
                            "reason": reason,
                            "previous_status": rec.status.value,
                            "new_lease_epoch": new_epoch,
                        }
                    ),
                    now,
                ),
            )
            updated = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            assert updated is not None
            return self._row_to_run(updated), True

    def is_cancelled(self, run_id: str) -> bool:
        """Return True if a run has been explicitly cancelled by the user."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM events WHERE run_id = ? AND event_type = 'run_cancelled' LIMIT 1",
                (run_id,),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def delete_run(self, run_id: str) -> RunRecord | None:
        """Atomically delete a run and all its steps/events/artifacts/budgets from SQLite."""
        with self._transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            rec = self._row_to_run(row)
            for table in ("artifacts", "events", "steps", "budgets", "runs"):
                conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
            return rec


