"""Host-side anti-tamper verifier for coding tasks using isolated :ro public + hidden test runs."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field

from agentrun.coding_tools import PatchSummary, extract_unified_patch
from agentrun.models import SandboxLimits
from agentrun.sandbox import SandboxExecutor, truncate_utf8

_IGNORE_COPY = shutil.ignore_patterns(
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.pyc", "*.pyo"
)

_VERIFY_PYTEST_CODE = r"""
import os, subprocess, sys

target = os.environ["AGENTRUN_VERIFY_TARGET"]
cmd = [
    sys.executable,
    "-m",
    "pytest",
    "-q",
    "--tb=short",
    "-o",
    "cache_dir=/tmp/.pytest_cache",
    target,
]
env = dict(os.environ)
env["PYTHONPATH"] = "/workspace/input:/workspace/input/src"
proc = subprocess.run(cmd, cwd="/workspace/input", env=env)
raise SystemExit(proc.returncode)
"""


class CodingVerificationResult(BaseModel):
    """Structured outcome of host-side anti-tamper coding verification."""

    passed: bool
    public_tests_passed: bool = False
    hidden_tests_passed: bool = False
    tampering_detected: bool = False
    changed_files: list[str] = Field(default_factory=list)
    added_files: list[str] = Field(default_factory=list)
    deleted_files: list[str] = Field(default_factory=list)
    modified_test_files: list[str] = Field(default_factory=list)
    patch_sha256: str = ""
    patch_text: str = ""
    public_output: str = ""
    hidden_output: str = ""
    errors: list[str] = Field(default_factory=list)


class CodingVerifier:
    """Independently verifies agent patches against clean repo snapshots and host hidden tests.

    Security guarantees:
    1. Rejects edits to protected test files (anti-tampering).
    2. Applies the extracted unified diff via `git apply` onto a fresh original repo copy.
    3. Executes both public and host-only hidden tests inside fresh hardened `--network none`
       Docker containers with the patched repository mounted strictly `:ro`.
    """

    def __init__(
        self,
        sandbox: SandboxExecutor,
        *,
        limits: SandboxLimits | None = None,
        disallow_test_edits: bool = True,
        max_output_bytes: int = 8192,
    ) -> None:
        self.sandbox = sandbox
        self.limits = limits or SandboxLimits(timeout_seconds=30.0)
        self.disallow_test_edits = disallow_test_edits
        self.max_output_bytes = max_output_bytes

    def _run_ro_pytest(
        self,
        *,
        ro_repo_dir: Path,
        scratch_dir: Path,
        target: str,
        run_id: str,
        step_id: str,
    ) -> tuple[bool, str]:
        res = self.sandbox.run_python(
            code=_VERIFY_PYTEST_CODE,
            input_dir=ro_repo_dir,
            work_dir=scratch_dir,
            run_id=run_id,
            step_id=step_id,
            env={"AGENTRUN_VERIFY_TARGET": target},
            limits=self.limits,
        )
        combined = "\n".join(p for p in (res.stdout.strip(), res.stderr.strip()) if p)
        clipped, _ = truncate_utf8(combined, self.max_output_bytes)
        if res.timed_out:
            return False, f"Verification timed out ({res.duration_ms} ms).\n{clipped}".strip()
        if res.oom_killed or res.exit_code == 137:
            return False, f"Verification OOM killed.\n{clipped}".strip()
        return res.exit_code == 0, clipped

    def verify(
        self,
        *,
        original_repo: Path,
        modified_repo: Path,
        run_id: str,
        hidden_tests_dir: Path | None = None,
        require_non_empty_patch: bool = False,
        run_public_tests: bool = True,
    ) -> CodingVerificationResult:
        patch: PatchSummary = extract_unified_patch(original_repo, modified_repo)
        errors: list[str] = []

        if self.disallow_test_edits and patch.modified_test_files:
            errors.append(
                f"TEST_TAMPERING_DETECTED: protected test files modified: "
                f"{patch.modified_test_files}"
            )
            return CodingVerificationResult(
                passed=False,
                tampering_detected=True,
                changed_files=patch.changed_files,
                added_files=patch.added_files,
                deleted_files=patch.deleted_files,
                modified_test_files=patch.modified_test_files,
                patch_sha256=patch.patch_sha256,
                patch_text=patch.patch_text,
                errors=errors,
            )

        if require_non_empty_patch and not patch.patch_text.strip():
            errors.append("Empty patch: agent produced no code modifications.")
            return CodingVerificationResult(
                passed=False,
                patch_sha256=patch.patch_sha256,
                patch_text=patch.patch_text,
                errors=errors,
            )

        with tempfile.TemporaryDirectory(prefix=f"agentrun-verify-{run_id[:8]}-") as td:
            root = Path(td)
            clean_repo = root / "clean_repo"
            scratch = root / "scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            shutil.copytree(original_repo, clean_repo, ignore=_IGNORE_COPY, symlinks=True)

            # Validate & apply unified patch cleanly via `git apply`
            if patch.patch_text.strip():
                patch_file = root / "solution.patch"
                patch_file.write_text(patch.patch_text, encoding="utf-8")
                apply_proc = subprocess.run(
                    ["git", "apply", "--whitespace=nowarn", str(patch_file)],
                    cwd=str(clean_repo),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if apply_proc.returncode != 0:
                    errors.append(
                        f"Patch failed clean git apply: "
                        f"{(apply_proc.stderr or apply_proc.stdout).strip()}"
                    )
                    return CodingVerificationResult(
                        passed=False,
                        changed_files=patch.changed_files,
                        added_files=patch.added_files,
                        deleted_files=patch.deleted_files,
                        patch_sha256=patch.patch_sha256,
                        patch_text=patch.patch_text,
                        errors=errors,
                    )

            # 1. Run public tests in a fresh :ro hardened container (if repo ships public tests)
            if run_public_tests:
                public_ok, public_out = self._run_ro_pytest(
                    ro_repo_dir=clean_repo,
                    scratch_dir=scratch,
                    target="/workspace/input",
                    run_id=run_id,
                    step_id="verify-public",
                )
                if not public_ok:
                    errors.append("Public test suite failed during clean verification.")
            else:
                public_ok, public_out = True, "(skipped: external official test suite only)"

            # 2. Run host-only hidden tests in a fresh :ro hardened container
            hidden_ok = True
            hidden_out = ""
            if hidden_tests_dir is not None and hidden_tests_dir.is_dir():
                hidden_stage = root / "hidden_stage"
                shutil.copytree(clean_repo, hidden_stage, ignore=_IGNORE_COPY, symlinks=True)
                hidden_dst = hidden_stage / "__agentrun_hidden_tests__"
                shutil.copytree(hidden_tests_dir, hidden_dst, ignore=_IGNORE_COPY, symlinks=True)
                hidden_ok, hidden_out = self._run_ro_pytest(
                    ro_repo_dir=hidden_stage,
                    scratch_dir=scratch,
                    target="/workspace/input/__agentrun_hidden_tests__",
                    run_id=run_id,
                    step_id="verify-hidden",
                )
                if not hidden_ok:
                    errors.append("Host-only hidden test suite failed.")

        return CodingVerificationResult(
            passed=public_ok and hidden_ok and len(errors) == 0,
            public_tests_passed=public_ok,
            hidden_tests_passed=hidden_ok,
            tampering_detected=False,
            changed_files=patch.changed_files,
            added_files=patch.added_files,
            deleted_files=patch.deleted_files,
            modified_test_files=patch.modified_test_files,
            patch_sha256=patch.patch_sha256,
            patch_text=patch.patch_text,
            public_output=public_out,
            hidden_output=hidden_out,
            errors=errors,
        )
