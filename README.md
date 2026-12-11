# AgentRun

> Durable, sandboxed background execution runtime for autonomous agents.

## Overview

AgentRun is a lightweight, zero-framework background execution runtime built with Python 3.12, SQLite (WAL), FastAPI, and Docker isolation.

### Implemented (M0 + M1)
- **Hardened Docker Sandbox (`src/agentrun/sandbox.py`)**: `--network none`, `--read-only` rootfs, `:ro` single-file input mount, CPU/memory/PIDs caps, timeout enforcement, OOM detection, and guaranteed `docker rm -f` cleanup.
- **Host Allowlist & Never-Throw Tools (`src/agentrun/tools.py`)**: Pydantic schema & path-traversal validation before container launch; deterministic UTF-8 byte truncation; structured error codes (`TOOL_NOT_ALLOWED`, `INVALID_ARGUMENTS`, `SANDBOX_TIMEOUT`, `SANDBOX_OOM`, `SANDBOX_NONZERO_EXIT`).
- **Host-Side Tamper-Resistant Verifier (`src/agentrun/verifier.py`)**: Independently recomputes CSV data quality checks and grouped metrics on the host before allowing atomic artifact publication.
- **Planners (`src/agentrun/planner.py`)**: Deterministic `ReplayPlanner` (zero cost, reproducible tests) and `OpenAICompatPlanner` (Ollama / OpenAI-compatible APIs via env vars).
- **Append-Only Transcript (`src/agentrun/transcript.py`)**: Prefix-immutable event transcript with dangling `tool_call` self-healing.

## Quick Start (WSL2 Ubuntu + Native Docker)

```bash
docker build -f Dockerfile.sandbox -t agentrun-sandbox:latest .
python3 -m venv ~/.venvs/agentrun
source ~/.venvs/agentrun/bin/activate
pip install -e ".[dev]"

agentrun sandbox-check
agentrun run --input examples/orders_sample.csv --output ~/agentrun-data/demo_replay --mode replay --plan examples/orders_replay_plan.json
pytest -v
```
