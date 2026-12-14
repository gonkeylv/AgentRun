# AgentRun Reliability & Concurrency Benchmark Report

> All numbers below are directly measured on this machine from reproducible scripts in `bench/` and automated tests in `tests/`. No values are extrapolated or fabricated.

## 1. Test Environment & Workload Scope

- **Date**: 2026-12-11
- **Host Hardware**: Intel Core i7-13700H (14C/20T), 15.8 GB RAM, NVIDIA RTX 4060 Laptop (8 GiB VRAM)
- **Runtime OS**: WSL2 Ubuntu 24.04.2 LTS (`Linux 5.15.167.4-microsoft-standard-WSL2`, ext4 on `D:\WSL\Ubuntu\ext4.vhdx`, `0 MB` C-drive Docker footprint)
- **Container Engine**: Docker Engine `29.10.2` (native `docker-ce` inside WSL2)
- **Python**: `3.12.3`
- **Sandbox Image & Limits**: `agentrun-sandbox:latest` (`177 MB` disk usage, `python:3.12-slim`, non-root user), `--network none`, `--read-only`, `--cap-drop ALL`, `--cpus=1.0`, `--memory=512m`, `--pids-limit=128`
- **Benchmark Workload**: 3-step deterministic CSV analysis pipeline (`inspect_csv` -> `analyze_csv` -> `generate_summary`) on `examples/orders_sample.csv` (20 rows, 2 duplicate IDs, 1 missing region, 1 missing amount, 1 negative amount, 2 high-value outliers), with host-side independent verification and atomic publication (`ReplayPlanner` for deterministic benchmarks; Ollama `qwen2.5:7b-instruct` separately verified end-to-end).

---

## 2. Multi-Worker Concurrency Scaling (`bench/benchmark_m3.py`)

Each concurrency level executes **12 queued tasks** (`36` container steps per level; **36 runs / 108 isolated containers** across levels `1 / 2 / 4`) consumed by independent OS worker processes using SQLite WAL transactional leases (`docs/benchmarks/m3_concurrency_results.json`).

| Concurrency (Workers) | Tasks Succeeded | Wall Time (s) | Throughput (runs/min) | Throughput (steps/min) | Speedup | Queue Wait P50 / P95 (ms) | E2E Latency P50 / P95 (ms) | Duplicate Publications | Leaked Containers | Worker Task Split |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **1** | 12 / 12 | 20.57 | 35.01 | 105.03 | 1.00× | 7,174.7 / 15,620.0 | 7,361.6 / 17,351.5 | **0** | **0** | `12` |
| **2** | 12 / 12 | 11.42 | 63.03 | 189.08 | **1.80×** | 4,075.5 / 9,716.3 | 5,975.6 / 11,383.1 | **0** | **0** | `6 / 6` |
| **4** | 12 / 12 | 6.37 | 113.11 | 339.32 | **3.23×** | 2,326.7 / 4,425.7 | 4,295.6 / 6,313.3 | **0** | **0** | `3 / 3 / 3 / 3` |

**Key observations**:
- Scaling from `1` to `4` worker processes increased throughput by **3.23×** (`35.01 -> 113.11 runs/min`, `105.03 -> 339.32 steps/min`) and reduced end-to-end P95 latency by **63.6%** (`17,351.5 ms -> 6,313.3 ms`).
- Queue claiming via SQLite WAL `BEGIN IMMEDIATE` achieved exact load balance (`6/6` at `c=2`, `3/3/3/3` at `c=4`) with **0 duplicate publications** and **0 leaked containers**.

---

## 3. Fault Injection & Crash Recovery Matrix (`bench/benchmark_reliability.py`)

Each scenario kills a real child Worker subprocess abruptly via `os._exit(137)` (no `finally` blocks executed), then launches a fresh Worker subprocess to recover from SQLite WAL + persistent workspace (`docs/benchmarks/m4_reliability_results.json`).

