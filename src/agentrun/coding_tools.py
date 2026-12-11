"""Coding Agent tools: path-jailed file I/O, sandboxed pytest, and unified patch diffing."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from agentrun.models import SandboxLimits, ToolCall, ToolResult
from agentrun.sandbox import SandboxExecutor, truncate_utf8

_SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv"}
_SAFE_PYTEST_TARGET_RE = re.compile(r"^[A-Za-z0-9_./:-]{1,200}$")
_SAFE_PYTEST_EXPR_RE = re.compile(r"^[A-Za-z0-9_ ()notandor-]{1,120}$")


class PathJailError(ValueError):
    """Raised when a tool argument attempts to escape the repository workspace."""


def _is_test_relpath(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    name = parts[-1]
    if "tests" in parts or "test" in parts:
        return True
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def resolve_repo_path(repo_root: Path, rel_path: str, *, allow_root: bool = False) -> Path:
    """Resolve rel_path strictly inside repo_root, blocking traversal, symlinks, and .git."""
    if "\x00" in rel_path:
        raise PathJailError("Null byte not allowed in path.")
    cleaned = rel_path.strip()
    if not cleaned or cleaned == ".":
        if allow_root:
            return repo_root.resolve()
        raise PathJailError("File path must not be empty.")
    if cleaned.startswith("/") or cleaned.startswith("\\") or re.match(r"^[A-Za-z]:", cleaned):
        raise PathJailError(f"Absolute path not allowed: '{rel_path}'")

    norm_parts = Path(cleaned).parts
    if any(part == ".." for part in norm_parts):
        raise PathJailError(f"Parent traversal ('..') not allowed: '{rel_path}'")
    if any(part == ".git" for part in norm_parts):
        raise PathJailError(f"Access to '.git' metadata is forbidden: '{rel_path}'")

    root_resolved = repo_root.resolve()
    candidate = (root_resolved / cleaned).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise PathJailError(f"Symlink or path escapes workspace jail: '{rel_path}'")
    return candidate


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


class ListFilesArgs(BaseModel):
    subdir: str = Field(
        default=".", description="Relative subdirectory to list, e.g. '.' or 'src'."
    )
    max_entries: int = Field(
        default=200, ge=1, le=1000, description="Maximum file paths to return."
    )


class ReadFileArgs(BaseModel):
    path: str = Field(
        min_length=1, max_length=256, description="Relative file path, e.g. 'src/paginator.py'."
    )
    start_line: int = Field(default=1, ge=1, description="1-indexed start line.")
    end_line: int = Field(default=200, ge=1, description="1-indexed inclusive end line.")


class GrepCodeArgs(BaseModel):
    pattern: str = Field(min_length=1, max_length=200, description="Python regex pattern to match.")
    glob: str = Field(default="*.py", max_length=64, description="Filename glob filter.")
    max_matches: int = Field(default=50, ge=1, le=200)


class EditFileArgs(BaseModel):
    path: str = Field(
        min_length=1, max_length=256, description="Relative source file path to edit."
    )
    old_text: str = Field(
        min_length=1, description="Exact existing substring to replace (must match file)."
    )
    new_text: str = Field(description="Replacement text.")
    replace_all: bool = Field(default=False, description="Replace all occurrences if true.")


class WriteFileArgs(BaseModel):
    path: str = Field(min_length=1, max_length=256, description="Relative source file path.")
    content: str = Field(max_length=200_000, description="Full UTF-8 file content.")


class RunPytestArgs(BaseModel):
    target: str = Field(
        default="",
        max_length=200,
        description="Optional test path (e.g. 'tests/test_public.py'); empty runs all tests.",
    )
    keyword: str = Field(default="", max_length=120, description="Optional pytest -k filter.")
    maxfail: int = Field(default=5, ge=1, le=50)


class FinishTaskArgs(BaseModel):
    summary: str = Field(
        min_length=1, max_length=4000, description="Concise summary of the verified fix."
    )


class PatchSummary(BaseModel):
    """Unified git-compatible patch computed between original and modified repository snapshots."""

    patch_text: str
    patch_sha256: str
    changed_files: list[str] = Field(default_factory=list)
    added_files: list[str] = Field(default_factory=list)
    deleted_files: list[str] = Field(default_factory=list)
    modified_test_files: list[str] = Field(default_factory=list)


def _iter_repo_files(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    root_resolved = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root_resolved):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        cur = Path(dirpath)
        for fname in sorted(filenames):
            if fname.endswith((".pyc", ".pyo")) or fname.startswith(".tmp"):
                continue
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            rel = fpath.relative_to(root_resolved).as_posix()
            files[rel] = fpath
    return files


def extract_unified_patch(original_repo: Path, modified_repo: Path) -> PatchSummary:
    """Compute deterministic git-apply-compatible unified diff between two repo snapshots."""
    orig_files = _iter_repo_files(original_repo)
    mod_files = _iter_repo_files(modified_repo)
    all_paths = sorted(set(orig_files.keys()) | set(mod_files.keys()))

    diff_chunks: list[str] = []
    changed: list[str] = []
    added: list[str] = []
    deleted: list[str] = []
    modified_tests: list[str] = []

    for rel in all_paths:
        orig_p = orig_files.get(rel)
        mod_p = mod_files.get(rel)

        orig_text = orig_p.read_text(encoding="utf-8", errors="replace") if orig_p else None
        mod_text = mod_p.read_text(encoding="utf-8", errors="replace") if mod_p else None

        if orig_text == mod_text:
            continue

        if orig_text is None and mod_text is not None:
            added.append(rel)
            orig_lines: list[str] = []
            mod_lines = mod_text.splitlines(keepends=True)
            from_header = "/dev/null"
            to_header = f"b/{rel}"
        elif orig_text is not None and mod_text is None:
            deleted.append(rel)
            orig_lines = orig_text.splitlines(keepends=True)
            mod_lines = []
            from_header = f"a/{rel}"
            to_header = "/dev/null"
        else:
            assert orig_text is not None and mod_text is not None
            changed.append(rel)
            orig_lines = orig_text.splitlines(keepends=True)
            mod_lines = mod_text.splitlines(keepends=True)
            from_header = f"a/{rel}"
            to_header = f"b/{rel}"

        if _is_test_relpath(rel):
            modified_tests.append(rel)

        # Ensure trailing newline for clean git apply hunks
        if orig_lines and not orig_lines[-1].endswith("\n"):
            orig_lines[-1] += "\n"
        if mod_lines and not mod_lines[-1].endswith("\n"):
            mod_lines[-1] += "\n"

        diff_lines = list(
            difflib.unified_diff(
                orig_lines,
                mod_lines,
                fromfile=from_header,
                tofile=to_header,
                lineterm="\n",
            )
        )
        if diff_lines:
            diff_chunks.append(f"diff --git a/{rel} b/{rel}\n" + "".join(diff_lines))

    patch_text = "".join(diff_chunks)
    patch_sha = hashlib.sha256(patch_text.encode("utf-8")).hexdigest()
    return PatchSummary(
        patch_text=patch_text,
        patch_sha256=patch_sha,
        changed_files=changed,
        added_files=added,
        deleted_files=deleted,
        modified_test_files=modified_tests,
    )


_PYTEST_RUNNER_CODE = r"""
import json, os, subprocess, sys

