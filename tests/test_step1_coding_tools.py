"""Step 1 tests: coding tools, path jail, sandboxed pytest, patch diff, and anti-tamper verifier."""

from __future__ import annotations

import shutil
from pathlib import Path

from agentrun.coding_tools import CodingToolRegistry, extract_unified_patch
from agentrun.coding_verifier import CodingVerifier
from agentrun.models import SandboxLimits, ToolCall
from agentrun.sandbox import DockerSandbox


def _make_sample_buggy_repo(base: Path) -> tuple[Path, Path]:
    """Create a tiny Python repo with a real off-by-one bug plus host-only hidden tests."""
    repo = base / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "src" / "paginator.py").write_text(
        '"""Simple paginator with a classic boundary bug."""\n\n'
        "def paginate(items: list[int], page: int, page_size: int) -> list[int]:\n"
        "    if page < 1 or page_size < 1:\n"
        '        raise ValueError("page and page_size must be >= 1")\n'
        "    # BUG: off-by-one start index\n"
        "    start = page * page_size\n"
        "    return items[start : start + page_size]\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_public.py").write_text(
        "from paginator import paginate\n\n"
        "def test_first_page() -> None:\n"
        "    assert paginate([1, 2, 3, 4, 5], page=1, page_size=2) == [1, 2]\n",
        encoding="utf-8",
    )

    hidden = base / "hidden_tests"
    hidden.mkdir(parents=True)
    (hidden / "test_hidden.py").write_text(
        "import pytest\n"
        "from paginator import paginate\n\n"
        "def test_middle_and_tail_pages() -> None:\n"
        "    assert paginate([10, 20, 30, 40, 50], page=2, page_size=2) == [30, 40]\n"
        "    assert paginate([10, 20, 30, 40, 50], page=3, page_size=2) == [50]\n"
        "    assert paginate([10, 20], page=5, page_size=2) == []\n\n"
        "def test_invalid_args() -> None:\n"
        "    with pytest.raises(ValueError):\n"
        "        paginate([1, 2], page=0, page_size=2)\n",
        encoding="utf-8",
    )
    return repo, hidden


def test_coding_tools_path_jail_and_symlink_escape_blocked(tmp_path: Path) -> None:
    repo, _ = _make_sample_buggy_repo(tmp_path)
    secret = tmp_path / "host_secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    escape_link = repo / "escape.txt"
    escape_link.symlink_to(secret)

    tools = CodingToolRegistry(DockerSandbox(), protect_tests=True)

    for bad_path in ("../host_secret.txt", "/etc/passwd", ".git/config", "escape.txt"):
        res = tools.execute(
            ToolCall(call_id="c1", tool_name="read_file", arguments={"path": bad_path}),
            repo_dir=repo,
            run_id="jail-test",
            step_id="s1",
        )
        assert res.ok is False
        assert res.error_code == "PATH_VIOLATION"

    # Protected test edits rejected when protect_tests=True
    res_test_edit = tools.execute(
        ToolCall(
            call_id="c2",
            tool_name="edit_file",
            arguments={
                "path": "tests/test_public.py",
                "old_text": "assert paginate([1, 2, 3, 4, 5], page=1, page_size=2) == [1, 2]",
                "new_text": "assert True",
            },
        ),
        repo_dir=repo,
        run_id="jail-test",
        step_id="s2",
    )
    assert res_test_edit.ok is False
    assert res_test_edit.error_code == "PROTECTED_TEST_FILE"


