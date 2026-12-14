# AgentRun Architecture

AgentRun is a lightweight, zero-middleware **Background Coding Agent Runtime (Mini Codex Cloud)** built in pure Python (`Python 3.12` + `SQLite WAL` + `FastAPI` + `Docker`). It separates concerns cleanly into two cooperating layers:
1. **Coding Agent Harness** (`react_runner.py`, `coding_tools.py`, `llm_client.py`, `compaction.py`, `codeatlas_tool.py`) — structured tool calling, pre-commit Python AST guarding, prefix-preserving KV-Cache reuse (`94.2%–94.5%`), DeepSeek thinking-mode `reasoning_content` persistence, and host-mediated hybrid code retrieval.
2. **Durable Execution Infra** (`storage.py`, `worker.py`, `sandbox.py`, `coding_verifier.py`, `api.py`, `dashboard.py`) — SQLite WAL crash recovery, transactional multi-worker leases with monotonic `lease_epoch` Fencing Tokens, 6/6 hardened `--network none` Docker sandboxes, label-scoped orphan container reaping, and host-side anti-tamper hidden-test verification.

---

## 1. System Overview (Harness + Infra + `CodeAtlas` Gateway)

```mermaid
flowchart LR
    Client["Client / CI / Web Dashboard (GET /)"] -->|"POST /coding-runs (Idempotency-Key)"| API["FastAPI Control Plane"]
    API -->|"BEGIN IMMEDIATE + UNIQUE(request_key)"| DB[("SQLite WAL Store\nruns / steps / events / artifacts / budgets")]
    DB -->|"claim_next_run() + Lease Heartbeat + lease_epoch"| W1["Worker Process 1..N"]

    subgraph Loop["CodingReActRunner Durable Loop"]
        direction TB
        Heal["1. Replay SQLite WAL &\nHeal Dangling tool_call"] --> Reap["2. Reap Orphan Containers\n(label: agentrun.run_id)"]
        Reap --> Compact["3. Prefix-Preserving Compaction\n(Immutable System + Goal Prefix)"]
        Compact --> LLM["4. Tool-Calling LLM\n(DeepSeek reasoning_content + Retries)"]
        LLM --> Budget["5. Persistent Budget Check\n(calls / tokens / deadline)"]
        Budget -->|"Exceeded"| Handoff["Stop-Loss:\npartial/wip.patch + HANDOFF.md"]
        Budget -->|"Allowed"| Dispatch["6. Allowlist & Path-Jail Dispatch\n(AST Guard · Protected Tests · Loop Guard)"]
        Dispatch -->|"codeatlas_search (Host-Only)"| CA["CodeAtlas v0.21 Server\n(Read-Only POST /search)"]
        Dispatch -->|"run_pytest / Django runtests.py"| Sandbox["Hardened Docker Sandbox\n(--network none, --read-only, cap-drop ALL,\nCPU/MEM/PIDs/Timeout)"]
        Dispatch -->|"finish"| Verify["7. Host Anti-Tamper CodingVerifier\n(git apply + :ro Hidden Tests)"]
        Verify -->|"Passed + Fencing Check"| Publish["8. Atomic Directory Publish\n(tmp -> os.replace -> output_dir)"]
    end

    W1 --> Loop
```

---

## 2. Crash Recovery, Dangling Tool-Call Self-Healing & Fencing

```mermaid
sequenceDiagram
    participant W1 as Worker 1 (Crashes / Stalls)
    participant DB as SQLite WAL
    participant Docker as Docker Engine
    participant W2 as Worker 2 (Resumes)

    W1->>DB: claim_next_run (lease=30s, lease_epoch=1)
    W1->>DB: turn_1..turn_4 -> llm_turn_recorded + tool_result_recorded
    W1->>DB: turn_5 -> llm_turn_recorded (assistant emitted edit_file/run_pytest)
    W1->>Docker: docker run --label agentrun.run_id=... (active container)
    Note over W1: Abrupt SIGKILL (kill -9)<br/>No tool_result written; container orphaned; lease expires

    W2->>DB: claim_next_run (lease_reclaimed, lease_epoch=2)
    W2->>Docker: cleanup_run_containers(run_id) -> reaps orphan (0 leaks)
    W2->>DB: _reconstruct_and_heal_messages() -> detects dangling tool_call
    W2->>DB: append coding_tool_call_healed (INTERRUPTED_TOOL_CALL)
    W2->>DB: continue turn_6..finish (preserving reasoning_content & KV-Cache prefix)
    W2->>DB: verify_lease(worker=W2, lease_epoch=2) -> OK -> atomic publish
    Note over W1: If stale W1 wakes up with lease_epoch=1:<br/>verify_lease() fails -> LeaseLostError (0 duplicate publishes)
```

---

## 3. Security & Isolation Boundaries

| Control Layer | Mechanism | Verified Failure Behavior |
| --- | --- | --- |
| **Host Tool Allowlist & Path Jail** | Strict Pydantic schemas + `resolve_repo_path` jail blocking `..`, absolute paths, `.git`, and symlink escapes | Disallowed tools (`TOOL_NOT_ALLOWED`) and escape paths (`PATH_VIOLATION`) rejected before touching filesystem or containers |
| **Pre-Commit AST Syntax Guard** | `ast.parse` validation in `edit_file` / `write_file` prior to atomic `os.replace` | Broken Python syntax (`SYNTAX_ERROR`) rejected atomically; target source file remains untouched |
| **Protected Test Files** | `protect_tests=True` blocks editing pre-existing test files at tool layer (`PROTECTED_TEST_FILE`) and verifier layer (`TEST_TAMPERING_DETECTED`) | Eliminated test-patch collisions (`0/51` on SWE-bench vs `26/51` on unprotected baseline) |
| **Zero-Network Sandbox (`--network none`)** | Containers run with `--network none`; `CodeAtlas` runs strictly on host via read-only `CodeAtlasGatewayTool` | External TCP/DNS connections immediately fail (`Network is unreachable`) while host retrieval remains available |
| **Immutable RootFS & Resource Caps** | `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges:true`, non-root UID, `--cpus`, `--memory`, `--pids-limit`, timeout | OOM (`SANDBOX_OOM`), timeout (`SANDBOX_TIMEOUT`), and fork/thread storms terminated; `finally` + label reaper guarantee `0` leaked containers |
| **Host-Side Hidden-Test Verification** | Clean snapshot copy (`symlinks=True`) + binary-safe `extract_unified_patch` + `git apply` + `:ro` hidden tests in fresh container | Hardcoded cheats passing public tests are caught and blocked before atomic publication |

---

## 4. Production Evolution Path

Storage (`RunStore`) and sandbox (`SandboxExecutor`) are decoupled behind clean interfaces so single-node deployments can scale horizontally without rewriting the ReAct engine:
- **Queue & State**: `SQLiteStore (WAL + BEGIN IMMEDIATE)` -> `PostgreSQL (SELECT ... FOR UPDATE SKIP LOCKED)` or `Temporal` for multi-node HA.
- **Isolation Sandbox**: `DockerSandbox` -> `Kubernetes Jobs`, `gVisor`, `Firecracker microVMs`, or `E2B`.
- **Code Retrieval**: Local `CodeAtlas v0.21` (`hashing` / `ollama` embeddings) -> shared multi-repo CodeAtlas cluster over mTLS.
- **Artifact Store**: Local POSIX atomic `os.replace` -> S3/GCS content-addressed object upload with manifest commit.