cfg = json.loads(os.environ["AGENTRUN_PYTEST_ARGS"])
cmd = [
    sys.executable,
    "-m",
    "pytest",
    "-q",
    "--tb=short",
    f"--maxfail={cfg['maxfail']}",
    "-o",
    "cache_dir=/tmp/.pytest_cache",
]
if cfg.get("keyword"):
    cmd.extend(["-k", cfg["keyword"]])
if cfg.get("target"):
    cmd.append(cfg["target"])

env = dict(os.environ)
env["PYTHONPATH"] = "/workspace/work:/workspace/work/src"
proc = subprocess.run(cmd, cwd="/workspace/work", env=env)
raise SystemExit(proc.returncode)
"""


class CodingToolRegistry:
    """Allowlisted Claude-Code-style tool registry for sandboxed coding tasks."""

    _SCHEMAS: dict[str, tuple[type[BaseModel], str]] = {
        "list_files": (
            ListFilesArgs,
            "List relative file paths in the repository workspace.",
        ),
        "read_file": (
            ReadFileArgs,
            "Read a bounded line range of a repository file with line numbers.",
        ),
        "grep_code": (
            GrepCodeArgs,
            "Search repository files using a regex pattern and return matching lines.",
        ),
        "edit_file": (
            EditFileArgs,
            "Perform an exact search-and-replace edit on a repository file.",
        ),
        "write_file": (
            WriteFileArgs,
            "Create or overwrite a source file inside the repository workspace.",
        ),
        "run_pytest": (
            RunPytestArgs,
            "Execute pytest inside the isolated --network none Docker sandbox.",
        ),
        "finish": (
            FinishTaskArgs,
            "Declare the coding task complete after tests pass.",
        ),
    }

    def __init__(
        self,
        sandbox: SandboxExecutor,
        *,
        max_output_bytes: int = 8192,
        protect_tests: bool = False,
    ) -> None:
        self.sandbox = sandbox
        self.max_output_bytes = max_output_bytes
        self.protect_tests = protect_tests

    def describe_openai_tools(self) -> list[dict[str, Any]]:
        """Export tool definitions in OpenAI function-calling format."""
        tools: list[dict[str, Any]] = []
        for name, (model_cls, desc) in self._SCHEMAS.items():
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": desc,
                        "parameters": model_cls.model_json_schema(),
                    },
                }
            )
        return tools

    def execute(
        self,
        tool_call: ToolCall,
        *,
        repo_dir: Path,
        run_id: str,
        step_id: str,
        limits: SandboxLimits | None = None,
    ) -> ToolResult:
        """Validate and execute a coding tool call. Never raises."""
        started = time.monotonic()
        name = tool_call.tool_name
        if name not in self._SCHEMAS:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=name,
                ok=False,
                error_code="TOOL_NOT_ALLOWED",
                error_message=f"Tool '{name}' is not in coding allowlist.",
            )

        schema_cls, _ = self._SCHEMAS[name]
        # Many OpenAI-compatible LLMs emit explicit `null` for optional parameters
        cleaned_args = {k: v for k, v in tool_call.arguments.items() if v is not None}
        try:
            args = schema_cls.model_validate(cleaned_args)
        except ValidationError as exc:
            msg, trunc = truncate_utf8(str(exc), 2048)
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=name,
                ok=False,
                error_code="INVALID_ARGUMENTS",
                error_message=msg,
                truncated=trunc,
            )

        try:
            if isinstance(args, ListFilesArgs):
                return self._do_list_files(tool_call, repo_dir, args, started)
            if isinstance(args, ReadFileArgs):
                return self._do_read_file(tool_call, repo_dir, args, started)
            if isinstance(args, GrepCodeArgs):
                return self._do_grep_code(tool_call, repo_dir, args, started)
            if isinstance(args, EditFileArgs):
                return self._do_edit_file(tool_call, repo_dir, args, started)
            if isinstance(args, WriteFileArgs):
                return self._do_write_file(tool_call, repo_dir, args, started)
            if isinstance(args, RunPytestArgs):
                return self._do_run_pytest(tool_call, repo_dir, args, run_id, step_id, limits)
            if isinstance(args, FinishTaskArgs):
                return ToolResult(
                    call_id=tool_call.call_id,
                    tool_name=name,
                    ok=True,
                    exit_code=0,
                    output=args.summary,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
        except PathJailError as exc:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=name,
                ok=False,
                error_code="PATH_VIOLATION",
                error_message=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception as exc:  # pragma: no cover - defensive never-throw guard
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=name,
                ok=False,
                error_code="TOOL_EXECUTION_ERROR",
                error_message=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=name,
            ok=False,
            error_code="TOOL_EXECUTION_ERROR",
            error_message="Unhandled tool branch.",
        )

    def _do_list_files(
        self, tool_call: ToolCall, repo_dir: Path, args: ListFilesArgs, started: float
    ) -> ToolResult:
        target = resolve_repo_path(repo_dir, args.subdir, allow_root=True)
        if not target.is_dir():
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="NOT_FOUND",
                error_message=f"Directory not found: '{args.subdir}'",
            )
        all_files = sorted(_iter_repo_files(target).keys())
        prefix = "" if args.subdir in (".", "") else args.subdir.rstrip("/") + "/"
        shown = [f"{prefix}{rel}" for rel in all_files[: args.max_entries]]
        if len(all_files) > args.max_entries:
            shown.append(f"... ({len(all_files) - args.max_entries} more files omitted)")
        out, trunc = truncate_utf8("\n".join(shown), self.max_output_bytes)
        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=out,
            truncated=trunc,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _do_read_file(
        self, tool_call: ToolCall, repo_dir: Path, args: ReadFileArgs, started: float
    ) -> ToolResult:
        target = resolve_repo_path(repo_dir, args.path)
        if not target.is_file():
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="NOT_FOUND",
                error_message=f"File not found: '{args.path}'",
            )
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start_idx = max(0, args.start_line - 1)
        end_idx = min(len(lines), max(args.start_line, args.end_line))
        numbered = [f"{i}: {lines[i - 1]}" for i in range(start_idx + 1, end_idx + 1)]
        header = f"# {args.path} (lines {start_idx + 1}-{end_idx} of {len(lines)})\n"
        out, trunc = truncate_utf8(header + "\n".join(numbered), self.max_output_bytes)
        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=out,
            truncated=trunc,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _do_grep_code(
        self, tool_call: ToolCall, repo_dir: Path, args: GrepCodeArgs, started: float
    ) -> ToolResult:
        try:
            regex = re.compile(args.pattern)
        except re.error as exc:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="INVALID_REGEX",
                error_message=f"Invalid regex '{args.pattern}': {exc}",
            )

        matches: list[str] = []
        for rel, fpath in _iter_repo_files(repo_dir).items():
            if args.glob and not fnmatch.fnmatch(fpath.name, args.glob):
                continue
            text = fpath.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    matches.append(f"{rel}:{lineno}: {line.strip()}")
                    if len(matches) >= args.max_matches:
                        break
            if len(matches) >= args.max_matches:
                break

        body = "\n".join(matches) if matches else "(no matches)"
        out, trunc = truncate_utf8(body, self.max_output_bytes)
        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=out,
            truncated=trunc,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _do_edit_file(
        self, tool_call: ToolCall, repo_dir: Path, args: EditFileArgs, started: float
    ) -> ToolResult:
        target = resolve_repo_path(repo_dir, args.path)
        rel_posix = target.relative_to(repo_dir.resolve()).as_posix()
        if self.protect_tests and _is_test_relpath(rel_posix):
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="PROTECTED_TEST_FILE",
                error_message=f"Editing protected test file is forbidden: '{rel_posix}'",
            )
        if not target.is_file():
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="NOT_FOUND",
                error_message=f"File not found: '{args.path}'",
            )

        original = target.read_text(encoding="utf-8")
        count = original.count(args.old_text)
        if count == 0:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="EDIT_NOT_FOUND",
                error_message=(
                    f"Target snippet not found in '{args.path}'. "
                    "Read the file first and match whitespace exactly."
                ),
            )
        if count > 1 and not args.replace_all:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="EDIT_AMBIGUOUS",
                error_message=(
                    f"Target snippet matched {count} times in '{args.path}'. "
                    "Provide more surrounding context or set replace_all=true."
                ),
            )

        updated = (
            original.replace(args.old_text, args.new_text)
            if args.replace_all
            else original.replace(args.old_text, args.new_text, 1)
        )
        _atomic_write_text(target, updated)
        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=f"Updated '{rel_posix}' ({count if args.replace_all else 1} replacement).",
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _do_write_file(
        self, tool_call: ToolCall, repo_dir: Path, args: WriteFileArgs, started: float
    ) -> ToolResult:
        target = resolve_repo_path(repo_dir, args.path)
        rel_posix = target.relative_to(repo_dir.resolve()).as_posix()
        if self.protect_tests and _is_test_relpath(rel_posix):
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="PROTECTED_TEST_FILE",
                error_message=f"Writing protected test file is forbidden: '{rel_posix}'",
            )
        _atomic_write_text(target, args.content)
        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=f"Wrote '{rel_posix}' ({len(args.content.encode('utf-8'))} bytes).",
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _do_run_pytest(
        self,
        tool_call: ToolCall,
        repo_dir: Path,
        args: RunPytestArgs,
        run_id: str,
        step_id: str,
        limits: SandboxLimits | None,
    ) -> ToolResult:
        if args.target:
            if not _SAFE_PYTEST_TARGET_RE.match(args.target) or ".." in args.target:
                return ToolResult(
                    call_id=tool_call.call_id,
                    tool_name=tool_call.tool_name,
                    ok=False,
                    error_code="INVALID_ARGUMENTS",
                    error_message=f"Unsafe pytest target: '{args.target}'",
                )
        if args.keyword and not _SAFE_PYTEST_EXPR_RE.match(args.keyword):
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                error_code="INVALID_ARGUMENTS",
                error_message=f"Unsafe pytest -k expression: '{args.keyword}'",
            )

        # Mount an empty read-only input dir and mount repo_dir as /workspace/work
        empty_in = repo_dir.parent / ".empty-input"
        empty_in.mkdir(parents=True, exist_ok=True)
        exec_res = self.sandbox.run_python(
            code=_PYTEST_RUNNER_CODE,
            input_dir=empty_in,
            work_dir=repo_dir,
            run_id=run_id,
            step_id=step_id,
            env={"AGENTRUN_PYTEST_ARGS": args.model_dump_json()},
            limits=limits,
        )

        combined = "\n".join(
            part for part in (exec_res.stdout.strip(), exec_res.stderr.strip()) if part
        )
        out, trunc = truncate_utf8(combined, self.max_output_bytes)

        if exec_res.timed_out:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                exit_code=None,
                output=out,
                error_code="SANDBOX_TIMEOUT",
                error_message=f"pytest timed out after {exec_res.duration_ms} ms.",
                truncated=trunc or exec_res.truncated,
                duration_ms=exec_res.duration_ms,
                container_name=exec_res.container_name,
            )

        if exec_res.oom_killed or exec_res.exit_code == 137:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                exit_code=exec_res.exit_code,
                output=out,
                error_code="SANDBOX_OOM",
                error_message="pytest killed due to sandbox memory limit (OOM).",
                truncated=trunc or exec_res.truncated,
                duration_ms=exec_res.duration_ms,
                container_name=exec_res.container_name,
            )

        if exec_res.exit_code != 0:
            return ToolResult(
                call_id=tool_call.call_id,
                tool_name=tool_call.tool_name,
                ok=False,
                exit_code=exec_res.exit_code,
                output=out,
                error_code="TESTS_FAILED",
                error_message=out or f"pytest exited with code {exec_res.exit_code}.",
                truncated=trunc or exec_res.truncated,
                duration_ms=exec_res.duration_ms,
                container_name=exec_res.container_name,
            )

        return ToolResult(
            call_id=tool_call.call_id,
            tool_name=tool_call.tool_name,
            ok=True,
            exit_code=0,
            output=out,
            truncated=trunc or exec_res.truncated,
            duration_ms=exec_res.duration_ms,
            container_name=exec_res.container_name,
        )
