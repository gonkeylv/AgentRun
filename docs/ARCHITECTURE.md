# AgentRun Architecture

AgentRun is a lightweight, framework-free durable execution runtime and container sandbox for unattended background agent workloads.

## 1. System Overview

```mermaid
flowchart LR
    Client["Client / CLI / HTTP API"] -->|"POST /runs (Idempotency-Key)"| API["FastAPI Control Plane"]
    API -->|"BEGIN IMMEDIATE + UNIQUE(request_key)"| DB[("SQLite WAL Store\nruns / steps / events / artifacts / budgets")]
    DB -->|"claim_next_run() + Lease Heartbeat"| W1["Worker Process 1"]
    DB -->|"claim_next_run() + Lease Heartbeat"| W2["Worker Process N"]

    subgraph WorkerLoop["DurableRunner Execution Loop"]
        direction TB
        Heal["1. Load Transcript &\nHeal Dangling tool_call"] --> Plan["2. Reuse Persisted Plan\nor Call Planner"]
        Plan --> Ckpt["3. Step Checkpoint Lookup\n(run_id, step_id, input_hash)"]
        Ckpt -->|"Hit + SHA-256 intact"| Skip["Skip Step (0 containers)"]
        Ckpt -->|"Miss"| Budget["4. Atomic Pre-Debit Budget\n(calls / tokens / deadline)"]
        Budget -->|"Exceeded"| Handoff["Stop-Loss:\nPublish partial/ + HANDOFF.md"]
        Budget -->|"Allowed"| Tool["5. Host Allowlist & Schema Check\n(Never-Throw)"]
        Tool --> Sandbox["6. Hardened Docker Sandbox\n(:ro input, --network none, --read-only,\nCPU/MEM/PIDs/Timeout, docker rm -f)"]
        Sandbox --> Stage["7. Atomic Step Staging -> work_dir\n& Commit Step in SQLite"]
        Stage --> Verify["8. Host-Side Independent Verifier\n(Anti-Tamper Ground-Truth Check)"]
        Verify --> Publish["9. Atomic Directory Publish\n(tmp -> os.replace -> output_dir)"]
    end

    W1 --> WorkerLoop
```

## 2. Crash Recovery & Dangling Tool-Call Self-Healing

```mermaid
sequenceDiagram
    participant W1 as Worker 1 (Crashes)
    participant DB as SQLite WAL
    participant FS as Persistent Workspace
    participant W2 as Worker 2 (Resumes)

    W1->>DB: claim_next_run (lease=15s)
    W1->>DB: step_1_inspect -> commit SUCCEEDED
    W1->>FS: atomic stage checks.json
    W1->>DB: begin_step_attempt(step_2, tool_call_recorded)
    Note over W1: Abrupt crash (SIGKILL / os._exit(137))<br/>No tool_result written; lease expires

    W2->>DB: claim_next_run (lease_reclaimed)
    W2->>DB: load_transcript() -> dangling call_step_2
    W2->>DB: append tool_call_healed (INTERRUPTED_TOOL_CALL)
    W2->>DB: check step_1 checkpoint -> HIT (skip!)
    W2->>FS: execute step_2 (__attempt2) -> atomic stage report.json
    W2->>DB: commit step_2 SUCCEEDED
    W2->>FS: execute step_3 -> verify on host -> atomic publish
    W2->>DB: mark run SUCCEEDED & release lease
```

## 3. Security & Isolation Boundaries

| Control Layer | Mechanism | Verified Failure Behavior |
| --- | --- | --- |
| Host Tool Allowlist | Strict tool registry + Pydantic argument schema + basename validation | Disallowed tools (`TOOL_NOT_ALLOWED`) and path traversal (`INVALID_ARGUMENTS`) rejected before launching any container |
| Single-File Read-Only Input | Host copies only target input file into isolated stage mounted `:ro` | Container write to `/workspace/input` fails with read-only filesystem error; host file unchanged |
| Immutable Container RootFS | `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges:true`, non-root UID | Container writes outside `/workspace/work` and bounded `/tmp` tmpfs fail |
| Network Isolation | `--network none` | External TCP/DNS connections immediately fail (`Network is unreachable`) |
| Compute & Memory Caps | `--cpus`, `--memory`, `--memory-swap=<mem>`, `--pids-limit`, subprocess timeout | OOM (`SANDBOX_OOM`), timeout (`SANDBOX_TIMEOUT`), and thread storms terminated; `finally` enforces `docker rm -f` (`0` leaked containers) |
| Anti-Tamper Verification | Host `ArtifactVerifier` independently recomputes ground truth from original CSV | Fabricated metrics are rejected before publication; destination directory remains untouched |

## 4. Production Evolution Path

Storage (`RunStore`) and sandbox (`SandboxExecutor`) are decoupled behind abstract interfaces:
- **Queue & State**: `SQLiteStore (WAL + BEGIN IMMEDIATE)` -> `PostgreSQL (SELECT ... FOR UPDATE SKIP LOCKED)` or `Temporal` for multi-node HA.
- **Isolation Sandbox**: `DockerSandbox` -> `Kubernetes Jobs`, `gVisor`, `Firecracker microVMs`, or `E2B`.
- **Artifact Store**: Local POSIX atomic `os.replace` -> S3/GCS content-addressed object upload with manifest commit.
