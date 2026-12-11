"""Multi-worker SQLite lease consumer for concurrent background task execution."""

from __future__ import annotations

import os
import socket
import threading
import time
import uuid
from pathlib import Path

from agentrun.models import RunResult, SandboxLimits
from agentrun.planner import Planner
from agentrun.runner import DurableRunner, FaultInjector, LeaseLostError
from agentrun.sandbox import SandboxExecutor
from agentrun.storage import SQLiteStore
from agentrun.verifier import ArtifactVerifier


class Worker:
    """Claims queued or lease-expired runs from SQLite and executes them in sandboxes."""

    def __init__(
        self,
        *,
        store: SQLiteStore,
        sandbox: SandboxExecutor,
        planner: Planner,
        work_root: Path,
        worker_id: str | None = None,
        lease_seconds: float = 15.0,
        poll_interval: float = 0.15,
        verifier: ArtifactVerifier | None = None,
        limits: SandboxLimits | None = None,
        fault_injector: FaultInjector | None = None,
        step_token_cost: int = 0,
    ) -> None:
        self.store = store
        self.worker_id = worker_id or (
            f"worker-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        )
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval
        self.runner = DurableRunner(
            store=store,
            sandbox=sandbox,
            planner=planner,
            work_root=work_root,
            verifier=verifier,
            limits=limits,
            fault_injector=fault_injector,
            step_token_cost=step_token_cost,
        )

    def run_once(self) -> RunResult | None:
        """Attempt to claim and execute a single eligible run."""
        claimed = self.store.claim_next_run(
            self.worker_id, lease_seconds=self.lease_seconds
        )
        if claimed is None:
            return None
        try:
            return self.runner.execute_run(
                claimed.run_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
                lease_epoch=claimed.lease_epoch,
            )
        except LeaseLostError:
            # Another healthy worker reclaimed this run; abort cleanly without duplicate publish.
            return None

    def run_until_idle(
        self,
        *,
        max_runs: int | None = None,
        wait_for_active_leases: bool = True,
    ) -> list[RunResult]:
        """Consume runs until queue is drained (optionally waiting for in-flight leases)."""
        results: list[RunResult] = []
        while True:
            if max_runs is not None and len(results) >= max_runs:
                break
            res = self.run_once()
            if res is not None:
                results.append(res)
                continue
            if wait_for_active_leases and self.store.count_pending_or_active_runs() > 0:
                time.sleep(self.poll_interval)
                continue
            break
        return results

    def run_forever(self, stop_event: threading.Event | None = None) -> list[RunResult]:
        """Continuously poll and consume runs until stop_event is set."""
        results: list[RunResult] = []
        while stop_event is None or not stop_event.is_set():
            res = self.run_once()
            if res is not None:
                results.append(res)
            else:
                time.sleep(self.poll_interval)
        return results