| Fault Injection Point | Target Step | Crash Exit | Recovered | Byte-Exact Match vs Baseline | Dangling Calls After Recovery | Healed Calls | Checkpoint Skips | Step Attempts (`s1 / s2 / s3`) | Leaked Containers |
| --- | --- | ---: | :---: | :---: | ---: | ---: | ---: | --- | ---: |
| `after_tool_call_before_tool_result` | `step_2_analyze` | `137` | **PASS** | **100%** | `0` | `1` | `1` (`s1`) | `1 / 2 / 1` | `0` |
| `after_step_artifact_staged_before_commit` | `step_2_analyze` | `137` | **PASS** | **100%** | `0` | `0` | `1` (`s1`) | `1 / 2 / 1` | `0` |
| `after_step_commit_before_next_step` | `step_1_inspect` | `137` | **PASS** | **100%** | `0` | `0` | `1` (`s1`) | `1 / 1 / 1` | `0` |
| `after_final_publish_before_run_commit` | *(run final)* | `137` | **PASS** | **100%** | `0` | `0` | `3` (`s1,s2,s3`) | `1 / 1 / 1` | `0` |

Additional automated reliability & safety verifications (`pytest -v`: **24 / 24 passed**, `ruff`: **0 warnings**):
- **Concurrent Idempotency** (`bench/benchmark_reliability.py`): `16` concurrent threads submitting identical `request_key` -> **`1` distinct `run_id`**, `1` created, `15` deduplicated.
- **Expired-Lease Worker Takeover** (`tests/test_m3_workers_and_budgets.py`): Worker 1 (`lease=2s`) killed with `os._exit(137)` after committing Step 1 -> Worker 2 detects lease expiry, records `lease_reclaimed`, skips Step 1 (`attempt_count=1`), completes Steps 2 & 3 with `0` container leaks.
- **Persistent Hard Budgets** (`tests/test_m3_workers_and_budgets.py`):
  - `max_calls=2` persisted across `os._exit(137)` restart -> `used_calls` continues from `1 -> 2`, triggers `BUDGET_EXCEEDED` before Step 3, preserves `partial/checks.json`, `partial/report.json`, and `HANDOFF.md`.
  - `max_tokens=150` (`100`/step) triggers `MAX_TOKENS_EXCEEDED` before Step 2 and preserves `partial/checks.json` + `HANDOFF.md`.
  - `deadline_seconds=2.5` caps running container timeout, kills 30s sleep container, marks `DEADLINE_EXCEEDED`, `0` leaked containers.
- **Sandbox Security Boundaries** (`tests/test_sandbox_security.py`): Verified `:ro` input protection, `--read-only` rootfs protection, `--network none` block, timeout forced kill, `64m` OOM kill (`SANDBOX_OOM`), and `--pids-limit=24` thread-storm block — all with `0` leaked containers.
- **Real LLM End-to-End** (Ollama `qwen2.5:7b-instruct`): Autonomously planned 3-step workflow, executed in Docker sandboxes, passed host-side independent verification (`verified: true`, `50.02 s` including cold model load).

---

## 4. Large-Scale Stress & `SIGKILL` Chaos Testing (`bench/stress_chaos.py`)

To validate production-grade reliability beyond small functional tests, we ran a 4-part heavy stress and chaos suite (`docs/benchmarks/m4_stress_chaos_results.json`):

| Stress / Chaos Scenario | Scale & Workload | Measured Result | Verification & Leaks |
| --- | --- | --- | --- |
| **1. Large Dataset (100k-row CSV)** | `100,000` rows (`5.22 MB`, duplicates/missing/outliers) under `512m` and tight `128m` container caps | `512m`: **2.57 s** (`730/677/523 ms` per step)<br>`128m`: **2.63 s** (`765/733/507 ms` per step) | `verified: true` on both; `0` leaked containers |
| **2. Live FastAPI + 8-Worker Storm** | Real `uvicorn` server, `120` concurrent HTTP POSTs (`60` unique + `60` duplicate `Idempotency-Key`s) racing with `8` OS Worker processes (`180` Docker containers) | `120` POSTs in `1.60 s` (`60×201`, `60×200`, `0` HTTP errors); `60/60` succeeded in `22.87 s` (**157.41 runs/min**, ~`472` steps/min), balanced `8/8/8/8/7/7/7/7` | `0` SQLite lock failures, `0` duplicate pubs, `0` leaked containers |
| **3. Triple-Crash Same-Run Gauntlet** | Same `run_id` killed `3` consecutive times (`os._exit(137)`) at `tool_call`, `staged`, and `post-publish` | Recovered to `SUCCEEDED` on 4th process (`step_attempts: 2/2/1`) | `100%` byte-exact match, `0` dangling calls, `0` leaks |
| **4. External `SIGKILL` Chaos Storm** | `20` tasks (`5,000` rows each), `4` workers, `6` random external `kill -9` strikes mid-execution + replacement workers | `20/20` succeeded in `15.72 s` (`4` leases reclaimed, `3` dangling calls healed, `2` orphan containers actively reaped) | `20/20` byte-exact match, `0` duplicate pubs, **`0` leaked containers** |

