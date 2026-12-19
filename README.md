<div align="center">

# AgentRun

**轻量级后台 Coding Agent 执行运行时与无网容器沙箱底座（Mini Codex Cloud）**

*将极简自治 Coding Agent（如普林斯顿 `SWE-agent/mini-swe-agent`）升级为可断点恢复、防脑裂并发、6/6 容器加固、反作弊验收与混合图检索联动的生产级后台运行时*

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Middleware](https://img.shields.io/badge/Zero%20Middleware-SQLite%20WAL%20%2B%20Docker-2ea8ff)](#核心架构四层工程拆解)
[![SWE-bench Verified](https://img.shields.io/badge/SWE--bench%20Verified%20(51)-72.55%25%20%7C%20Django%2079.5%25-2ea043)](#1-主评测真实-51-题-swe-bench_verified-三组-abc-严格消融)
[![Prompt Cache](https://img.shields.io/badge/Prompt%20Cache%20Hit-94.5%25-d29922)](#1-主评测真实-51-题-swe-bench_verified-三组-abc-严格消融)
[![Tests](https://img.shields.io/badge/Tests-45%2F45%20Passing-2ea043)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-8b949e)](LICENSE)

[核心动机](#项目动机为什么做-agentrun) · [工作台预览](#codex-cloud-风格-web-工作台预览) · [全景架构](#全景架构图) · [四层设计](#核心架构四层工程拆解) · [SWE-bench 51 题消融](#1-主评测真实-51-题-swe-bench_verified-三组-abc-严格消融) · [对比 mini-swe-agent](#2-同源对决polyglot-34-题--4-维生产-infra-混沌审计) · [快速上手](#快速上手quick-start)

</div>

---

## 项目动机：为什么做 AgentRun？

随着 **OpenAI Codex Cloud / GitHub Copilot Coding Agent / Devin** 等**后台无人值守 Coding Agent** 成为工程团队异步修复 Issue 与 CI 失败的主流范式，当前开源生态却呈现明显的两极分化：

- **重型云端框架（如 OpenHands）**：镜像动辄数 GB、依赖复杂中间件编排，难以在单机或轻量化 CI Runner 上秒级部署与排查；
- **极简研究原型（如普林斯顿/斯坦福官方 `SWE-agent/mini-swe-agent`）**：核心虽足够简洁，但刻意省略了生产运行时保障——经本仓库实时混沌审计实测，`mini-swe-agent v2.4.6` 默认容器仅有 **`0/6` 安全加固**（`bridge` 联网、可写根文件系统、无 CPU/内存/PID 上限），遭遇外部 `SIGKILL` 强杀时 **`0%` 断点恢复且直接泄漏 `sleep 2h` 孤儿容器**，原始 Bash 可直接**篡改 `tests/` 绕过测试**，且缺乏 HTTP 控制面、多 Worker 并发防脑裂与硬预算止损交接。

**AgentRun** 精准切入这一空白：**纯 Python 3.12 + SQLite WAL + FastAPI + Docker 从零手写（0 LangGraph / 0 Redis / 0 Celery）**，将 **面向大模型的 Coding Harness** 与 **面向生产的 Durable Execution Infra** 融为一体，并通过宿主机只读代理无缝联动自研混合代码检索系统 **`CodeAtlas v0.21`**，在保持容器 **`--network none` 零网络权限**的同时攻克数千文件级开源仓库修 Bug 任务。

---

## Codex Cloud 风格 Web 工作台预览

内置零前端构建依赖的暗黑风格 Web 控制面（`GET /`）：支持任意局域网浏览器远程提交后台 Coding 任务（关闭客户端浏览器不中断）、实时追踪 SQLite WAL 执行时间线、GitHub PR 风格红绿代码 Diff 审阅与一键导出 `.patch`、运行中强停围栏驱逐（`POST /runs/{id}/cancel`），以及独立的 **51 题 SWE-bench 评测总榜** 视图：

![AgentRun Codex Cloud Web Control Plane](docs/assets/codex_cloud_ui.jpg)

---

## 全景架构图

```mermaid
flowchart TB
    User["用户 / CI / Web 控制台 (GET /)"] -->|"POST /coding-runs (Idempotency-Key)"| API["FastAPI 控制面 & 暗黑实时看板"]
    API -->|"BEGIN IMMEDIATE + UNIQUE(request_key)"| DB[("SQLite WAL 状态机\nruns / steps / events / budgets / lease_epoch")]

    DB -->|"事务抢租约 + 心跳续期 + Fencing Token"| Worker["多进程 Worker 池 (1 ~ 8 OS Workers)"]

    subgraph Harness["Coding ReAct Harness (前缀不可变 · 94.5% KV-Cache)"]
        direction LR
        Heal["SQLite WAL 重放\n& 断头 tool_call 自愈"] --> LLM["DeepSeek / OpenAI 兼容客户端\n(reasoning_content 持久化 + 退避重试)"]
        LLM --> Guard["结构化工具注册表\nAST 语法守卫 · 缩进归一化 edit · Loop Guard"]
    end

    Worker --> Harness

    Guard -->|"宿主机只读转发 (0 容器网络权限)"| RAG["CodeAtlas v0.21 检索网关\nTree-sitter + BM25 + Vector + Call-Graph"]
    Guard -->|"代码修改 + 定向测试"| Sandbox["6/6 加固 Docker 沙箱 (92~197 MB)\n--network none · --read-only · cap-drop ALL\nCPU / Memory / PIDs / 超时强杀 · run_id 标签"]

    Harness -->|"调用 finish"| Verifier["宿主机反作弊验收器 (CodingVerifier)\ngit apply 校验 · 防改既有测试 · :ro 隐藏测试集"]
    Verifier -->|"通过 + lease_epoch 围栏复核"| Publish["原子目录发布 (tmp -> os.replace)\nsolution.patch / verification.json / summary.md"]
    Harness -->|"触发 max_calls / max_tokens / deadline"| Handoff["硬预算止损交接\npartial/wip.patch + HANDOFF.md"]
```

> 详细状态机流转、断电恢复时序图与安全边界表见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

---

## 核心架构：四层工程拆解

### 【第 1 层：Coding Agent Harness 与防错控场层】
- **结构化工具集与预提交安全守卫**（[coding_tools.py](src/agentrun/coding_tools.py)）：内置 `list_files`、`read_file`、`grep_code(subdir=...)`、`edit_file`、`write_file`、`run_pytest`（自动兼容 `pytest` 与 Django 原生 `tests/runtests.py`）、`finish`；写入前强制执行 Python **`ast.parse` 语法守卫**（改出语法错当场原子拒写）、支持缩进归一化模糊匹配编辑与自动剥离行号前缀。
- **前缀不可变 KV-Cache 优化与上下文压缩**（[compaction.py](src/agentrun/compaction.py)）：严守 `system + initial user goal` 前缀不可变与严格追加原则，仅在超阈值时折叠中段轮次且不切断 `tool_call/tool_result` 配对；在 DeepSeek-V4.1-Flash 153 次大仓库实测中斩获 **`94.24% ~ 94.48%`** 真实 Prompt Cache 命中率。
- **思考链多轮兼容与断头调用自愈**（[llm_client.py](src/agentrun/llm_client.py)、[react_runner.py](src/agentrun/react_runner.py)）：原生支持 DeepSeek-V4.1 思考模式（Interleaved Thinking）`reasoning_content` 持久化与断电重放；全局 `[Loop Guard]` 拦截重复只读空转；工具层严格遵循 Never-Throw 语义报错，跨进程崩溃后自动合成 `INTERRUPTED_TOOL_CALL` 闭合悬空调用，彻底杜绝大模型 API 400 校验死锁。

### 【第 2 层：持久化执行运行时与并发一致性层】
- **SQLite WAL 逐轮存档与 `SIGKILL` 断点恢复**（[storage.py](src/agentrun/storage.py)）：零外部数据库依赖，以 SQLite WAL 模式持久化每轮事件流、`(run_id, step_id, input_hash)` 检查点与真实 Token 消耗；遭遇外部 `kill -9` 强杀后自动跳过已完成步骤并字节级恢复。
- **多 Worker 事务租约与 `lease_epoch` 围栏令牌**（[worker.py](src/agentrun/worker.py)）：基于 `BEGIN IMMEDIATE` 原子抢单、后台心跳自动续期、租约过期自动接管；每次接管单调递增 `lease_epoch`（Fencing Token），提交步骤与最终发布前强制核验版本号，彻底防止卡顿旧 Worker 醒来造成脑裂脏写或重复发布。
- **硬预算止损与无损交接**：`max_calls`、`max_tokens`、`deadline_seconds` 持久化落库且跨重启生效；超限时自动导出 `partial/wip.patch` 与 `HANDOFF.md` 交接报告，杜绝无人值守 Agent 失控烧费。

### 【第 3 层：6/6 加固无网沙箱与反作弊验收层】
- **92~197 MB 轻量共享 Python Docker 沙箱**（[sandbox.py](src/agentrun/sandbox.py)、[Dockerfile.sandbox](Dockerfile.sandbox)、[Dockerfile.swebench](Dockerfile.swebench)）：摒弃官方 SWE-bench 每题 2.5 GB 重型镜像，通过目录按需挂载复用精简镜像；默认开启 **6/6 加固项**（`--network none`、`--read-only`、`--cap-drop ALL`、`--memory`、`--cpus`、`--pids-limit`），支持非 root 隔离、超时强杀与 OOM 识别。
- **标签级孤儿容器收割**：容器统一打标 `agentrun.managed=true` 与 `agentrun.run_id`，Worker 崩溃接管或退出时自动清理残留容器，压测全链路 **`0` 容器泄漏**。
- **双层反作弊独立验收**（[coding_verifier.py](src/agentrun/coding_verifier.py)）：工具层拦截篡改既有测试（`PROTECTED_TEST_FILE`），验收层在干净原仓库快照上 `git apply` 补丁（自动跳过二进制文件与保留软链接），并以 `:ro` 只读挂载隐藏测试集在全新 `--network none` 容器中复验，彻底杜绝硬编码作弊或删断言骗测。

### 【第 4 层：Codex Cloud Web 工作台与 `CodeAtlas v0.21` 混合检索网关】
- **FastAPI 幂等控制面、自动后台 Worker 与 Codex Cloud 工作台**（[api.py](src/agentrun/api.py)、[dashboard.py](src/agentrun/dashboard.py)）：提供 `POST /coding-runs`、`POST /runs`（`Idempotency-Key` 并发幂等防重）、`POST /runs/{id}/cancel`（递增 `lease_epoch` 围栏驱逐运行中 Worker 并即刻收割容器）、`DELETE /runs/{id}`（级联清理数据库与本地产物）；`agentrun serve` 配置 API Key 后自动启动内置后台 Coding Worker；内置零构建依赖的 Codex Cloud 风格 Web 界面（居中派单框 + 左执行时间线 / 右 GitHub 风格红绿 Diff 审阅 + 51 题 SWE-bench 总榜独立标签页）。
- **宿主机受控只读 `CodeAtlas` 网关**（[codeatlas_tool.py](src/agentrun/codeatlas_tool.py)）：容器内维持 100% `--network none`，由宿主机代理转发 `codeatlas_search` 至自研 `CodeAtlas v0.21` 服务（Tree-sitter + BM25 + Vector + Call-Graph RRF），绑定单仓库白名单与只读接口，兼顾跨千文件定位精度与零网络越权风险。

---

## 工业级基准评测对决（Evaluation & Benchmarks）

所有实测数据均在本地 WSL2 Ubuntu 24.04 + 原生 Docker Engine `29.10.2`（i7-13700H / 15.8 GB RAM）实跑落盘，原始 JSON 日志与一键复现命令完整收录于 [docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md](docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md)。

### 1. 主评测：真实 51 题 `SWE-bench_Verified` 三组 A/B/C 严格消融

从普林斯顿官方 `SWE-bench_Verified`（500 题金标集）筛选并经 `gold_patch` 双向验证（仅 `test_patch` 必挂、`gold_patch + test_patch` 必过）的 **51 道真实千文件级开源仓库 Issue**（`django/django` 39 题约 2,357 文件 + `sympy/sympy` 12 题约 1,800 文件），统一模型 **`deepseek-flash`（DeepSeek-V4.1-Flash）**、统一 **`max_steps=20`**、统一共享无网容器 `agentrun-swebench:latest` 与官方 `test_patch` 评测，共执行 **153 次完整容器运行**（原始日志：[swebench_abc_deepseek_flash.json](docs/benchmarks/swebench_abc_deepseek_flash.json)）：

![SWE-bench Verified 51-Task 3-Way A/B/C Ablation](docs/assets/swebench_abc_ablation.png)

| 对比组（统一 DeepSeek-V4.1-Flash · `max_steps=20`） | **普林斯顿官方口径 (51 题)** | **严格 CI 零污染口径 (51 题)** | **`django/django` (39 题)** | **`sympy/sympy` (12 题)** | **最难档 (`1–4h`, n=4)** | **通过题平均步数** | **Prompt Cache** | **容器泄漏** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **A：官方 `mini-swe-agent v2.4.6`** | `34 / 51` (`66.67%`) | `15 / 51` (`29.41%`) | `25 / 39` (`64.1%`) | **`9 / 12` (`75.0%`)** | `0 / 4` (`0%`) | `17.18` 步 | `92.32%` | `0`（`SIGKILL` 漏 `1`） |
| **B：独立 `AgentRun`（无 CodeAtlas）** | **`36 / 51` (`70.59%`, `+3.92 pp`)** | **`36 / 51` (`70.59%`)** | `27 / 39` (`69.2%`) | **`9 / 12` (`75.0%`)** | `0 / 4` (`0%`) | **`14.92` 步** (`-13.2%`) | `94.24%` | **`0`** |
| **C：`AgentRun + CodeAtlas v0.21`** | **`37 / 51` (`72.55%`, `+5.88 pp`)** | **`37 / 51` (`72.55%`)** | **`31 / 39` (`79.5%`)** | `6 / 12` (`50.0%`) | **`1 / 4` (`25%`)** | `15.46` 步 | **`94.48%`** | **`0`** |

**核心实证分析（双口径完全透明，经得起最严苛复核）**：
1. **双口径公平校准（普林斯顿官方口径 vs 严格 CI 防污染口径）**：
   - 在**完全对齐普林斯顿官方 SWE-bench 口径**（打入 `official_test_patch` 前先将目标测试文件重置回 `base_commit`）下，官方 `mini-swe-agent` 达到 `34/51 (66.67%)`；而独立 `AgentRun` 依然领先 **`+3.92 pp` (`70.59%`)**，且通过题平均步数更少（**`14.92` vs `17.18` 步，`-13.2%`**）、总 Token 更低（`12.39M` vs `12.75M`）、KV-Cache 命中率更高（**`94.24%` vs `92.32%`**）。
   - 在**严格企业 CI 零污染口径**（禁止 Agent 动既有测试文件）下，`mini-swe-agent` 有 `21/51`（41.2%）修改了原有测试、`18/51` 直接引发 `test_patch` 合并冲突，干净通过率跌至 `29.41%`；而 `AgentRun` 凭借 `protect_tests=True` 保持 **`0/51` 测试污染**，严格 CI 通过率高达 **`70.59% ~ 72.55%`（`+43.14 pp`）**。
2. **`CodeAtlas v0.21` 在大型分层框架上的显著净增益（Django `+10.3 pp` vs B / `+15.4 pp` vs A）**：在 2,357 文件的 `django/django`（39 题）上，宿主机 `CodeAtlas` 共提供 **`86` 次只读检索**（容器零联网），将通过率从 **`64.1%`（A）/ `69.2%`（B）拉升至 `79.5%`（`31/39`）**，救回 6 道独立 `AgentRun` 失败题（含 4 道对 A/B 双杀的独占胜出：`django-16032`、`16256`、`16560`、`16819`），并成为三组中**唯一解出 `1–4 hours` 跨多类约束改造难题 `django__django-16560` 的方案**（B/C 并集可达 `42/51 = 82.35%`）。
3. **代码库形态与检索取舍**：在紧凑数学符号库 `sympy/sympy`（12 题）上，独立 `AgentRun` 与 `mini-swe-agent` 打平（均为 `9/12 = 75.0%`）；而为追求零 GPU/离线速度启用的轻量 `hashing` 向量在短数学符号上存在召回噪音，使 C 组回落至 `6/12 (50.0%)`，清晰印证了“大型分层框架启用图检索、紧凑符号库走定向正则”的自适应路由价值。

---

### 2. 同源对决：Polyglot 34 题 + 4 维生产 Infra 混沌审计

与官方 **`SWE-agent/mini-swe-agent v2.4.6`** 在 [`Aider-AI/polyglot-benchmark`](https://github.com/Aider-AI/polyglot-benchmark) 全量 34 道 Python 难题（统一 `agentrun-sandbox:latest`、`step_limit=10`、`glm-4.5-flash` 非思考模式）及 4 维实时混沌安全审计（0 API 成本，12.8s）上的双维度同场对决（原始日志：[polyglot_miniswe_h2h_glm45flash.json](docs/benchmarks/polyglot_miniswe_h2h_glm45flash.json)、[miniswe_infra_chaos_h2h.json](docs/benchmarks/miniswe_infra_chaos_h2h.json)）：

![AgentRun vs Official mini-swe-agent Head-to-Head](docs/assets/agentrun_vs_miniswe_h2h.png)

| 评测维度 | 指标 / 实测场景 | **AgentRun (Ours)** | **官方 `mini-swe-agent v2.4.6`** |
| :--- | :--- | :---: | :---: |
| **维度一：编码能力**<br>*(Polyglot 34 Python)* | **官方测试通过率** | **`17 / 34` (`50.00%`)** (`+5.88 pp`) | `15 / 34` (`44.12%`) |
| | **总 Token 消耗 / Prompt Cache** | **`1,331,689`** (`-4.6%`) / `83.88%` | `1,395,179` / `83.98%` |
| **维度二：生产 Infra**<br>*(实时混沌安全审计)* | **`SIGKILL` (`kill -9`) 中断恢复** | **`100%` SQLite WAL 恢复** + 断头调用自愈 | **`0%`**（内存状态全丢失） |
| | **`SIGKILL` 孤儿容器泄漏检测** | **`0` 泄漏**（按 `run_id` 标签主动收割） | **`1` 泄漏**（`sleep 2h` 容器残留） |
| | **默认容器安全加固（`docker inspect`）** | **`6 / 6`**（无网/只读/去特权/CPU/MEM/PIDs） | **`0 / 6`**（`bridge` 联网/无任何限流） |
| | **篡改测试文件攻击（`tests/test_public.py`）** | **拦截**（工具层 + 宿主机双层守卫 + `:ro` 隐藏测试） | **被绕过**（原始 Bash 改写测试后退出码 `0`） |
| | **HTTP 控制面 / 防脑裂 / 硬预算交接** | FastAPI `Idempotency-Key` + `lease_epoch` + `HANDOFF.md` | 未内置（纯 CLI/库） |

---

### 3. 高并发、混沌压测与本地模型消融总览

| 评测套件 | 规模与配置 | 核心实测结果 |
| :--- | :--- | :--- |
| **Live FastAPI + 8-Worker 并发风暴** | `120` 并发 POST（`60` 唯一 + `60` 重复幂等键），`8` 个 OS Worker 进程，`180` 次容器执行 | **`157.41 runs/min`**，`0` HTTP/SQLite 锁错，`0` 重复发布，`0` 容器泄漏 |
| **多 Worker 扩展性压测 (`1 -> 2 -> 4`)** | 每档 12 任务 / 36 容器步 | **`3.23×` 吞吐扩展**（`35.01 -> 113.11 runs/min`），E2E P95 延迟 **`-63.6%`** |
| **外部 `SIGKILL` 混沌风暴** | `20` 任务、4 Worker、随机施加 `6` 次外部 `kill -9` | **`20 / 20` 字节级精确恢复**（回收 4 租约、自愈 3 断头调用、收割 2 孤儿容器，**`0` 泄漏**） |
| **30 题多域隐藏测试集（自建 6 领域）** | `glm-4.5-air` (4 workers, `max_turns=10`) + 本地 7B `qwen2.5:7b-instruct` 消融 | 云端 **`23/30 (76.67%)`** 隐藏测试通过（公开 **`96.67%`**，Cache **`92.76%`**）；本地 7B Harness v2 获 **`3.0×` 提升** |
| **自动化测试与 CI** | `pytest -v` + `ruff check` + GitHub Actions | **`45 / 45` 全部通过**，`ruff` `0` 警告 |

---

## 仓库结构

```text
AgentRun/
├── src/agentrun/
│   ├── react_runner.py      # 持久化 Coding ReAct 引擎（WAL 恢复、断头自愈、思考链回传、预算止损）
│   ├── coding_tools.py      # 路径越狱防护、AST 语法守卫、缩进归一化编辑、Django/pytest 沙箱执行
│   ├── coding_verifier.py   # 宿主机反作弊独立验收器（测试防篡改、二进制/软链接安全 diff、:ro 隐藏测试）
│   ├── codeatlas_tool.py    # 宿主机只读 CodeAtlas v0.21 混合检索网关（零容器联网权限）
│   ├── sandbox.py           # 6/6 加固 Docker 沙箱与 run_id 标签级孤儿容器收割器
│   ├── storage.py           # SQLite WAL 状态机、幂等键、事务租约与 lease_epoch 围栏令牌
│   ├── worker.py            # 多进程 Worker 调度器与心跳续期线程
│   ├── compaction.py        # 前缀不可变上下文压缩与 Token 估算
│   ├── llm_client.py        # OpenAI / DeepSeek / 智谱 / Ollama 兼容客户端（429/超时退避 + 缓存统计）
│   ├── api.py / dashboard.py# FastAPI 控制面（Idempotency-Key）与暗黑风实时 Web 任务/Diff 看板
│   └── cli.py               # 命令行入口（serve / solve / worker / sandbox-check）
├── bench/                   # SWE-bench 51 题 3-Way 消融、Polyglot 同场对决、混沌安全审计、并发压测与绘图脚本
├── tests/                   # 45 项端到端与单元回归测试（安全越狱、SIGKILL 恢复、围栏、预算、自动 Worker、取消/删除、RAG 网关）
├── docs/
│   ├── ARCHITECTURE.md      # 架构图、故障恢复时序与安全边界矩阵
│   ├── assets/              # Web 工作台预览图与高清暗黑风实测基准图（SWE-bench A/B/C、mini-swe H2H）
│   └── benchmarks/          # 完整评测报告与全部原始实测 JSON 日志
├── Dockerfile.sandbox       # 197 MB 日常与 Polyglot 离线无网 Python 沙箱镜像
├── Dockerfile.swebench      # 92 MB SWE-bench 纯 Python 共享无网沙箱镜像
└── .github/workflows/ci.yml # GitHub Actions CI（ruff + pytest）
```

---

## 快速上手（Quick Start）

环境要求：Linux / macOS / Windows WSL2 + Python 3.12+ + Docker Engine。

### 1. 安装、构建沙箱与自检

```bash
# 1. 克隆仓库并安装依赖
git clone https://github.com/gonkeylv/AgentRun.git
cd AgentRun
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 2. 构建 197 MB 加固离线沙箱镜像并运行全量 45 项自检
docker build -f Dockerfile.sandbox -t agentrun-sandbox:latest .
agentrun sandbox-check
pytest -v
```

### 2. 单机启动 Codex Cloud 工作台（内置自动后台 Coding Worker）

配置任意 OpenAI 兼容 API Key（DeepSeek / OpenAI / 智谱 / Ollama）后，只需启动一条 `agentrun serve` 命令，后台 Worker 即可自动抢单、拉起无网 Docker 沙箱修 Bug 并完成隐藏测试验收：

```bash
# 方式 A：通过环境变量传入 API Key（默认独立运行，零外部检索依赖）
export AGENTRUN_LLM_API_KEY="<your-api-key>"
agentrun serve --data-dir ./agentrun-data --host 0.0.0.0 --port 8000

# 方式 B：直接从本地密钥文件加载（仅读入内存，绝不打印或落盘日志）
agentrun serve --data-dir ./agentrun-data --host 0.0.0.0 --port 8000 --api-key-file /path/to/api_key.txt

# 方式 C（可选进阶）：面向数千文件级大仓库，自定义沙箱镜像与外挂 HTTP 代码检索网关
# 注：--image 与 --codeatlas-url 均为可选松耦合参数；任何实现 POST /index 与 POST /search 的检索服务均可接入
docker build -f Dockerfile.swebench -t agentrun-swebench:latest .   # 仅首次需要
agentrun serve --data-dir ./agentrun-data --host 0.0.0.0 --port 8000 \
  --api-key-file /path/to/api_key.txt \
  --image agentrun-swebench:latest \
  --codeatlas-url http://127.0.0.1:8001 \
  --max-turns 20
```

看到 `Auto Coding Worker: ON (deepseek-flash)` 后，本机浏览器直接打开 **`http://localhost:8000/`** 即可派发任务、查看 SQLite WAL 执行时间线、审阅 GitHub 风格红绿代码 Diff、随时强停或删除任务，以及切换查看 51 题 SWE-bench 评测总榜（接入检索网关后右上角状态灯会自动显示 `+ CodeAtlas`）。

### 3. 局域网双机联调（电脑 A 当服务端，电脑 B 零环境浏览器操作）

- **Linux / macOS 服务端**：上一步已监听 `0.0.0.0:8000`，同一局域网下的电脑 B 浏览器直接打开 `http://<电脑A局域网IP>:8000/` 即可远程派单（电脑 B 关闭浏览器或关机后，电脑 A 后台继续跑完）。
- **Windows WSL2 服务端**：WSL2 运行在独立虚拟子网内，需在电脑 A 的 **管理员 PowerShell** 中放行防火墙（仅首次执行一次）并配置 8000 端口转发（电脑重启后若 WSL2 IP 变化，重跑第一条一键脚本即可自动刷新）：

```powershell
# 1. 一键自动抓取当前 WSL2 IP 并更新 8000 端口转发 + 打印电脑 A 局域网 IPv4
$wslIp = (wsl -d Ubuntu hostname -I).Trim().Split(" ")[0]; netsh interface portproxy delete v4tov4 listenport=8000 listenaddress=0.0.0.0; netsh interface portproxy add v4tov4 listenport=8000 listenaddress=0.0.0.0 connectport=8000 connectaddress=$wslIp; Write-Host "WSL2 IP=$wslIp"; ipconfig | Select-String "IPv4"

# 2. 放行 Windows 防火墙 8000 端口（仅首次执行一次，永久生效）
New-NetFirewallRule -DisplayName "AgentRun-8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow
```

> 若使用校园网遇到客户端隔离（设备间无法互访），将两台电脑连接至同一手机热点后重新查看 `ipconfig` 的新 IPv4 即可。

### 4. CLI 命令行与 0 成本混沌审计

```bash
# 命令行端到端运行样例仓库 + 隐藏测试验收
export AGENTRUN_LLM_API_KEY="<your-api-key>"
agentrun solve \
  --data-dir ./agentrun-data \
  --repo examples/coding_paginator/repo \
  --hidden-tests examples/coding_paginator/hidden_tests \
  --output ./agentrun-data/coding_out \
  --llm-base-url https://api.deepseek.com/v1 \
  --llm-model deepseek-flash

# 一键复现 4 维生产 Infra 混沌安全审计 vs 官方 mini-swe-agent（0 API 成本，约 12 秒）
python bench/benchmark_miniswe_infra.py --output-json docs/benchmarks/miniswe_infra_chaos_h2h.json
```

> 更多 51 题 `SWE-bench_Verified` 3-Way A/B/C 消融、并发压测与 `SIGKILL` 混沌测试复现命令，请查阅 [docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md](docs/benchmarks/RELIABILITY_AND_CONCURRENCY.md)。

---

## License

本项目基于 [MIT License](LICENSE) 开源。