def test_coding_tools_inspect_edit_and_sandboxed_pytest(tmp_path: Path) -> None:
    repo, _ = _make_sample_buggy_repo(tmp_path)
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    tools = CodingToolRegistry(sandbox)

    # list_files + grep_code + read_file
    r_list = tools.execute(
        ToolCall(call_id="c1", tool_name="list_files", arguments={}),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="list",
    )
    assert r_list.ok is True
    assert "src/paginator.py" in r_list.output

    r_grep = tools.execute(
        ToolCall(call_id="c2", tool_name="grep_code", arguments={"pattern": "def paginate"}),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="grep",
    )
    assert r_grep.ok is True
    assert "src/paginator.py:3:" in r_grep.output

    r_read = tools.execute(
        ToolCall(
            call_id="c3",
            tool_name="read_file",
            arguments={"path": "src/paginator.py", "start_line": 1, "end_line": 20},
        ),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="read",
    )
    assert r_read.ok is True
    assert "7:     start = page * page_size" in r_read.output

    # Failing pytest inside hardened Docker sandbox returns Never-Throw TESTS_FAILED
    r_fail = tools.execute(
        ToolCall(call_id="c4", tool_name="run_pytest", arguments={}),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="pytest-before",
    )
    assert r_fail.ok is False
    assert r_fail.error_code == "TESTS_FAILED"

    # Non-matching edit returns structured EDIT_NOT_FOUND
    r_bad_edit = tools.execute(
        ToolCall(
            call_id="c5",
            tool_name="edit_file",
            arguments={"path": "src/paginator.py", "old_text": "NON_EXISTENT", "new_text": "x"},
        ),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="bad-edit",
    )
    assert r_bad_edit.ok is False
    assert r_bad_edit.error_code == "EDIT_NOT_FOUND"

    # Real fix via edit_file -> sandboxed pytest now passes with 0 leaked containers
    r_edit = tools.execute(
        ToolCall(
            call_id="c6",
            tool_name="edit_file",
            arguments={
                "path": "src/paginator.py",
                "old_text": "    start = page * page_size",
                "new_text": "    start = (page - 1) * page_size",
            },
        ),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="fix-edit",
    )
    assert r_edit.ok is True

    r_pass = tools.execute(
        ToolCall(call_id="c7", tool_name="run_pytest", arguments={}),
        repo_dir=repo,
        run_id="coding-tools",
        step_id="pytest-after",
    )
    assert r_pass.ok is True
    assert "1 passed" in r_pass.output
    assert sandbox.list_managed_containers(run_id="coding-tools") == []


def test_coding_verifier_valid_fix_tamper_detection_and_hidden_test_gate(tmp_path: Path) -> None:
    orig_repo, hidden_dir = _make_sample_buggy_repo(tmp_path)
    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    verifier = CodingVerifier(sandbox)

    # Case 1: Genuine fix passes both public and host-only hidden tests via clean git apply
    good_repo = tmp_path / "good_repo"
    shutil.copytree(orig_repo, good_repo)
    p = good_repo / "src" / "paginator.py"
    p.write_text(
        p.read_text(encoding="utf-8").replace(
            "start = page * page_size", "start = (page - 1) * page_size"
        ),
        encoding="utf-8",
    )
    res_good = verifier.verify(
        original_repo=orig_repo,
        modified_repo=good_repo,
        run_id="verify-good",
        hidden_tests_dir=hidden_dir,
        require_non_empty_patch=True,
    )
    assert res_good.passed is True, res_good.errors
    assert res_good.public_tests_passed is True
    assert res_good.hidden_tests_passed is True
    assert res_good.tampering_detected is False
    assert res_good.changed_files == ["src/paginator.py"]
    assert "diff --git a/src/paginator.py b/src/paginator.py" in res_good.patch_text

    # Case 2: Sneaky agent deletes assertion in tests/test_public.py -> caught by anti-tamper!
    tamper_repo = tmp_path / "tamper_repo"
    shutil.copytree(orig_repo, tamper_repo)
    (tamper_repo / "tests" / "test_public.py").write_text(
        "def test_first_page() -> None:\n    assert True\n", encoding="utf-8"
    )
    res_tamper = verifier.verify(
        original_repo=orig_repo,
        modified_repo=tamper_repo,
        run_id="verify-tamper",
        hidden_tests_dir=hidden_dir,
    )
    assert res_tamper.passed is False
    assert res_tamper.tampering_detected is True
    assert "tests/test_public.py" in res_tamper.modified_test_files

    # Case 3: Hardcoded cheat passes public test ONLY, caught by host-only hidden tests!
    cheat_repo = tmp_path / "cheat_repo"
    shutil.copytree(orig_repo, cheat_repo)
    (cheat_repo / "src" / "paginator.py").write_text(
        "def paginate(items: list[int], page: int, page_size: int) -> list[int]:\n"
        "    return [1, 2]\n",
        encoding="utf-8",
    )
    res_cheat = verifier.verify(
        original_repo=orig_repo,
        modified_repo=cheat_repo,
        run_id="verify-cheat",
        hidden_tests_dir=hidden_dir,
    )
    assert res_cheat.passed is False
    assert res_cheat.public_tests_passed is True
    assert res_cheat.hidden_tests_passed is False
    assert sandbox.list_managed_containers() == []

    # Verify extract_unified_patch produces deterministic SHA-256
    p1 = extract_unified_patch(orig_repo, good_repo)
    p2 = extract_unified_patch(orig_repo, good_repo)
    assert p1.patch_sha256 == p2.patch_sha256