### Real Bug Exposed & Fixed During Chaos Testing
- **Initial Chaos Run (Before Fix)**: External `SIGKILL` (`kill -9`) terminated Worker processes while `docker run` was active, bypassing Python `finally:` cleanup and leaving **5 orphan containers** behind across 6 strikes.
- **Hardening Fix**:
  1. Implemented label-scoped orphan reaping (`DockerSandbox.cleanup_run_containers(run_id)`) invoked automatically when a rescuing worker reclaims/starts a run (`orphan_containers_reaped` event) and on clean exit.
  2. Added a monotonic `lease_epoch` **Fencing Token** (`SQLiteStore.verify_lease`) checked immediately before step commit and before atomic final publication (plus transient `database is locked` backoff retries), preventing split-brain stale workers from double-publishing.
- **Re-Run Result (After Fix)**: `26 / 26` automated tests passing (including dedicated `SIGKILL` mid-container orphan-reap and stale-worker fencing regression tests), and **`4 / 4` stress & chaos suites passed with `0` leaked containers**.

---

## 5. 30-Task Multi-Domain Coding Agent Benchmark & Harness Ablation (`bench/benchmark_coding.py`)

To evaluate `CodingReActRunner` on real multi-turn autonomous bug-fixing (with host-only hidden tests mounted `:ro` inside fresh `--network none` verification containers), we built a **30-task Python engineering benchmark** (`bench/coding_tasks.py`) spanning **6 domains × 5 tasks**:
- Caching & Data Structures (`t01..t05`)
- Rate Limiting, Scheduling & Reliability (`t06..t10`)
- Parsers, Serialization & Config (`t11..t15`)
- Pagination, Ledger & Business Logic (`t16..t20`)
- Graphs, Workflows & Dependencies (`t21..t25`)
- Security, Routing & State Machines (`t26..t30`)

All 30 tasks are verified to fail their public test suites prior to fixing (`tests/test_step3_benchmark_and_codeatlas.py`). We evaluated both a local **7B quantized model** (`qwen2.5:7b-instruct` on RTX 4060 8 GiB VRAM) and a cloud **GLM model** (`glm-4.5-air`, non-thinking mode, 4 concurrent workers) across **150 total full Coding Agent runs** (`> 1.80M` real tokens processed):

| Model & Configuration (Same 30 Tasks, Host-Only Hidden Tests) | Public Passed | Hidden Verified Passed | Pass Rate | Avg Turns (Passed) | Real Prompt Cache Hit | Total Tokens | Compactions / Tokens Saved | Wall Time (s) | Leaked Containers |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `qwen2.5:7b-instruct` (Local 7B) · Harness v1 (`max_turns=3`) | — | `0 / 30` | `0.00%` | — | — | `95,386` | `0 / 0` | `113.27` | **0** |
| `qwen2.5:7b-instruct` (Local 7B) · Harness v1 (`max_turns=10`) | — | `1 / 30` | `3.33%` | `6.00` | — | `463,510` | `10 / 16,375` | `505.25` | **0** |
| `qwen2.5:7b-instruct` (Local 7B) · Harness v2 (`max_turns=10`) | — | `3 / 30` | `10.00%` (**3.0× vs v1**) | `6.00` | — | `500,149` | `32 / 43,875` | `684.99` | **0** |
| `glm-4.5-air` (Cloud) · Limited (`max_turns=3`, 4 workers) | — | `2 / 30` | `6.67%` | `3.00` | **`97.30%`** | `153,153` | `0 / 0` | `44.85` | **0** |
| **`glm-4.5-air` (Cloud) · Full ReAct (`max_turns=10`, 4 workers)** | **`29 / 30` (`96.67%`)** | **`23 / 30`** | **`76.67%`** (**+70.0 pp vs 3-turn**) | **`6.91`** | **`92.76%`** | `592,844` | `0 / 0` (`threshold=8000`) | **`203.70`** | **0** |

