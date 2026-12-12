# AgentRun

> Durable, sandboxed background Coding Agent runtime & execution infra (Mini Codex Cloud) — built from scratch without heavy orchestration frameworks (`Python 3.12` + `SQLite WAL` + `FastAPI` + `Docker`).

## Why AgentRun?

Unlike foreground interactive CLI agents, production background Coding Agents must execute untrusted code inside hardened sandboxes, survive abrupt `SIGKILL` crashes without corrupting LLM tool histories, enforce real token/call/time hard budgets, deduplicate concurrent retries, and verify generated patches against hidden tests before delivery.

**AgentRun** combines a **Claude Code-style Multi-Turn Coding Harness** with a **Production-Grade Durable Infra Runtime**:
- **Durable Multi-Turn Coding ReAct Engine ([react_runner.py](src/agentrun/react_runner.py), [llm_client.py](src/agentrun/llm_client.py), [compaction.py](src/agentrun/compaction.py))**: OpenAI-compatible multi-turn tool calling (`list_files`, `read_file`, `grep_code`, `edit_file`, `write_file`, `run_pytest`, `finish`), AST pre-commit Python syntax guard, indent-preserving edit fallback, global `[Loop Guard]` steering, prompt-cache-friendly **Context Compaction**, real `usage.total_tokens` persistent hard budgets (`partial/wip.patch` + `HANDOFF.md`), and **dangling `tool_call` self-healing** verified against strict HTTP 400 tool-pairing rules.
- **Host Anti-Tamper Hidden-Test Verifier ([coding_verifier.py](src/agentrun/coding_verifier.py), [verifier.py](src/agentrun/verifier.py))**: Rejects edits to protected test files (`TEST_TAMPERING_DETECTED`), applies extracted `solution.patch` cleanly via `git apply` onto a fresh repo snapshot, and executes both public and host-only hidden tests inside fresh `:ro` `--network none` Docker containers before atomic publication.
- **Hardened Docker Sandbox & `SIGKILL` Orphan Reaping ([sandbox.py](src/agentrun/sandbox.py))**: `--network none`, `--read-only` rootfs, `:ro` input mounts, `--cap-drop ALL`, CPU/memory/PIDs/timeout limits, OOM detection, fixed-byte UTF-8 truncation, and label-scoped `docker rm -f` orphan reaping on lease takeover.
- **SQLite WAL Checkpoints, Multi-Worker Leases & Fencing ([storage.py](src/agentrun/storage.py), [worker.py](src/agentrun/worker.py), [api.py](src/agentrun/api.py))**: `(run_id, step_id, input_hash)` checkpoints, `Idempotency-Key` deduplication, background lease heartbeats, expired-lease takeover, and monotonic `lease_epoch` **Fencing Tokens** preventing split-brain duplicate publishes.
- **Host-Mediated Read-Only `CodeAtlas` Gateway ([codeatlas_tool.py](src/agentrun/codeatlas_tool.py))**: Optional `codeatlas_search` adapter allowing Coding Agents to query an external CodeAtlas hybrid search service via the host while keeping Docker containers 100% `--network none`.

## Verified Benchmark Highlights

Measured on WSL2 Ubuntu 24.04 + native Docker Engine `29.10.2` (i7-13700H, 15.8 GB RAM, RTX 4060 8 GiB). Full methodology & raw JSON logs: [docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md](docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md) | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

![AgentRun vs Official Aider Polyglot Head-to-Head](docs/assets/aider_polyglot_head_to_head.png)

- **Head-to-Head vs Official `Aider 0.86.2` on `Aider-AI/polyglot-benchmark` (34 Official Python Exercises, identical `glm-4.5-flash` & `:ro` Docker verifier)**:
  - **Overall Verified Pass Rate**: **`AgentRun 14/34 (41.18%)`** vs **`Official Aider 5/34 (14.71%)`** (**`2.80×` / +26.47 pp**, sweeping **5/5 domains**; **`14/22 = 63.64%`** excluding 12 free-tier HTTP 429 interrupts).
  - **Matchup Breakdown**: `4` Double Wins | **`10` AgentRun Exclusive Wins** (`affine-cipher`, `book-store`, `food-chain`, `go-counting`, `grade-school`, `hangman`, `list-ops`, `poker`, `proverb`, `robot-name`) | `1` Aider Exclusive (`simple-linked-list`, hit 429 on AgentRun) | `19` Double Losses.
  - **Efficiency & Isolation**: Virtually identical total tokens (`846.0k` vs `847.3k`), **`84.62%` audited Prompt Cache hit rate**, faster average latency (`158.1 s` vs `163.2 s`) despite full `--network none` Docker isolation per test run, and **`0` leaked containers**.
