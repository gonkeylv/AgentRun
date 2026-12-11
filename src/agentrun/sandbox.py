"""Isolated Docker container sandbox executor with strict resource limits and forced cleanup."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import time
from abc import ABC, abstractmethod
from pathlib import Path

from agentrun.models import SandboxExecResult, SandboxLimits

_NAME_SAFE_RE = re.compile(r"[^a-zA-Z0-9_.-]+")


def truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    """Deterministically truncate text to at most max_bytes UTF-8 bytes."""
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text, False
    suffix = f"\n...[truncated to {max_bytes} bytes]".encode()
    budget = max(0, max_bytes - len(suffix))
    clipped = raw[:budget].decode("utf-8", errors="ignore")
    return clipped + suffix.decode("utf-8"), True


def _sanitize_container_part(value: str, max_len: int = 24) -> str:
    cleaned = _NAME_SAFE_RE.sub("-", value).strip("-.")
    return (cleaned or "x")[:max_len]


class SandboxExecutor(ABC):
    """Abstract sandbox interface to decouple runtime from Docker/K8s/Firecracker."""

    @abstractmethod
    def run_python(
        self,
        *,
        code: str,
        input_dir: Path,
        work_dir: Path,
        run_id: str,
        step_id: str,
        env: dict[str, str] | None = None,
        limits: SandboxLimits | None = None,
    ) -> SandboxExecResult:
        """Execute Python code in an isolated sandbox."""

    def cleanup_run_containers(self, run_id: str) -> list[str]:
        """Force-remove any lingering/orphan containers associated with run_id."""
        return []


class DockerSandbox(SandboxExecutor):
    """Docker CLI sandbox enforcing :ro inputs, no network, resource caps, and cleanup."""

    def __init__(
        self,
        default_limits: SandboxLimits | None = None,
        docker_bin: str = "docker",
    ) -> None:
        self.default_limits = default_limits or SandboxLimits()
        self.docker_bin = docker_bin

    def _build_container_name(self, run_id: str, step_id: str) -> str:
        r = _sanitize_container_part(run_id, 16)
        s = _sanitize_container_part(step_id, 20)
        nonce = secrets.token_hex(4)
        return f"agentrun-{r}-{s}-{nonce}"

    def _inspect_oom_killed(self, container_name: str) -> bool:
        try:
            proc = subprocess.run(
                [self.docker_bin, "inspect", "--format", "{{.State.OOMKilled}}", container_name],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
        except Exception:
            return False

    def cleanup_container(self, container_name: str) -> None:
        """Force-remove a container regardless of its current state."""
        try:
            subprocess.run(
                [self.docker_bin, "rm", "-f", container_name],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception:
            # Best-effort cleanup should never raise out of a finally block.
            pass

    def list_managed_containers(self, run_id: str | None = None) -> list[str]:
        """List all containers (running or exited) created by AgentRun."""
        cmd = [self.docker_bin, "ps", "-a", "--filter", "label=agentrun.managed=true"]
        if run_id:
            cmd.extend(["--filter", f"label=agentrun.run_id={run_id}"])
        cmd.extend(["--format", "{{.Names}}"])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode != 0:
            return []
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    def cleanup_run_containers(self, run_id: str) -> list[str]:
        """Reap any orphan containers left behind by a SIGKILLed prior worker for run_id."""
        orphans = self.list_managed_containers(run_id=run_id)
        for name in orphans:
            self.cleanup_container(name)
        return orphans

    def check_available(self, image: str | None = None) -> tuple[bool, str]:
        """Verify Docker daemon is reachable and sandbox image exists."""
        target_image = image or self.default_limits.image
        proc = subprocess.run(
            [self.docker_bin, "image", "inspect", target_image, "--format", "{{.Id}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            return False, f"Sandbox image '{target_image}' unavailable: {detail}"
        return True, proc.stdout.strip()

    def run_python(
        self,
        *,
        code: str,
        input_dir: Path,
        work_dir: Path,
        run_id: str,
        step_id: str,
        env: dict[str, str] | None = None,
        limits: SandboxLimits | None = None,
    ) -> SandboxExecResult:
        cfg = limits or self.default_limits
        container_name = self._build_container_name(run_id, step_id)
        input_path = Path(input_dir).resolve()
        work_path = Path(work_dir).resolve()
        work_path.mkdir(parents=True, exist_ok=True)

        cmd: list[str] = [
            self.docker_bin,
            "run",
            "--name",
            container_name,
            "--label",
            "agentrun.managed=true",
            "--label",
            f"agentrun.run_id={run_id}",
            "--label",
            f"agentrun.step_id={step_id}",
            "--network",
            cfg.network,
            f"--cpus={cfg.cpus}",
            f"--memory={cfg.memory}",
            f"--memory-swap={cfg.memory}",
            f"--pids-limit={cfg.pids_limit}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={cfg.tmpfs_size}",
            "-v",
            f"{input_path}:/workspace/input:ro",
            "-v",
            f"{work_path}:/workspace/work:rw",
            "-w",
            "/workspace/work",
        ]

        if cfg.read_only_root:
            cmd.append("--read-only")

        if hasattr(os, "getuid") and hasattr(os, "getgid"):
            uid, gid = os.getuid(), os.getgid()
            if uid != 0:
                cmd.extend(["--user", f"{uid}:{gid}"])

        if env:
            for k, v in env.items():
                cmd.extend(["-e", f"{k}={v}"])

        cmd.extend([cfg.image, "python", "-I", "-c", code])

        start = time.monotonic()
        timed_out = False
        oom_killed = False
        exit_code: int | None = None
        stdout_raw = ""
        stderr_raw = ""

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cfg.timeout_seconds,
                check=False,
            )
            exit_code = proc.returncode
            stdout_raw = proc.stdout or ""
            stderr_raw = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = None
            if isinstance(exc.stdout, bytes):
                stdout_raw = exc.stdout.decode("utf-8", errors="replace")
            elif isinstance(exc.stdout, str):
                stdout_raw = exc.stdout
            if isinstance(exc.stderr, bytes):
                stderr_raw = exc.stderr.decode("utf-8", errors="replace")
            elif isinstance(exc.stderr, str):
                stderr_raw = exc.stderr
        except FileNotFoundError as exc:
            stderr_raw = f"Docker binary not found: {exc}"
            exit_code = -1
        finally:
            if not timed_out and exit_code is not None and exit_code != 0:
                oom_killed = self._inspect_oom_killed(container_name)
            self.cleanup_container(container_name)

        duration_ms = int((time.monotonic() - start) * 1000)
        stdout_text, out_trunc = truncate_utf8(stdout_raw, cfg.max_output_bytes)
        stderr_text, err_trunc = truncate_utf8(stderr_raw, cfg.max_output_bytes)

        return SandboxExecResult(
            exit_code=exit_code,
            stdout=stdout_text,
            stderr=stderr_text,
            timed_out=timed_out,
            oom_killed=oom_killed,
            truncated=out_trunc or err_trunc,
            duration_ms=duration_ms,
            container_name=container_name,
        )