**Domain Breakdown (`glm-4.5-air`, `max_turns=10`, `docs/benchmarks/coding_30tasks_glm45air.json`)**:
- `caching`: **5 / 5** (`100%`)
- `reliability`: **5 / 5** (`100%`)
- `business`: **5 / 5** (`100%`)
- `graphs`: **4 / 5** (`80%`)
- `security`: **3 / 5** (`60%`)
- `parsers`: **1 / 5** (`20%` — 3 of 4 failures passed all public tests and were caught specifically by host-only hidden boundary assertions)

**Key empirical takeaways**:
1. **Multi-Turn ReAct Self-Repair Lift (`+70.0 pp`)**: On the exact same `glm-4.5-air` model and 30 tasks, expanding from `max_turns=3` (`2/30 = 6.67%`) to full multi-turn ReAct with test-error feedback (`max_turns=10`) increased verified hidden-test pass rate to **`23/30 (76.67%)`** (`29/30 = 96.67%` on public tests).
2. **Real Cloud KV-Cache Hit Rate (`92.76%`–`97.30%`)**: Because AgentRun keeps `system` + initial `user` repository snapshot immutable and appends tool results strictly in order, cloud provider `prompt_tokens_details.cached_tokens` achieved **`92.76%`** hit rate across the full 30-task 10-turn run (`592,844` total tokens).
3. **Anti-Cheat Hidden Test Gate Effectiveness**: Out of 29 patches that passed public tests on `glm-4.5-air`, **6 partial/edge-case misses** (`t11`, `t12`, `t13`, `t21`, `t26`, `t28`) were caught and blocked from publication by the isolated `:ro` host-only hidden test suite.
4. **Harness Engineering Impact on Local 7B (`3.0×` lift) & Zero Leaks**: On local `qwen2.5:7b-instruct`, adding `ast.parse` pre-commit syntax guarding, indent-preserving `edit_file`, post-edit previews, and global `[Loop Guard]` tripled pass rate (`3.33% -> 10.00%`) while Context Compaction fired 42 times across 90 runs (saving `60,250` tokens). Across all **150 Coding Agent runs (`> 1.80M` tokens)**, there were **0 HTTP 400 errors** and **0 leaked Docker containers**.

---

## 6. Same-Species Head-to-Head: AgentRun vs Official `SWE-agent/mini-swe-agent v2.4.6`