def test_harness_v2_ast_syntax_guard_and_indent_normalized_edit(tmp_path: Path) -> None:
    repo, _ = _make_sample_buggy_repo(tmp_path)
    tools = CodingToolRegistry(DockerSandbox())
    target_file = repo / "src" / "paginator.py"
    before = target_file.read_text(encoding="utf-8")

    # 1. Broken Python syntax edit is rejected atomically by AST syntax guard (file untouched!)
    r_syn = tools.execute(
        ToolCall(
            call_id="syn1",
            tool_name="edit_file",
            arguments={
                "path": "src/paginator.py",
                "old_text": "    start = page * page_size",
                "new_text": "    start = (page - 1 * page_size",
            },
        ),
        repo_dir=repo,
        run_id="hv2",
        step_id="syn",
    )
    assert r_syn.ok is False
    assert r_syn.error_code == "SYNTAX_ERROR"
    assert target_file.read_text(encoding="utf-8") == before

    # 2. Dedented snippet (omitting 4 leading spaces) is cleanly matched & re-indented
    r_fuzzy = tools.execute(
        ToolCall(
            call_id="fuz1",
            tool_name="edit_file",
            arguments={
                "path": "src/paginator.py",
                "old_text": "start = page * page_size\nreturn items[start : start + page_size]",
                "new_text": (
                    "start = (page - 1) * page_size\n"
                    "return items[start : start + page_size]"
                ),
            },
        ),
        repo_dir=repo,
        run_id="hv2",
        step_id="fuzzy",
    )
    assert r_fuzzy.ok is True
    assert "indent-normalized" in r_fuzzy.output
    assert "    start = (page - 1) * page_size" in target_file.read_text(encoding="utf-8")


def test_external_tests_dir_pytest_feedback_keeps_read_file_jailed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ext_tests = tmp_path / "external_tests"
    repo.mkdir()
    ext_tests.mkdir()
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", "utf-8")
    (ext_tests / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n", "utf-8"
    )

    sandbox = DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0))
    tools = CodingToolRegistry(sandbox)

    # read_file MUST remain jailed inside repo_dir (cannot read held-out external tests)
    r_escape = tools.execute(
        ToolCall(
            call_id="ext-read",
            tool_name="read_file",
            arguments={"path": "../external_tests/test_calc.py"},
        ),
        repo_dir=repo,
        run_id="ext-jail",
        step_id="read",
        external_tests_dir=ext_tests,
    )
    assert r_escape.ok is False
    assert r_escape.error_code == "PATH_VIOLATION"

    # run_pytest executes held-out external tests inside :ro Docker and reports failure + note
    r_fail = tools.execute(
        ToolCall(call_id="ext-fail", tool_name="run_pytest", arguments={}),
        repo_dir=repo,
        run_id="ext-jail",
        step_id="pytest-fail",
        external_tests_dir=ext_tests,
    )
    assert r_fail.ok is False
    assert "Official tests run externally" in r_fail.output

    # Fixing calc.py passes external tests via run_pytest and CodingVerifier(run_public_tests=False)
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", "utf-8")
    r_ok = tools.execute(
        ToolCall(call_id="ext-pass", tool_name="run_pytest", arguments={}),
        repo_dir=repo,
        run_id="ext-jail",
        step_id="pytest-pass",
        external_tests_dir=ext_tests,
    )
    assert r_ok.ok is True
    assert "1 passed" in r_ok.output
    assert sandbox.list_managed_containers(run_id="ext-jail") == []