- **30-Task Multi-Domain Coding Benchmark (150 runs, >1.80M real tokens, host-only hidden tests)**:
  - **Cloud `glm-4.5-air` (4 workers, non-thinking)**: Multi-turn ReAct (`max_turns=10`) achieved **`23/30` (`76.67%`) verified against hidden tests** (**`29/30 = 96.67%`** on public tests, **+70.0 pp** vs `max_turns=3` baseline `2/30 = 6.67%`), with **`92.76%` real cloud Prompt Cache hit rate** (`97.30%` on 3-turn pass), `203.7 s` wall time, and **0 leaked containers**.
  - **Local 7B `qwen2.5:7b-instruct` (Harness Ablation)**: `limited_3turns` `0/30` -> `Harness v1` `1/30` (`3.33%`) -> **`Harness v2` `3/30` (`10.0%`, 3.0× lift)**; Context Compaction fired **42 times** (**60,250 tokens saved**), **0 HTTP 400 errors**, **0 leaked containers**.
- **Concurrency Scaling (`1 -> 2 -> 4` workers, 12 tasks/level, 108 containers)**: Throughput scaled **3.23×** (`35.01 -> 63.03 -> 113.11 runs/min`), E2E P95 dropped **63.6%** (`17.35 s -> 6.31 s`), **0 duplicate publications**, **0 leaked containers**.
- **Large-Scale Stress & `SIGKILL` Chaos ([bench/stress_chaos.py](bench/stress_chaos.py))**:
  - **100,000-row CSV (`5.22 MB`)**: Verified end-to-end in **2.57 s** (`512m` cap) and **2.63 s** (`128m` cap), `0` leaks.
  - **Live FastAPI + 8-Worker Storm (`120` concurrent POSTs / `60` unique + `60` dedup / `180` containers)**: `0` HTTP/SQLite errors, `60/60` succeeded in `22.87 s` (**157.41 runs/min**), `0` duplicate publishes, `0` leaks.
  - **External `SIGKILL` Chaos (`20` tasks, `6` mid-flight `kill -9` strikes)**: `20/20` byte-exact recovery, orphan containers actively reaped via `agentrun.run_id` labels + monotonic `lease_epoch` fencing, **`0` leaked containers**.
- **Fault Recovery & Idempotency**: `4/4` real `os._exit(137)` kill points + mid-ReAct crash + triple-crash gauntlet achieved **100% recovery** and **0 dangling tool calls**; `16` concurrent identical submissions created exactly `1` `run_id`.
- **Test Suite & CI**: `40 / 40` automated tests passing (`pytest -v`), `ruff check` `0` warnings, GitHub Actions CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)).

## Quick Start (WSL2 / Linux + Docker)

```bash
# 1. Build the 197 MB hardened sandbox image (with offline pytest)
docker build -f Dockerfile.sandbox -t agentrun-sandbox:latest .

# 2. Install into a Python 3.12 virtualenv
python3 -m venv ~/.venvs/agentrun
source ~/.venvs/agentrun/bin/activate
pip install -e ".[dev]"

# 3. Verify sandbox isolation & run full 40-test suite
agentrun sandbox-check
pytest -v

# 4. Run autonomous multi-turn Coding Agent on sample repo with hidden tests
agentrun solve \
  --data-dir ~/agentrun-data \
  --repo examples/coding_paginator/repo \
  --hidden-tests examples/coding_paginator/hidden_tests \
  --output ~/agentrun-data/coding_out \
  --llm-base-url http://127.0.0.1:11434/v1 \
  --llm-model qwen2.5:7b-instruct

# 5. Run one-click durable pipeline + crash-recovery + multi-worker demo
bash scripts/demo.sh
```

### Start Control Plane API + Background Workers

```bash
# Terminal 1: FastAPI control plane (POST /runs with Idempotency-Key, GET /runs/{id}, artifacts)
agentrun serve --data-dir ~/agentrun-data --host 127.0.0.1 --port 8000

# Terminal 2..N: Multi-worker lease consumers
agentrun worker --data-dir ~/agentrun-data --mode replay --plan examples/orders_replay_plan.json
```

### Real LLM Mode (Ollama / OpenAI-Compatible)

```bash
export AGENTRUN_LLM_BASE_URL="http://127.0.0.1:11434/v1"
export AGENTRUN_LLM_MODEL="qwen2.5:7b-instruct"
export AGENTRUN_LLM_API_KEY="ollama"

agentrun run \
  --data-dir ~/agentrun-data \
  --input examples/orders_sample.csv \
  --output ~/agentrun-data/llm_out \
  --mode llm
```