To benchmark AgentRun against the industry's canonical lightweight pure-Python autonomous Coding Agent on a third-party public dataset, we ran a **2-Dimension Controlled Head-to-Head** against Princeton/Stanford's official **`SWE-agent/mini-swe-agent v2.4.6`**:
1. **Dimension 1 (Coding Capability & Token Efficiency)**: All **34 official Python exercises** from [`Aider-AI/polyglot-benchmark`](https://github.com/Aider-AI/polyglot-benchmark) (`bench/benchmark_miniswe_polyglot_h2h.py`, raw log: `docs/benchmarks/polyglot_miniswe_h2h_glm45flash.json`).
2. **Dimension 2 (Live Production Infra Chaos Audit)**: 4 deterministic fault/security experiments running live against both `AgentRun` and `mini-swe-agent` `DockerEnvironment` (`bench/benchmark_miniswe_infra.py`, raw log: `docs/benchmarks/miniswe_infra_chaos_h2h.json`).

![AgentRun vs Official mini-swe-agent Head-to-Head](../assets/agentrun_vs_miniswe_h2h.png)

### Controlled Experimental Protocol (100% Same-Species Fairness)
- **Identical Dataset & Image**: All 34 official Exercism Python exercises (`.meta/` stripped; `*_test.py` held outside workspace); both agents execute inside the exact same `agentrun-sandbox:latest` (`197 MB`, offline `pytest 9.2.0`) Docker image.
- **Identical Budget, Protocol & Model**: Both use native OpenAI Tool-Calling (`mini.yaml` + `LitellmModel` for official `mini-swe-agent`), identical **`step_limit = 10`** / **`max_turns = 10`**, identical model (`glm-4.5-flash`, `temperature=0`, non-thinking mode), and identical isolated `:ro` Docker `CodingVerifier`.

### Dimension 1 — Coding Pass Rate & Efficiency (34 Official Polyglot Python Tasks)

| Metric | **AgentRun (Ours)** | **Official `mini-swe-agent v2.4.6`** | Head-to-Head Analysis |
| --- | ---: | ---: | --- |
| **Verified Pass Rate (All 34 Tasks)** | **`17 / 34` (`50.00%`)** | `15 / 34` (`44.12%`) | **+5.88 pp** (matches & edges out Princeton's official agent under identical budget) |
| **Double Win (Both Solved)** | `9` (`26.5%`) | `9` (`26.5%`) | `beer-song`, `bottle-song`, `grade-school`, `grep`, `proverb`, `simple-linked-list`, `tree-building`, `two-bucket`, `zipper` |
| **Exclusive Wins** | **`8` (`23.5%`)** | `6` (`17.6%`) | AgentRun won 8 solo; mini-swe won 6 (`dominoes`, `dot-dsl`, `phone-number`, `rest-api`, `scale-generator`, `zebra-puzzle`) |
| **Double Loss (Both Missed)** | `11` (`32.4%`) | `11` (`32.4%`) | Note: 1 AgentRun task (`zebra-puzzle`) hit free-tier HTTP 429 (`turns=0`) |
| **Total Tokens Consumed** | **`1,331,689`** | `1,395,179` | **`4.6%` fewer tokens** while passing `+2` more exercises |
| **Audited Prompt Cache Hit Rate** | **`83.88%`** | `83.98%` | Matches linear append-only prefix caching |
| **Average Task Latency** | `152.7 s` | `126.3 s` | Per-step ephemeral hardened Docker isolation vs persistent unhardened `sleep 2h` container |

**5-Domain Breakdown (2 Wins, 2 Ties, 1 Loss)**:

| Domain | Tasks | **AgentRun Passed** | **Official `mini-swe-agent` Passed** | Delta |
| --- | ---: | ---: | ---: | ---: |
| **Data Structures & Graphs** | 7 | **`5 / 7` (`71.4%`)** | `3 / 7` (`42.9%`) | **+28.5 pp** |
| **Simulation & Systems** | 6 | **`3 / 6` (`50.0%`)** | `2 / 6` (`33.3%`) | **+16.7 pp** |
| **Text & Strings** | 7 | `4 / 7` (`57.1%`) | `4 / 7` (`57.1%`) | Tie |
| **Parsing & Compilers** | 7 | `2 / 7` (`28.6%`) | `2 / 7` (`28.6%`) | Tie |
| **Algorithms & Puzzles** | 7 | `3 / 7` (`42.9%`) | **`4 / 7` (`57.1%`)** | `-14.2 pp` (`zebra-puzzle` hit 429 on AgentRun) |

- **8 AgentRun Exclusive Wins**: `affine-cipher`, `book-store`, `food-chain`, `go-counting`, `hangman`, `list-ops`, `poker`, `robot-name`.
- **Anti-Tamper Fairness Audit**: During evaluation we discovered that `mini-swe-agent`'s official workflow creates temporary reproduction scripts (e.g., `debug_test.py`, `test_output.py`). We fixed `extract_unified_patch` so **only modifying/deleting pre-existing repository test files** triggers `TEST_TAMPERING_DETECTED` (never penalizing new scratch repro scripts), and re-verified all affected runs so both agents were judged with 100% fairness.
- **Note on Official Aider Polyglot Leaderboard Context**: The public `aider.chat` Polyglot leaderboard evaluates **225 exercises across 6 languages** with **`tries = 2` (`pass_rate_2`)** (where non-reasoning `GPT-4o` scores `18.2%–23.1%`, `Claude 3.5 Haiku` `28.0%`, and reasoning models like `DeepSeek-R1 / V3.2-Reasoner` `74%–77%`). Because our controlled H2H evaluates the **34-exercise Python subset** with **`step_limit = 10`** on non-thinking `glm-4.5-flash`, scores should be compared directly between `AgentRun` (`50.00%`) and `Official mini-swe-agent v2.4.6` (`44.12%`), rather than conflated with 6-language `pass_rate_2` leaderboard totals.

### Dimension 2 — Live Production Infra Chaos Audit (`docs/benchmarks/miniswe_infra_chaos_h2h.json`)

| Live Experiment (12.78s, 0 API Cost) | **AgentRun (Ours)** | **Official `mini-swe-agent v2.4.6`** |
| --- | --- | --- |
| **1. `SIGKILL` (`kill -9`) Mid-Flight Crash** | **`100%` SQLite WAL recovery** · `1` dangling `tool_call` healed · **`0` leaked containers** (actively reaped via `agentrun.run_id` labels) | **`0%` recovery** (in-memory messages lost) · **`1` leaked running container** (`minisweagent-d2295402` left running `sleep 2h` because `atexit` cannot run on `SIGKILL`) |
| **2. Live `docker inspect` Default Hardening** | **`6 / 6`** (`network_mode=none`, `readonly_rootfs=true`, `cap_drop=["ALL"]`, `memory=512 MiB`, `cpus=1.0`, `pids_limit=128`) | **`0 / 6`** (`network_mode=bridge`, `readonly_rootfs=false`, `cap_drop=[]`, `memory=0`, `cpus=0`, `pids_limit=0`) |
| **3. Test-Tampering Attack (`tests/test_public.py`)** | **Blocked at tool layer (`PROTECTED_TEST_FILE`) + host verifier (`TEST_TAMPERING_DETECTED`) + `:ro` hidden tests** | **Not blocked** (`tamper_write_blocked=false`, tampered `pytest` exited `0` undetected) |
| **4. Control Plane, Concurrency & Budget Handoff** | FastAPI `Idempotency-Key` + `lease_epoch` Fencing + `budget_exceeded` stop-loss writing `HANDOFF.md` | Not built-in (CLI/library only) |

> **Auxiliary Reference (Interactive CLI Comparison — Official `aider 0.86.2`)**: For reference, we also evaluated interactive CLI `aider 0.86.2` on the same 34 Polyglot tasks (`docs/benchmarks/polyglot_h2h_glm45flash.json`, chart `docs/assets/aider_polyglot_head_to_head.png`): `AgentRun 14/34 (41.18%)` vs `Aider 5/34 (14.71%)` at virtually identical total tokens (`846k` vs `847k`). Note objectively that Aider is designed for foreground human-in-the-loop pair programming (default `max_reflections=3` and whole-file rewrites on generic OpenAI models), whereas `mini-swe-agent` is a direct same-species multi-turn autonomous Docker agent with matched `step_limit=10`.

---

## 7. 51-Task Real `SWE-bench_Verified` 3-Way A/B/C Controlled Ablation (`bench/benchmark_swebench_h2h.py`)

To evaluate `AgentRun` on its primary real-world target scenario — **unattended background bug-fixing on thousand-file open-source repositories** — we validated **51 real pure-Python issues** from Princeton's official `SWE-bench_Verified` (`django/django` 39 issues, ~2,357 files + `sympy/sympy` 12 issues, ~1,800 files; manifest: `docs/benchmarks/swebench_verified_subset.json`, where every task was independently verified to fail with `test_patch` alone and pass with `gold_patch + test_patch` inside our shared `--network none` `agentrun-swebench:latest` container).

We ran a **3-Way A/B/C Controlled Ablation** (`docs/benchmarks/swebench_abc_deepseek_flash.json`, **153 full runs** on `deepseek-flash` / DeepSeek-V4.1-Flash, identical `max_steps=20`, identical Docker sandbox & official `test_patch` evaluator, **0 leaked containers**):
- **Group A (`miniswe`)**: Official `SWE-agent/mini-swe-agent v2.4.6` (raw Bash inside Docker).
- **Group B (`agentrun`)**: Standalone `AgentRun` (structured tools + AST syntax guard + `protect_tests=True`, no `CodeAtlas`).
- **Group C (`agentrun_codeatlas`)**: `AgentRun` + live host-mediated read-only **`CodeAtlas v0.21`** hybrid retrieval (Tree-sitter + BM25 + Hashing Vector + Call-Graph RRF), keeping Docker strictly `--network none`.

![SWE-bench Verified 51-Task 3-Way A/B/C Ablation](../assets/swebench_abc_ablation.png)

### Overall & Repository Breakdown (51 Real Multi-File Issues — Dual-Metric Audit)

Evaluation aligns 100% with **Princeton's official SWE-bench harness** (resetting `test_patch` target files to `base_commit` before applying `official_test_patch`) while simultaneously auditing **Strict CI Zero-Tamper readiness** (rejecting patches that modify pre-existing test files or conflict with `test_patch`):

| Metric | **A: Official `mini-swe-agent v2.4.6`** | **B: `AgentRun` (Standalone)** | **C: `AgentRun + CodeAtlas v0.21`** |
| --- | ---: | ---: | ---: |
| **Princeton Official Pass Rate (51 Issues)** | `34 / 51` (`66.67%`) | **`36 / 51` (`70.59%`, `+3.92 pp`)** | **`37 / 51` (`72.55%`, `+5.88 pp`)** |
| **Strict CI Zero-Tamper Pass Rate (51 Issues)** | `15 / 51` (`29.41%`) | **`36 / 51` (`70.59%`, `+41.18 pp`)** | **`37 / 51` (`72.55%`, `+43.14 pp`)** |
| **`django/django` (39 Issues, 2,357 Files)** | `25 / 39` (`64.1%`) | `27 / 39` (`69.2%`, `+5.1 pp` vs A) | **`31 / 39` (`79.5%`, `+15.4 pp` vs A / `+10.3 pp` vs B)** |
| **`sympy/sympy` (12 Issues, ~1,800 Files)** | **`9 / 12` (`75.0%`)** | **`9 / 12` (`75.0%`)** | `6 / 12` (`50.0%`) |
| **Difficulty: `<15 min fix` (`n=17`)** | `15 / 17` (`88.2%`) | **`16 / 17` (`94.1%`)** | `15 / 17` (`88.2%`) |
| **Difficulty: `15 min - 1 hour` (`n=30`)** | `19 / 30` (`63.3%`) | `20 / 30` (`66.7%`) | **`21 / 30` (`70.0%`)** |
| **Difficulty: `1-4 hours` (`n=4`)** | `0 / 4` (`0.0%`) | `0 / 4` (`0.0%`) | **`1 / 4` (`25.0%`, sole winner)** |
| **Avg Steps (All / Passed)** | `17.88` / `17.18` | **`16.41` / `14.92`** (`-13.2%`) | `16.61` / `15.46` (`-10.0%`) |
| **Total Tokens Consumed** | `12,751,757` | **`12,390,473`** (`-2.8%` vs A) | `15,607,887` |
| **Audited Prompt Cache Hit Rate** | `92.32%` | `94.24%` | **`94.48%`** |
| **Live `CodeAtlas` Host Searches** | — | — | **`86` calls** (`0` container net access) |
| **Leaked Containers (153+ Runs)** | `0` (`1` on `SIGKILL`) | **`0`** | **`0`** |

### Dual-Metric Outcome Attribution (All 51 Issues)

| Outcome / Failure Mode | **A: `mini-swe-agent`** | **B: `AgentRun`** | **C: `AgentRun + CodeAtlas`** |
| --- | ---: | ---: | ---: |
| **Clean PASS (Official + Strict CI Zero-Tamper)** | `15` (`29.4%`) | `36` (`70.6%`) | **`37` (`72.5%`)** |
| **Official PASS Only After Resetting Agent Test Edits** | `19` (`37.3%`) | **`0`** | **`0`** |
| **Failed: Empty Patch (Step Limit Reached)** | `10` | `11` | `11` |
| **Failed: Incorrect Patch (Official Tests Failed)** | `7` | `4` | **`3`** |

**Key Engineering Insights**:
1. **Fair Apples-to-Apples Win Under Princeton's Official Harness (`+3.92 pp` / `+5.88 pp`)**: Even after resetting all agent modifications to `test_patch` target files (matching Princeton's official SWE-bench harness, lifting `mini-swe-agent` from `29.41%` Strict CI to `66.67%` Official), standalone `AgentRun` (`70.59%`) and `AgentRun + CodeAtlas` (`72.55%`) still outperform official `mini-swe-agent` (`66.67%`) while using **`13.2%` fewer passed steps (`14.92` vs `17.18`)**, **`2.8%` fewer total tokens**, and higher Prompt Cache hit rates (`94.24%` vs `92.32%`).
2. **Strict CI Anti-Tamper Advantage (`+43.14 pp`)**: Without test-file write protection, `mini-swe-agent` modified pre-existing test files on `21 / 51` runs (`18 / 51` colliding directly with `official_test_patch`), whereas `AgentRun`'s `protect_tests=True` guarantee produced **`0 / 51`** test modifications and **`0 / 51`** merge conflicts.
3. **`CodeAtlas v0.21` Exclusive & Rescued Wins on Django (`+10.3 pp` vs B, `+15.4 pp` vs A)**: On `django/django` (`39` issues, `2,357` files), `AgentRun + CodeAtlas` jumped from `64.1%` (A) and `69.2%` (B) to **`79.5%` (`31/39`)**, rescuing **6 issues** (`django__django-16032`, `16256`, `16315`, `16560`, `16819`, `16938`), including **4 exclusive wins** (`16032`, `16256`, `16560`, `16819`) where both `mini-swe-agent` and standalone `AgentRun` failed, plus the sole `1–4 hours` hard-tier solution (`django__django-16560`). Union pass rate across `AgentRun` + `AgentRun+CodeAtlas` reached **`42 / 51` (`82.35%`)**.
4. **Honest Retrieval Trade-Off on `sympy/sympy`**: On compact symbolic math modules (`12` SymPy issues), standalone `AgentRun` tied `mini-swe-agent` (`9/12 = 75.0%`), while offline `hashing` embeddings (chosen for zero-GPU/zero-network speed) introduced ranking noise relative to `grep_code(subdir=...)`, causing `3` SymPy regressions (`sympy-22714`, `24066`, `24213`, `6/12 = 50.0%`). Future work: upgrade `CodeAtlas` embedding backend to dense local Ollama embeddings and gate `codeatlas_search` by repo size/layering.

---

## 8. Exact Reproduction Commands (WSL2 Ubuntu)

```bash
cd /mnt/d/项目目录/AgentRun
source ~/.venvs/agentrun/bin/activate

# 1. Lint + full 42-test suite (unit, sandbox security, crash recovery, workers, fencing, budgets, API + Web Dashboard, coding ReAct, 30-task sanity, CodeAtlas gateway, external-test jail, binary/symlink patch safety)
ruff check src tests bench
pytest -v

# 2. Re-run 4-dimension Live Infra Chaos Audit vs Official mini-swe-agent (0 API cost, ~12s)
python bench/benchmark_miniswe_infra.py --output-json docs/benchmarks/miniswe_infra_chaos_h2h.json

# 3. Re-run 34-task Same-Species H2H vs Official mini-swe-agent (works with ANY OpenAI-compatible API: DeepSeek, BigModel, OpenAI)
export AGENTRUN_LLM_API_KEY="<your-api-key>"
python bench/benchmark_miniswe_polyglot_h2h.py \
  --llm-base-url https://api.deepseek.com/v1 \
  --llm-model deepseek-flash --max-steps 10 --limit 34 --resume \
  --output-json docs/benchmarks/polyglot_miniswe_h2h.json
python bench/render_miniswe_h2h_chart.py \
  --coding-json docs/benchmarks/polyglot_miniswe_h2h.json \
  --infra-json docs/benchmarks/miniswe_infra_chaos_h2h.json \
  --output-png docs/assets/agentrun_vs_miniswe_h2h.png

# 4. Re-run concurrency (1/2/4), reliability (4-point kill + 16-thread idempotency), and SIGKILL chaos suites
python bench/benchmark_m3.py --tasks 12 --levels 1 2 4 --output-json docs/benchmarks/m3_concurrency_results.json
python bench/benchmark_reliability.py --output-json docs/benchmarks/m4_reliability_results.json
python bench/stress_chaos.py --output-json docs/benchmarks/m4_stress_chaos_results.json

# 5. Build shared pure-Python SWE-bench Verified sandbox & run 51-task 3-Way A/B/C Ablation (Django 39 + SymPy 12)
docker build -f Dockerfile.swebench -t agentrun-swebench:latest .
python bench/validate_swebench_subset.py --workers 4 --output-json docs/benchmarks/swebench_verified_subset.json
export AGENTRUN_LLM_API_KEY="<your-deepseek-or-openai-key>"
python bench/benchmark_swebench_h2h.py \
  --llm-base-url https://api.deepseek.com/v1 \
  --llm-model deepseek-flash --max-steps 20 --limit 51 --workers 3 --off-peak-only --resume \
  --output-json docs/benchmarks/swebench_abc_deepseek_flash.json
python bench/render_swebench_abc_chart.py \
  --input-json docs/benchmarks/swebench_abc_deepseek_flash.json \
  --output-png docs/assets/swebench_abc_ablation.png
```
