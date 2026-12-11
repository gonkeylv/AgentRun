# AgentRun

> Durable, sandboxed background execution runtime for autonomous agents — built without heavy orchestration frameworks (`Python 3.12` + `SQLite WAL` + `FastAPI` + `Docker`).

## Why AgentRun?

Unlike interactive foreground coding agents, production background agents must survive worker crashes, enforce strict untrusted-code isolation, deduplicate retries, and stop cleanly when call/token/time budgets expire.

**AgentRun** implements a complete, fault-injectable execution runtime from scratch:
- **Hardened Docker Sandbox ([sandbox.py](src/agentrun/sandbox.py))**: `--network none`, `--read-only` rootfs, single-file `:ro` input mount, `--cap-drop ALL`, CPU/memory/PIDs/timeout limits, OOM detection, fixed-byte UTF-8 output truncation, and guaranteed `docker rm -f` cleanup.
- **Host Allowlist & Anti-Tamper Verification ([tools.py](src/agentrun/tools.py), [verifier.py](src/agentrun/verifier.py))**: Host-side Pydantic argument & path-traversal checks with Never-Throw structured error wrapping; independent host-side ground-truth verification before atomic publication (`tmp -> os.replace`).
- **Durable Checkpoints & Dangling Tool-Call Self-Healing ([storage.py](src/agentrun/storage.py), [runner.py](src/agentrun/runner.py), [transcript.py](src/agentrun/transcript.py))**: SQLite WAL persistence (`runs`, `steps`, `events`, `artifacts`, `budgets`) keyed by `(run_id, step_id, input_hash)`, crash recovery without re-executing committed steps, and automatic healing of dangling `tool_call` entries (`INTERRUPTED_TOOL_CALL`).
- **Multi-Worker Lease Scheduling & Persistent Hard Budgets ([worker.py](src/agentrun/worker.py))**: SQLite transactional lease claiming (`BEGIN IMMEDIATE`), background lease heartbeat renewal, expired-lease takeover by healthy workers, and persistent atomic budget pre-debit (`max_calls`, `max_tokens`, `deadline`) with `partial/` + `HANDOFF.md` stop-loss preservation.
- **Control-Plane API & Dual Planners ([api.py](src/agentrun/api.py), [planner.py](src/agentrun/planner.py))**: FastAPI endpoints with `Idempotency-Key` deduplication; deterministic `ReplayPlanner` for zero-cost testing/benchmarks and `OpenAICompatPlanner` for real LLMs (Ollama / OpenAI-compatible APIs via env vars).

## Verified Benchmark Highlights

Measured on WSL2 Ubuntu 24.04 + native Docker Engine `29.10.2` (i7-13700H, 15.8 GB RAM; 3-step CSV pipeline in hardened containers). Full methodology & data: [docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md](docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md) | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

- **Concurrency Scaling (`1 -> 2 -> 4` workers, 12 tasks/level, 108 containers)**: Throughput scaled **3.23×** (`35.01 -> 63.03 -> 113.11 runs/min`), E2E P95 dropped **63.6%** (`17.35 s -> 6.31 s`), **0 duplicate publications**, **0 leaked containers**.
- **Fault Recovery (4 real `os._exit(137)` kill points + expired-lease takeover)**: **100% recovery rate**, **100% byte-for-byte identical artifacts** vs no-fault baseline, **0 dangling tool calls** after self-healing, **0 duplicate executions** of committed steps.
- **Idempotency & Budgets**: `16` concurrent submissions with identical `request_key` -> `1` `run_id`; persistent `max_calls` / `max_tokens` / `deadline` enforcement survives process restarts without resetting counters.
- **Test Suite**: `24 / 24` automated tests passing (`pytest -v`), `ruff check` `0` warnings.

## Quick Start (WSL2 / Linux + Docker)

```bash
# 1. Build the 177 MB sandbox image
docker build -f Dockerfile.sandbox -t agentrun-sandbox:latest .

# 2. Install into a Python 3.12 virtualenv
python3 -m venv ~/.venvs/agentrun
source ~/.venvs/agentrun/bin/activate
pip install -e ".[dev]"

# 3. Verify sandbox isolation & run full test suite
agentrun sandbox-check
pytest -v

# 4. Run one-click end-to-end + crash-recovery + multi-worker demo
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