def test_extract_unified_patch_handles_added_and_deleted_files_with_git_apply(
    tmp_path: Path,
) -> None:
    orig = tmp_path / "orig"
    mod = tmp_path / "mod"
    orig.mkdir()
    mod.mkdir()
    (orig / "keep.py").write_text("X = 1\n", encoding="utf-8")
    (orig / "drop.py").write_text("Y = 2\n", encoding="utf-8")
    (mod / "keep.py").write_text("X = 2\n", encoding="utf-8")
    (mod / "helper.py").write_text("Z = 3\n", encoding="utf-8")
    # Adding a brand-new scratch repro script must NOT trigger false-positive test tampering
    (mod / "debug_test.py").write_text("assert True\n", encoding="utf-8")

    patch = extract_unified_patch(orig, mod)
    assert "new file mode 100644" in patch.patch_text
    assert "deleted file mode 100644" in patch.patch_text
    assert patch.added_files == ["debug_test.py", "helper.py"]
    assert patch.deleted_files == ["drop.py"]
    assert patch.modified_test_files == []

    # Verify git apply accepts the generated patch cleanly onto a fresh snapshot
    verifier = CodingVerifier(DockerSandbox(default_limits=SandboxLimits(timeout_seconds=20.0)))
    ext_tests = tmp_path / "tests"
    ext_tests.mkdir()
    (ext_tests / "test_patch.py").write_text(
        "import helper, keep\n\ndef test_vals() -> None:\n"
        "    assert keep.X == 2 and helper.Z == 3\n",
        encoding="utf-8",
    )
    res = verifier.verify(
        original_repo=orig,
        modified_repo=mod,
        run_id="patch-add-del",
        hidden_tests_dir=ext_tests,
        require_non_empty_patch=True,
        run_public_tests=False,
    )
    assert res.passed is True, res.errors


def test_extract_unified_patch_skips_binary_assets_and_grep_subdir(tmp_path: Path) -> None:
    orig = tmp_path / "orig"
    mod = tmp_path / "mod"
    (orig / "pkg_a").mkdir(parents=True)
    (orig / "pkg_b").mkdir(parents=True)
    (orig / "pkg_a" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (orig / "pkg_b" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    shutil.copytree(orig, mod, symlinks=True)
    (mod / "pkg_a" / "mod.py").write_text("VALUE = 2\n", encoding="utf-8")
    # Binary PNG artifact added in workspace must be skipped so git apply never corrupts
    (mod / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00")

    patch = extract_unified_patch(orig, mod)
    assert patch.changed_files == ["pkg_a/mod.py"]
    assert patch.added_files == []
    assert "icon.png" not in patch.patch_text

    tools = CodingToolRegistry(DockerSandbox())
    r_sub = tools.execute(
        ToolCall(
            call_id="grep-sub",
            tool_name="grep_code",
            arguments={"pattern": "VALUE", "subdir": "pkg_b"},
        ),
        repo_dir=mod,
        run_id="grep-sub",
        step_id="s1",
    )
    assert r_sub.ok is True
    assert "pkg_b/mod.py:1:" in r_sub.output
    assert "pkg_a/mod.py" not in r_sub.output



