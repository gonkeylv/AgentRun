# AgentRun

> **Lightweight Background Coding Agent Runtime (Mini Codex Cloud)** — productionizing autonomous Coding Agents (like Princeton's `SWE-agent/mini-swe-agent`) with SQLite WAL crash recovery, 6/6 hardened `--network none` Docker sandboxes, anti-tamper hidden-test verification, multi-worker lease fencing, and a built-in Web Control Plane — built from scratch in pure Python (`Python 3.12` + `SQLite WAL` + `FastAPI` + `Docker`, **0 LangGraph / 0 Redis / 0 Celery**).

---

## Motivation & Real-World Scenario

Engineering teams increasingly want **unattended background Coding Agents** (the **OpenAI Codex Cloud / GitHub Copilot Coding Agent / Devin** paradigm) that accept batches of CI failure or bug-fix tickets asynchronously, repair code in isolated containers, pass verification tests, and deliver clean patches.

Today's open-source ecosystem is polarized:
- **Heavy cloud frameworks** (e.g., OpenHands) require multi-GB images and heavy middleware that are painful to deploy on single machines or CI runners.
- **Minimal research prototypes** (e.g., Princeton/Stanford's official **`SWE-agent/mini-swe-agent`**) are clean (~100 lines of Python), but intentionally omit production runtime guarantees: as our live chaos audit proves, `mini-swe-agent v2.4.6` runs containers with **0/6 hardening controls** (`bridge` network, writable rootfs, no memory/CPU/PID caps), **leaks running `sleep 2h` orphan containers on `SIGKILL`** (`0%` recovery), allows raw Bash to **tamper with `tests/` undetected**, and lacks an HTTP control plane, idempotency, multi-worker leases, or hard token-budget handoffs.

**AgentRun** bridges this exact gap: keeping zero external middleware (**SQLite WAL + 197 MB offline Docker image**), it fuses a **structured, AST-guarded multi-turn Coding Harness** with a **production-grade Durable Execution Runtime** and optional host-mediated read-only **`CodeAtlas`** code search.

---

## Flagship Evaluation: 51-Task Real `SWE-bench_Verified` 3-Way A/B/C Controlled Ablation

Measured on WSL2 Ubuntu 24.04 + native Docker Engine `29.10.2` (i7-13700H, 15.8 GB RAM). All **51 real multi-file open-source GitHub issues** (`django/django` 39 issues, ~2,357 files + `sympy/sympy` 12 issues, ~1,800 files) are validated against official `SWE-bench_Verified` `gold_patch` + `test_patch` inside the shared `--network none` `agentrun-swebench:latest` sandbox (`docs/benchmarks/swebench_verified_subset.json`). Full raw logs & methodology: [docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md](docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md) | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

![SWE-bench Verified 51-Task 3-Way A/B/C Ablation](docs/assets/swebench_abc_ablation.png)

Controlled 3-way protocol (`docs/benchmarks/swebench_abc_deepseek_flash.json`, **153 total runs**, identical `base_commit`, `problem_statement`, Docker image, `max_steps=20`, **`deepseek-flash` / DeepSeek-V4.1-Flash**, and official `test_patch` evaluator):

| Evaluation Group | **Overall (51 Issues)** | **Django (39 Issues, 2.3k Files)** | **SymPy (12 Issues)** | **Hard Tier (`1–4h`, n=4)** | **Test-Patch Conflicts** | **Avg Steps (Passed)** | **Prompt Cache Hit** | **Leaked Containers** |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **A: Official `mini-swe-agent v2.4.6`** | `14 / 51` (`27.45%`) | `12 / 39` (`30.8%`) | `2 / 12` (`16.7%`) | `0 / 4` (`0%`) | `26 / 51` | `17.43` | `92.32%` | `0` (`1` on `SIGKILL`) |
| **B: `AgentRun` (Standalone)** | **`36 / 51` (`70.59%`)** | `27 / 39` (`69.2%`) | **`9 / 12` (`75.0%`)** | `0 / 4` (`0%`) | **`0 / 51`** | **`14.92`** | `94.24%` | **`0`** |
| **C: `AgentRun + CodeAtlas v0.21`** | **`37 / 51` (`72.55%`)** | **`31 / 39` (`79.5%`)** | `6 / 12` (`50.0%`) | **`1 / 4` (`25%`)** | **`0 / 51`** | `15.46` | **`94.48%`** | **`0`** |

**Key Empirical Takeaways**:
1. **Production Infra Guardrails Directly Boost Real SWE-bench Accuracy (`+43.14 pp`)**: Forensic failure attribution revealed that **`26 / 51` (`51%`)** of official `mini-swe-agent` runs failed because raw Bash modified pre-existing `tests/` files and collided with the official held-out `test_patch` (`git apply` conflict). `AgentRun`'s host-side anti-tamper guard (`protect_tests=True`) eliminated test collisions completely (**`0 / 51`**) while reducing passed-task steps (`17.43 -> 14.92`) and maintaining **`94.24%`–`94.48%`** DeepSeek KV-Cache hit rates.
2. **Real `CodeAtlas v0.21` Hybrid Retrieval Shines on Layered Enterprise Codebases (`+10.3 pp` on Django)**: Running a real host-mediated `CodeAtlas v0.21` server (`86` live read-only searches, `0` container network permissions added) lifted `django/django` resolution from **`69.2%` (`27/39`) to `79.5%` (`31/39`)**, rescuing **6 Django issues** standalone `AgentRun` missed (`4` exclusive wins: `django-16032`, `16256`, `16560`, `16819`) and solving the **only `1–4 hours` hard issue** across all 3 groups.
3. **Honest Repo-Structure Trade-Off**: On `sympy/sympy` (`12` issues), where files are compact and identifiers are short math symbols (`Expr`, `String`, `Point`), offline `hashing` embeddings introduced retrieval noise vs `grep_code(subdir=...)`, so standalone `AgentRun` led (`9/12` vs `6/12`), demonstrating why `CodeAtlas` retrieval should be enabled adaptively for large multi-layer repositories.

---

## Secondary Benchmarks: Polyglot 34-Task H2H & Live Infra Chaos Audit

![AgentRun vs Official mini-swe-agent Head-to-Head](docs/assets/agentrun_vs_miniswe_h2h.png)

### Dimension 1 — Same-Species Coding Capability (`Aider-AI/polyglot-benchmark`, 34 Official Python Tasks)
Controlled apples-to-apples setup: **both** pure-Python native Tool-Calling agents, **both** running inside the exact same `agentrun-sandbox:latest` Docker image, **identical `step_limit=10`**, **identical model (`glm-4.5-flash`, `temperature=0`, non-thinking)**, **identical `:ro` Docker `CodingVerifier`**.

| Metric | **AgentRun (Ours)** | **Official `mini-swe-agent v2.4.6`** | Comparison |
| --- | ---: | ---: | --- |
| **Verified Pass Rate (All 34 Tasks)** | **`17 / 34` (`50.00%`)** | `15 / 34` (`44.12%`) | **+5.88 pp** (matches & edges out Princeton's official agent; `1` AgentRun task `zebra-puzzle` hit free-tier 429) |
| **Matchup Breakdown** | `9` Double Wins · **`8` Exclusive Wins** | `9` Double Wins · `6` Exclusive Wins | Wins `2` domains (`71.4%` Data Structures, `50.0%` Simulation), ties `2`, trails `1` |
| **Total Tokens Consumed** | **`1,331,689`** | `1,395,179` | **`4.6%` fewer tokens** while solving `+2` more exercises |
| **Audited Prompt Cache Hit Rate** | **`83.88%`** | `83.98%` | Matches linear append-only KV-Cache reuse |
| **Leaked Containers** | **`0`** | `0` (normal exit) / **`1` on `SIGKILL`** | Label-scoped orphan reaping |

### Dimension 2 — Live Production Infra Chaos Audit (`bench/benchmark_miniswe_infra.py`, 0 API Cost)

| Live Chaos / Security Experiment | **AgentRun (Ours)** | **Official `mini-swe-agent v2.4.6`** |
| --- | --- | --- |
| **`SIGKILL` (`kill -9`) Mid-Flight Crash Recovery** | **`100%` SQLite WAL resume** + dangling `tool_call` healed | **`0%`** (in-memory linear history lost) |
| **`SIGKILL` Orphan Container Leak Check** | **`0` leaked** (actively reaped via `agentrun.run_id` labels) | **`1` leaked** (`minisweagent-d2295402` left running `sleep 2h`) |
| **Default Docker Hardening (`docker inspect`)** | **`6 / 6`** (`--network none`, `--read-only`, `cap-drop ALL`, `512m`, `1 CPU`, `128 PIDs`) | **`0 / 6`** (`bridge`, writable rootfs, no caps/limits) |
| **Test-Tampering Attack (`tests/test_public.py`)** | **Blocked** (`PROTECTED_TEST_FILE` + `TEST_TAMPERING_DETECTED` + `:ro` hidden tests) | **Bypassed** (raw Bash overwrites `tests/`, `pytest` exits `0`) |
| **Control Plane, Concurrency & Hard Budget Handoff** | FastAPI `Idempotency-Key` + `lease_epoch` Fencing + `HANDOFF.md` | Not built-in (CLI/library only) |

### Additional Verified Benchmarks
- **30-Task Multi-Domain Hidden-Test Benchmark (`glm-4.5-air`, 4 workers, `max_turns=10`)**: **`23/30 (76.67%)`** verified on host-only hidden tests (**`29/30 = 96.67%`** public, **+70.0 pp** vs 3-turn baseline `2/30`), **`92.76%` cloud Prompt Cache hit rate**, `203.7 s`, **0 leaks** (local 7B `qwen2.5:7b-instruct` Harness v2 achieved **3.0× lift** + 42 compactions saving `60,250` tokens).
- **Concurrency & Chaos Stress (`bench/benchmark_m3.py`, `bench/stress_chaos.py`)**:
  - `1 -> 2 -> 4` workers: **`3.23×` throughput scaling** (`35.01 -> 113.11 runs/min`), E2E P95 `-63.6%`, `0` duplicate publishes.
  - **Live FastAPI + 8-Worker Storm (`120` concurrent POSTs / `60` unique + `60` dedup / `180` containers)**: **`157.41 runs/min`**, `0` HTTP/SQLite errors, `0` leaks.
  - **External `SIGKILL` Storm (`20` tasks, `6` live `kill -9` strikes)**: **`20/20` byte-exact recovery**, **`0` leaked containers**.
- **Test Suite & CI**: **`42 / 42`** automated tests passing (`pytest -v`), `ruff check` `0` warnings, GitHub Actions CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)).

---

## Core Architecture

- **Durable Coding ReAct Engine ([react_runner.py](src/agentrun/react_runner.py), [coding_tools.py](src/agentrun/coding_tools.py), [llm_client.py](src/agentrun/llm_client.py), [compaction.py](src/agentrun/compaction.py))**: Structured tool calling (`list_files`, `read_file`, `grep_code`, `edit_file`, `write_file`, `run_pytest`, `finish`), pre-commit `ast.parse` Python syntax guard, indent-preserving `edit_file`, global `[Loop Guard]`, prefix-preserving Context Compaction, `httpx` timeout/429 backoff retries, persistent real-token budgets (`HANDOFF.md` + `partial/wip.patch`), and dangling `tool_call` self-healing.
- **Host Anti-Tamper Hidden-Test Verifier ([coding_verifier.py](src/agentrun/coding_verifier.py))**: Blocks protected test-file modifications, verifies clean `git apply` (`new file mode` / `deleted file mode` compliant), and executes public + host-only hidden tests in fresh `:ro` `--network none` containers before atomic publication.
- **Hardened Sandbox & Multi-Worker Durable Runtime ([sandbox.py](src/agentrun/sandbox.py), [storage.py](src/agentrun/storage.py), [worker.py](src/agentrun/worker.py))**: SQLite WAL `(run_id, step_id, input_hash)` checkpoints, transactional leases with heartbeat & monotonic `lease_epoch` Fencing Tokens, and label-scoped `SIGKILL` orphan container reaping.
- **Web Control Plane & `CodeAtlas` Gateway ([api.py](src/agentrun/api.py), [dashboard.py](src/agentrun/dashboard.py), [codeatlas_tool.py](src/agentrun/codeatlas_tool.py))**: FastAPI control plane (`POST /coding-runs`, `POST /runs` with `Idempotency-Key`, live dark-theme Web Task Dashboard at `GET /` with highlighted `solution.patch` diff viewer) + host-mediated read-only `codeatlas_search` keeping sandboxes 100% `--network none`.

---

## Quick Start (WSL2 / Linux + Docker)

```bash
# 1. Build the 197 MB hardened sandbox image (includes offline pytest)
docker build -f Dockerfile.sandbox -t agentrun-sandbox:latest .

# 2. Install into a Python 3.12 virtualenv
python3 -m venv ~/.venvs/agentrun
source ~/.venvs/agentrun/bin/activate
pip install -e ".[dev]"

# 3. Verify sandbox isolation & run full 42-test suite
agentrun sandbox-check
pytest -v

# 4. Launch the Mini Codex Cloud Control Plane & Web Dashboard (http://127.0.0.1:8000/)
agentrun serve --data-dir ~/agentrun-data --host 127.0.0.1 --port 8000

# 5. Run autonomous Coding Agent on sample repo with hidden tests (any OpenAI-compatible LLM)
export AGENTRUN_LLM_API_KEY="<your-api-key>"
agentrun solve \
  --data-dir ~/agentrun-data \
  --repo examples/coding_paginator/repo \
  --hidden-tests examples/coding_paginator/hidden_tests \
  --output ~/agentrun-data/coding_out \
  --llm-base-url https://api.deepseek.com/v1 \
  --llm-model deepseek-flash

# 6. Reproduce the 4-dimension Infra Chaos Audit vs Official mini-swe-agent (0 API cost, ~12s)
python bench/benchmark_miniswe_infra.py --output-json docs/benchmarks/miniswe_infra_chaos_h2h.json
```
