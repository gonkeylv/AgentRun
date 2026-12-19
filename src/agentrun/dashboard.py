"""Self-contained dark-theme OpenAI Codex Cloud-style Web UI for AgentRun (zero CDN deps)."""
# ruff: noqa: E501

from __future__ import annotations

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>AgentRun Control Plane — Codex Cloud 工作台</title>
<style>
  :root {
    --bg: #0c0e12; --sidebar: #11141a; --surface: #161a22; --surface2: #1d222c;
    --border: #262c36; --border-hi: #364152;
    --fg: #f0f3f7; --fg2: #c9d1d9; --muted: #8b949e;
    --accent: #ffffff; --blue: #3b82f6; --cyan: #38bdf8;
    --green: #2ea043; --green-bg: rgba(46, 160, 67, 0.14);
    --red: #f85149; --red-bg: rgba(248, 81, 73, 0.14);
    --amber: #d29922; --amber-bg: rgba(210, 153, 34, 0.16);
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body {
    font-family: "PingFang SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: var(--bg); color: var(--fg); line-height: 1.5;
    display: flex; flex-direction: column; overflow: hidden;
  }

  /* Top Navigation Bar (Codex Cloud minimalist style) */
  header {
    height: 54px; flex-shrink: 0; padding: 0 20px;
    background: var(--sidebar); border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
  }
  .nav-left { display: flex; align-items: center; gap: 10px; }
  .logo {
    width: 26px; height: 26px; border-radius: 7px;
    background: linear-gradient(135deg, #f0f6fc 0%, #94a3b8 100%);
    color: #0c0e12; font-weight: 800; font-size: 13px;
    display: flex; align-items: center; justify-content: center; font-family: var(--mono);
  }
  .brand-title { font-size: 15px; font-weight: 600; letter-spacing: 0.2px; }
  .brand-sub { font-size: 11px; color: var(--muted); padding: 2px 7px; border-radius: 999px; border: 1px solid var(--border); }

  .nav-tabs {
    display: flex; background: var(--bg); padding: 3px; border-radius: 9px; border: 1px solid var(--border); gap: 2px;
  }
  .nav-tab {
    background: transparent; color: var(--muted); border: none; border-radius: 7px;
    padding: 5px 14px; font-size: 12.5px; font-weight: 500; cursor: pointer; transition: all 0.15s;
  }
  .nav-tab.active { background: var(--surface2); color: var(--fg); font-weight: 600; }
  .nav-tab:hover:not(.active) { color: var(--fg2); }

  .nav-right { display: flex; align-items: center; gap: 8px; }
  .pill {
    font-size: 11.5px; padding: 3px 10px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--surface); color: var(--muted);
    font-family: var(--mono); display: inline-flex; align-items: center; gap: 6px;
  }
  .pill.ok { color: #56d364; border-color: rgba(46,160,67,0.4); background: rgba(46,160,67,0.08); }
  .pill.info { color: var(--cyan); border-color: rgba(56,189,248,0.4); background: rgba(56,189,248,0.08); }
  .pill.warn { color: var(--amber); border-color: rgba(210,153,34,0.45); background: rgba(210,153,34,0.08); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: #56d364; display: inline-block; }
  .dot.spin { background: var(--cyan); animation: pulse 1.2s infinite; }
  @keyframes pulse { 0%,100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.35; transform: scale(1.3); } }

  /* Workspace Layout: Left Sidebar + Main Stage */
  #view-workspace { flex: 1; display: flex; min-height: 0; }
  aside {
    width: 288px; flex-shrink: 0; background: var(--sidebar); border-right: 1px solid var(--border);
    display: flex; flex-direction: column; min-height: 0;
  }
  .side-top { padding: 14px; border-bottom: 1px solid var(--border); }
  .btn-new {
    width: 100%; background: var(--fg); color: #0c0e12; border: none; border-radius: 8px;
    padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
    display: flex; align-items: center; justify-content: center; gap: 6px; transition: opacity 0.15s;
  }
  .btn-new:hover { opacity: 0.9; }
  .side-hdr {
    padding: 10px 14px 6px; font-size: 11px; color: var(--muted); text-transform: uppercase;
    letter-spacing: 0.6px; display: flex; justify-content: space-between;
  }
  .side-list { flex: 1; overflow-y: auto; padding: 4px 10px 14px; display: flex; flex-direction: column; gap: 4px; }
  .task-row {
    padding: 9px 10px; border-radius: 8px; cursor: pointer; border: 1px solid transparent;
    transition: background 0.12s, border-color 0.12s;
  }
  .task-row:hover { background: var(--surface); }
  .task-row.active { background: var(--surface2); border-color: var(--border-hi); }
  .task-row-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .task-row-title {
    font-size: 12.5px; color: var(--fg); font-weight: 500; margin-top: 3px;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .task-row-meta { font-family: var(--mono); font-size: 11px; color: var(--muted); display: flex; align-items: center; gap: 6px; }

  .badge {
    font-size: 10.5px; padding: 1px 7px; border-radius: 999px; font-family: var(--mono); font-weight: 600; white-space: nowrap;
  }
  .st-succeeded { background: var(--green-bg); color: #56d364; }
  .st-running, .st-pending { background: rgba(56,189,248,0.15); color: var(--cyan); }
  .st-budget_exceeded { background: var(--amber-bg); color: var(--amber); }
  .st-failed { background: var(--red-bg); color: #ff7b72; }

  /* Main Stage */
  .stage { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--bg); }

  /* State 1: Centered Codex Cloud Composer */
  #stage-composer {
    flex: 1; overflow-y: auto; padding: 48px 28px 36px;
    display: flex; flex-direction: column; align-items: center;
  }
  .composer-wrap { width: 100%; max-width: 780px; }
  .hero-title { font-size: 26px; font-weight: 600; text-align: center; margin: 0 0 8px; letter-spacing: -0.3px; }
  .hero-sub { font-size: 13.5px; color: var(--muted); text-align: center; margin: 0 0 26px; }

  .composer-box {
    background: var(--surface); border: 1px solid var(--border-hi); border-radius: 16px;
    padding: 16px 18px 14px; box-shadow: 0 12px 36px rgba(0, 0, 0, 0.35);
  }
  .composer-box textarea {
    width: 100%; background: transparent; border: none; color: var(--fg);
    font-size: 14.5px; font-family: inherit; resize: none; min-height: 76px; outline: none; line-height: 1.55;
  }
  .composer-bar {
    margin-top: 10px; padding-top: 12px; border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;
  }
  .composer-chips { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  .ctx-chip {
    background: var(--surface2); border: 1px solid var(--border); border-radius: 8px;
    padding: 5px 10px; font-size: 12px; color: var(--fg2); display: inline-flex; align-items: center; gap: 6px;
    cursor: pointer; font-family: var(--mono);
  }
  .ctx-chip:hover { border-color: var(--border-hi); color: var(--fg); }
  .btn-code {
    background: var(--fg); color: #0c0e12; border: none; border-radius: 9px;
    padding: 8px 18px; font-size: 13.5px; font-weight: 600; cursor: pointer;
    display: inline-flex; align-items: center; gap: 6px; transition: opacity 0.15s;
  }
  .btn-code:hover { opacity: 0.9; }

  .adv-drawer {
    margin-top: 12px; padding-top: 12px; border-top: 1px dashed var(--border);
    display: grid; grid-template-columns: 1fr 1fr; gap: 10px;
  }
  .adv-drawer.hidden { display: none; }
  .field label { display: block; font-size: 11px; color: var(--muted); margin-bottom: 4px; }
  .field input {
    width: 100%; background: var(--bg); color: var(--fg); border: 1px solid var(--border);
    border-radius: 7px; padding: 7px 10px; font-family: var(--mono); font-size: 12px; outline: none;
  }
  .field input:focus { border-color: var(--cyan); }
  .field.full { grid-column: 1 / -1; }
  .key-inline { display: flex; gap: 6px; }

  .composer-msg { margin-top: 10px; font-size: 12.5px; font-family: var(--mono); color: var(--amber); min-height: 18px; text-align: center; }

  /* Recent Tasks List right beneath Composer (Codex Cloud home pattern) */
  .recent-section { width: 100%; max-width: 780px; margin-top: 30px; }
  .recent-hdr { font-size: 12px; color: var(--muted); margin-bottom: 10px; display: flex; justify-content: space-between; }
  .recent-card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px; overflow: hidden;
  }
  .recent-item {
    padding: 12px 16px; border-bottom: 1px solid var(--border); cursor: pointer;
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    transition: background 0.12s;
  }
  .recent-item:last-child { border-bottom: none; }
  .recent-item:hover { background: var(--surface2); }
  .recent-title { font-size: 13.5px; color: var(--fg); font-weight: 500; }
  .recent-sub { font-size: 11.5px; color: var(--muted); font-family: var(--mono); margin-top: 2px; }

  /* State 2: Codex Cloud Split Detail View (Left Timeline 38% | Right Diff 62%) */
  #stage-detail { flex: 1; display: none; flex-direction: column; min-height: 0; }
  .detail-topbar {
    padding: 12px 20px; border-bottom: 1px solid var(--border); background: var(--sidebar);
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  }
  .detail-title-grp { min-width: 0; flex: 1; }
  .detail-title { font-size: 15px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .detail-meta {
    margin-top: 4px; display: flex; align-items: center; flex-wrap: wrap; gap: 10px;
    font-size: 11.5px; color: var(--muted); font-family: var(--mono);
  }
  .detail-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .btn {
    background: var(--surface2); color: var(--fg); border: 1px solid var(--border);
    border-radius: 7px; padding: 6px 12px; font-size: 12px; font-weight: 500; cursor: pointer;
  }
  .btn:hover { border-color: var(--border-hi); background: #242b38; }
  .btn.primary { background: var(--fg); color: #0c0e12; border-color: var(--fg); font-weight: 600; }
  .btn.danger { background: var(--red-bg); color: #ff7b72; border-color: rgba(248,81,73,0.5); font-weight: 600; }
  .btn.danger:hover { background: rgba(248,81,73,0.3); color: #ffffff; }
  .btn.sm { padding: 3px 8px; font-size: 11px; }

  .split-body { flex: 1; display: grid; grid-template-columns: 38% 62%; min-height: 0; }
  .pane { display: flex; flex-direction: column; min-height: 0; min-width: 0; }
  .pane-left { border-right: 1px solid var(--border); background: var(--bg); }
  .pane-right { background: #090b0f; }
  .pane-hdr {
    padding: 10px 16px; border-bottom: 1px solid var(--border); background: var(--sidebar);
    display: flex; align-items: center; justify-content: space-between; font-size: 12px; color: var(--fg2); font-weight: 600;
  }
  .pane-scroll { flex: 1; overflow-y: auto; padding: 14px 16px; }

  /* Left Execution Timeline */
  .tl-item {
    position: relative; padding: 0 0 14px 20px; border-left: 1.5px solid var(--border); margin-left: 6px;
  }
  .tl-item:last-child { border-left-color: transparent; padding-bottom: 4px; }
  .tl-dot {
    position: absolute; left: -5.5px; top: 3px; width: 10px; height: 10px; border-radius: 50%;
    background: var(--border-hi); border: 2px solid var(--bg);
  }
  .tl-item.ok .tl-dot { background: #56d364; }
  .tl-item.info .tl-dot { background: var(--cyan); }
  .tl-item.warn .tl-dot { background: var(--amber); }
  .tl-item.err .tl-dot { background: var(--red); }
  .tl-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .tl-type { font-family: var(--mono); font-size: 11.5px; color: var(--fg); font-weight: 600; }
  .tl-time { font-family: var(--mono); font-size: 10.5px; color: var(--muted); }
  .tl-desc { font-size: 12px; color: var(--muted); margin-top: 3px; word-break: break-word; }

  /* Right GitHub-PR Style Diff Viewer */
  .diff-file {
    border: 1px solid var(--border); border-radius: 9px; overflow: hidden; margin-bottom: 14px; background: var(--bg);
  }
  .diff-file-hdr {
    padding: 8px 12px; background: var(--surface); border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; font-family: var(--mono); font-size: 12px;
  }
  .diff-stats { display: flex; gap: 6px; font-size: 11.5px; font-weight: 600; }
  .stat-add { color: #56d364; }
  .stat-del { color: #ff7b72; }
  .diff-code { margin: 0; padding: 8px 0; font-family: var(--mono); font-size: 12px; overflow-x: auto; line-height: 1.5; }
  .d-line { padding: 0 12px; white-space: pre; }
  .d-line.add { background: rgba(46, 160, 67, 0.15); color: #aff5b4; }
  .d-line.del { background: rgba(248, 81, 73, 0.15); color: #ffdcd7; }
  .d-line.hunk { background: rgba(56, 189, 248, 0.08); color: #79c0ff; padding-top: 2px; padding-bottom: 2px; }
  .d-line.ctx { color: #adbac7; }

  .empty-stage {
    padding: 36px 24px; text-align: center; color: var(--muted); font-size: 13px;
    border: 1px dashed var(--border); border-radius: 10px; background: var(--surface);
  }
  .raw-pre {
    margin: 0; font-family: var(--mono); font-size: 11.5px; color: var(--fg2);
    white-space: pre-wrap; word-break: break-word;
  }

  /* View 2: Full-Screen SWE-bench 51-Task Benchmark Board */
  #view-bench { flex: 1; display: none; flex-direction: column; min-height: 0; padding: 20px 28px; overflow-y: auto; }
  .bench-wrap { max-width: 1360px; width: 100%; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
  .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
  .kpi-card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }
  .kpi-card .k { font-size: 12px; color: var(--muted); }
  .kpi-card .v { font-size: 20px; font-weight: 700; font-family: var(--mono); margin-top: 6px; }
  .kpi-card .s { font-size: 11.5px; color: var(--muted); font-family: var(--mono); margin-top: 4px; }
  .bench-card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
  .filter-bar { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; align-items: center; }
  .chip {
    padding: 5px 12px; font-size: 12px; border-radius: 999px; background: var(--surface2);
    color: var(--muted); border: 1px solid var(--border); cursor: pointer;
  }
  .chip.active { background: var(--fg); color: #0c0e12; border-color: var(--fg); font-weight: 600; }
  .search-in {
    margin-left: auto; background: var(--bg); color: var(--fg); border: 1px solid var(--border);
    border-radius: 7px; padding: 5px 10px; font-size: 12px; font-family: var(--mono); width: 230px; outline: none;
  }
  .bench-table { width: 100%; border-collapse: collapse; font-family: var(--mono); font-size: 12px; }
  .bench-table th, .bench-table td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
  .bench-table th { color: var(--muted); font-size: 11px; background: var(--surface2); position: sticky; top: 0; }
  .pass { color: #56d364; font-weight: 600; }
  .reset-pass { color: #58a6ff; font-weight: 600; }
  .fail { color: #ff7b72; }

  #toast {
    position: fixed; right: 22px; bottom: 22px; padding: 10px 16px; border-radius: 9px;
    background: var(--surface2); color: var(--fg); border: 1px solid var(--border-hi); font-size: 13px;
    box-shadow: 0 10px 28px rgba(0,0,0,0.5); display: none; z-index: 60;
  }
  @media (max-width: 1024px) {
    aside { width: 220px; }
    .split-body { grid-template-columns: 1fr; }
    .kpi-grid { grid-template-columns: 1fr 1fr; }
  }
</style>
</head>
<body>

<header>
  <div class="nav-left">
    <div class="logo">AR</div>
    <span class="brand-title">AgentRun</span>
    <span class="brand-sub">Codex Cloud</span>
  </div>

  <div class="nav-tabs">
    <button class="nav-tab active" id="nav-ws" onclick="switchView('workspace')">工作台</button>
    <button class="nav-tab" id="nav-bm" onclick="switchView('bench')">51 题 SWE-bench 评测总榜</button>
  </div>

  <div class="nav-right">
    <span class="pill" id="h-wal">SQLite: ...</span>
    <span class="pill" id="h-worker">Worker: ...</span>
    <span class="pill" id="h-containers">沙箱: ...</span>
  </div>
</header>

<!-- VIEW 1: CODEX CLOUD WORKSPACE -->
<div id="view-workspace">
  <aside>
    <div class="side-top">
      <button class="btn-new" onclick="openComposer()">＋ 新建后台任务</button>
    </div>
    <div class="side-hdr">
      <span>后台任务</span>
      <span id="run-count">0</span>
    </div>
    <div class="side-list" id="side-list"></div>
  </aside>

  <section class="stage">
    <!-- Mode A: Centered Composer (Codex Cloud Home) -->
    <div id="stage-composer">
      <div class="composer-wrap">
        <h2 class="hero-title">你想让 AgentRun 在后台修复什么代码？</h2>
        <p class="hero-sub">提交后将在本地 6/6 加固无网 Docker 沙箱中异步运行，关闭浏览器或电脑 B 也不中断。</p>

        <div class="composer-box">
          <textarea id="f-goal" placeholder="描述需要修复的 Bug 或功能需求...">修复分页边界 Bug，使公开测试与宿主机隐藏测试全部通过（禁止修改测试文件）。</textarea>
          <div class="composer-bar">
            <div class="composer-chips">
              <span class="ctx-chip" onclick="toggleAdv()" title="点击展开修改仓库路径与高级预算">
                📁 <span id="chip-repo">examples/coding_paginator/repo</span>
              </span>
              <span class="ctx-chip" onclick="toggleAdv()">
                🔒 隐藏测试 :ro
              </span>
              <span class="ctx-chip" onclick="toggleAdv()">
                ⚙ 高级配置（Key / 预算）
              </span>
            </div>
            <button class="btn-code" onclick="submitCodingJob()">开始编码 (Code) →</button>
          </div>

          <div class="adv-drawer hidden" id="adv-drawer">
            <div class="field full">
              <label>代码仓库路径（宿主机绝对路径）</label>
              <input id="f-repo" value="/mnt/d/项目目录/AgentRun/examples/coding_paginator/repo" oninput="syncRepoChip()" />
            </div>
            <div class="field full">
              <label>隐藏测试目录（宿主机只读挂载，反作弊验收，可选）</label>
              <input id="f-hidden" value="/mnt/d/项目目录/AgentRun/examples/coding_paginator/hidden_tests" />
            </div>
            <div class="field">
              <label>幂等键（Idempotency-Key，同 Key 不重复建单）</label>
              <div class="key-inline">
                <input id="f-key" value="demo-job-001" />
                <button class="btn" onclick="newRandomKey()" type="button">换新Key</button>
              </div>
            </div>
            <div class="field">
              <label>Token 预算硬上限（超限自动止损交接）</label>
              <input id="f-tokens" type="number" value="200000" />
            </div>
          </div>
        </div>
        <div class="composer-msg" id="submit-msg"></div>
      </div>

      <div class="recent-section">
        <div class="recent-hdr">
          <span>最近后台任务（点击进入 Diff 审阅与时间线）</span>
          <span>每 3 秒自动同步</span>
        </div>
        <div class="recent-card" id="recent-list">
          <div style="padding:20px;text-align:center;color:var(--muted);font-size:13px">暂无任务，请在上方输入目标点击「开始编码」</div>
        </div>
      </div>
    </div>

    <!-- Mode B: Split Task Detail View (Left Timeline | Right GitHub Diff) -->
    <div id="stage-detail">
      <div class="detail-topbar">
        <div class="detail-title-grp">
          <div class="detail-title" id="d-goal">-</div>
          <div class="detail-meta">
            <span id="d-badge" class="badge">-</span>
            <span id="d-id">-</span>
            <span id="d-lease">-</span>
            <span id="d-budget">-</span>
          </div>
        </div>
        <div class="detail-actions">
          <button id="btn-stop" class="btn danger" style="display:none" onclick="cancelSelectedRun()">■ 停止任务</button>
          <button id="btn-copy" class="btn" style="display:none" onclick="copyPatch()">复制 Patch</button>
          <button id="btn-dl" class="btn primary" style="display:none" onclick="downloadPatch()">导出 .patch</button>
          <button id="btn-del" class="btn" onclick="deleteSelectedRun()" title="删除此任务记录及产物">删除</button>
        </div>
      </div>

      <div class="split-body">
        <!-- Left 38%: Execution Log & SQLite Timeline -->
        <div class="pane pane-left">
          <div class="pane-hdr">
            <span>执行过程与 SQLite WAL 时间线</span>
            <button class="btn sm" id="btn-raw-toggle" onclick="toggleRawJson()">查看原始 JSON</button>
          </div>
          <div class="pane-scroll" id="d-timeline"></div>
        </div>

        <!-- Right 62%: GitHub-Style Code Diff Reviewer -->
        <div class="pane pane-right">
          <div class="pane-hdr">
            <span id="d-diff-hdr">代码变更审阅（Unified Diff）</span>
            <span id="d-diff-summary" style="font-family:var(--mono);font-size:11.5px"></span>
          </div>
          <div class="pane-scroll" id="d-diff-view"></div>
        </div>
      </div>
    </div>
  </section>
</div>

<!-- VIEW 2: 51-TASK SWE-BENCH BENCHMARK BOARD -->
<div id="view-bench">
  <div class="bench-wrap">
    <div>
      <h2 style="margin:0 0 4px;font-size:18px">51 题真实 SWE-bench_Verified 三组双口径消融总榜</h2>
      <div style="font-size:12.5px;color:var(--muted)" id="b-subtitle">加载中...</div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="k">C：AgentRun + CodeAtlas v0.21</div>
        <div class="v" id="b-v1" style="color:#56d364">-</div>
        <div class="s" id="b-s1">-</div>
      </div>
      <div class="kpi-card">
        <div class="k">B：独立 AgentRun（无 CodeAtlas）</div>
        <div class="v" id="b-v2" style="color:var(--cyan)">-</div>
        <div class="s" id="b-s2">-</div>
      </div>
      <div class="kpi-card">
        <div class="k">A：官方 mini-swe-agent v2.4.6</div>
        <div class="v" id="b-v3">-</div>
        <div class="s" id="b-s3">-</div>
      </div>
      <div class="kpi-card">
        <div class="k">Prompt Cache 命中率 / 容器泄漏</div>
        <div class="v" id="b-v4" style="color:var(--amber)">-</div>
        <div class="s" id="b-s4">-</div>
      </div>
    </div>

    <div class="bench-card">
      <div class="filter-bar">
        <span class="chip active" onclick="setBenchFilter('all', this)">全部 (51)</span>
        <span class="chip" onclick="setBenchFilter('django', this)">Django (39)</span>
        <span class="chip" onclick="setBenchFilter('sympy', this)">SymPy (12)</span>
        <span class="chip" onclick="setBenchFilter('ca_exclusive', this)">CodeAtlas 独占胜出 (4)</span>
        <input class="search-in" id="b-search" placeholder="搜索真题 ID..." oninput="renderBenchTable()" />
      </div>
      <div style="max-height:540px;overflow:auto;border:1px solid var(--border);border-radius:8px">
        <table class="bench-table">
          <thead>
            <tr><th>真题 ID</th><th>仓库 · 难度</th><th>A：mini-swe-agent</th><th>B：独立 AgentRun</th><th>C：AgentRun + CodeAtlas</th></tr>
          </thead>
          <tbody id="b-rows"><tr><td colspan="5" style="color:var(--muted)">正在加载评测数据...</td></tr></tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<div id="toast"></div>

<script>
let selectedRunId = null;
let showRaw = false;
let cachedRun = null;
let cachedEvents = null;
let cachedPatchRaw = '';
let cachedArtifactName = '';
let cachedRunsList = [];
let cachedBenchTasks = [];
let benchFilter = 'all';
let toastTimer = null;

const STATUS_ZH = {
  pending: '排队中',
  running: '运行中',
  succeeded: '已通过',
  failed: '已停止/失败',
  budget_exceeded: '超预算交接',
};

function esc(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function showToast(text) {
  const el = document.getElementById('toast');
  el.textContent = text;
  el.style.display = 'block';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.display = 'none'; }, 3200);
}

function switchView(view) {
  document.getElementById('view-workspace').style.display = view === 'workspace' ? 'flex' : 'none';
  document.getElementById('view-bench').style.display = view === 'bench' ? 'flex' : 'none';
  document.getElementById('nav-ws').classList.toggle('active', view === 'workspace');
  document.getElementById('nav-bm').classList.toggle('active', view === 'bench');
}

function openComposer() {
  selectedRunId = null;
  document.getElementById('stage-composer').style.display = 'flex';
  document.getElementById('stage-detail').style.display = 'none';
  renderSideAndRecent();
}

function toggleAdv() {
  document.getElementById('adv-drawer').classList.toggle('hidden');
}

function syncRepoChip() {
  const val = document.getElementById('f-repo').value.trim();
  const parts = val.split('/').filter(Boolean);
  document.getElementById('chip-repo').textContent = parts.slice(-3).join('/') || '未选择仓库';
}

function newRandomKey() {
  document.getElementById('f-key').value = 'demo-job-' + Math.floor(100 + Math.random() * 900);
}

function toggleRawJson() {
  showRaw = !showRaw;
  document.getElementById('btn-raw-toggle').textContent = showRaw ? '返回时间线' : '查看原始 JSON';
  renderTimelinePane();
}

async function copyPatch() {
  if (!cachedPatchRaw) return;
  try {
    await navigator.clipboard.writeText(cachedPatchRaw);
    showToast('已复制 Patch 到剪贴板');
  } catch (e) {
    showToast('复制失败，请点击导出 .patch');
  }
}

function downloadPatch() {
  if (!selectedRunId || !cachedArtifactName) return;
  window.open('/runs/' + encodeURIComponent(selectedRunId) + '/artifacts/' + encodeURIComponent(cachedArtifactName), '_blank');
}

async function cancelRun(runId, ev) {
  if (ev) ev.stopPropagation();
  const r = await fetch('/runs/' + encodeURIComponent(runId) + '/cancel', { method: 'POST' });
  const body = await r.json();
  if (!r.ok) {
    showToast('停止失败: ' + (body.detail || r.status));
    return;
  }
  const nReaped = (body.reaped_containers || []).length;
  showToast(`已停止 ${runId}（围栏升至 e${body.lease_epoch}，收割 ${nReaped} 个容器）`);
  await refreshAll();
}

function cancelSelectedRun() {
  if (selectedRunId) cancelRun(selectedRunId);
}

async function deleteRun(runId, ev) {
  if (ev) ev.stopPropagation();
  const r = await fetch('/runs/' + encodeURIComponent(runId), { method: 'DELETE' });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    showToast('删除失败: ' + (body.detail || r.status));
    return;
  }
  if (selectedRunId === runId) {
    openComposer();
  }
  showToast(`已删除任务 ${runId}`);
  await refreshAll();
}

function deleteSelectedRun() {
  if (selectedRunId) deleteRun(selectedRunId);
}

async function refreshHealth() {
  const r = await fetch('/health');
  const h = await r.json();
  const wal = document.getElementById('h-wal');
  wal.textContent = 'SQLite: ' + h.journal_mode.toUpperCase();
  wal.className = 'pill ' + (h.journal_mode === 'wal' ? 'ok' : 'warn');

  const wk = h.auto_worker || {};
  const wkEl = document.getElementById('h-worker');
  if (wk.enabled) {
    if (wk.active_run_id) {
      wkEl.innerHTML = `<span class="dot spin"></span>运行中: ${esc(wk.active_run_id.slice(0, 12))}`;
      wkEl.className = 'pill info';
    } else {
      const caTag = wk.codeatlas_url ? ' + CodeAtlas' : '';
      wkEl.innerHTML = `<span class="dot"></span>Worker 就绪 (${esc((wk.model || 'LLM') + caTag)})`;
      wkEl.className = 'pill ok';
    }
  } else {
    wkEl.textContent = 'Worker: 未启用';
    wkEl.className = 'pill warn';
  }

  const c = document.getElementById('h-containers');
  c.textContent = '沙箱容器: ' + h.managed_containers;
  c.className = 'pill ' + (h.managed_containers === 0 ? 'ok' : 'warn');
}

function renderSideAndRecent() {
  document.getElementById('run-count').textContent = cachedRunsList.length;
  const side = document.getElementById('side-list');
  const recent = document.getElementById('recent-list');
  side.innerHTML = '';
  if (!cachedRunsList.length) {
    recent.innerHTML = '<div style="padding:22px;text-align:center;color:var(--muted);font-size:13px">暂无后台任务，请在上方点击「开始编码」派发第一个任务</div>';
    return;
  }
  recent.innerHTML = '';
  for (const item of cachedRunsList) {
    const label = STATUS_ZH[item.status] || item.status;
    const isAct = item.status === 'pending' || item.status === 'running';
    const stopBtn = isAct
      ? `<button class="btn danger sm" onclick="cancelRun('${esc(item.run_id)}', event)">停止</button>`
      : '';
    const delBtn = `<button class="btn sm" onclick="deleteRun('${esc(item.run_id)}', event)" title="删除任务">×</button>`;

    const el = document.createElement('div');
    el.className = 'task-row' + (item.run_id === selectedRunId ? ' active' : '');
    el.onclick = () => selectRun(item.run_id);
    el.innerHTML = `
      <div class="task-row-top">
        <span class="task-row-meta">${esc(item.run_id)}</span>
        <div style="display:flex;align-items:center;gap:4px">
          ${stopBtn}
          <span class="badge st-${esc(item.status)}">${esc(label)}</span>
          ${delBtn}
        </div>
      </div>
      <div class="task-row-title">${esc(item.goal)}</div>
    `;
    side.appendChild(el);

    const ri = document.createElement('div');
    ri.className = 'recent-item';
    ri.onclick = () => selectRun(item.run_id);
    ri.innerHTML = `
      <div style="min-width:0;flex:1">
        <div class="recent-title">${esc(item.goal)}</div>
        <div class="recent-sub">${esc(item.run_id)} · Key: ${esc(item.request_key || '无')} · ${(item.updated_at || '').slice(11, 19)} UTC</div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-shrink:0">
        ${stopBtn}
        <span class="badge st-${esc(item.status)}">${esc(label)}</span>
        <button class="btn sm" onclick="deleteRun('${esc(item.run_id)}', event)">删除</button>
      </div>
    `;
    recent.appendChild(ri);
  }
}

async function refreshRuns() {
  const r = await fetch('/runs');
  const data = await r.json();
  cachedRunsList = data.runs || [];
  renderSideAndRecent();
}

function summarizeEvent(ev) {
  const p = ev.payload || {};
  const t = ev.event_type;
  if (t === 'llm_turn_recorded') {
    const calls = (p.tool_calls || []).map(c => c.tool_name).join(', ') || '思考完成';
    const u = p.usage || {};
    const hit = u.prompt_tokens ? Math.round((u.cached_tokens || 0) * 100 / u.prompt_tokens) : 0;
    return { cls: 'info', title: `第 ${p.turn ?? '?'} 轮推理 · ${calls}`, desc: `本轮 ${u.total_tokens ?? 0} tokens（KV-Cache 命中 ${hit}%）` };
  }
  if (t === 'coding_tool_result_recorded') {
    const tr = p.tool_result || {};
    return {
      cls: tr.ok ? 'ok' : 'warn',
      title: `执行工具 ${tr.tool_name} (${tr.duration_ms ?? 0} ms)`,
      desc: tr.ok ? '执行成功' : `${tr.error_code || 'ERROR'}: ${String(tr.error_message || '').slice(0, 120)}`
    };
  }
  if (t === 'coding_verification_passed' || t === 'run_succeeded') {
    return { cls: 'ok', title: '宿主机反作弊隐藏测试验收通过', desc: `变更源码: ${(p.changed_files || []).join(', ') || '已原子发布'}` };
  }
  if (t === 'run_cancelled') {
    return { cls: 'err', title: '任务已手动停止', desc: `${p.reason || ''} · 围栏升至 e${p.new_lease_epoch}` };
  }
  if (t === 'budget_exceeded') {
    return { cls: 'warn', title: '触发硬预算止损交接', desc: `原因: ${p.reason || ''} · 已保存 HANDOFF.md 与 wip.patch` };
  }
  if (t === 'coding_tool_call_healed') {
    return { cls: 'warn', title: '断电自愈（闭合悬空 tool_call）', desc: '已自动补齐中断工具响应，防 API 400 死锁' };
  }
  if (t === 'coding_run_configured') {
    return { cls: 'info', title: '绑定目标代码仓库', desc: String(p.original_repo || '') };
  }
  if (t === 'codeatlas_indexed') {
    if (p.error) {
      return { cls: 'warn', title: 'CodeAtlas 索引跳过', desc: String(p.error).slice(0, 120) };
    }
    return { cls: 'ok', title: 'CodeAtlas 代码检索索引就绪', desc: `${p.url || ''} · 文件数: ${p.files ?? '-'}` };
  }
  return { cls: '', title: t, desc: JSON.stringify(p).slice(0, 110) };
}

function renderTimelinePane() {
  const box = document.getElementById('d-timeline');
  if (showRaw) {
    box.innerHTML = `<pre class="raw-pre">${esc(JSON.stringify(cachedRun, null, 2))}</pre>`;
    return;
  }
  const evs = (cachedEvents && cachedEvents.events) || [];
  if (!evs.length) {
    box.innerHTML = '<div class="empty-stage">等待后台 Worker 接单...</div>';
    return;
  }
  box.innerHTML = evs.map(ev => {
    const s = summarizeEvent(ev);
    const ts = (ev.created_at || '').slice(11, 19);
    return `
      <div class="tl-item ${s.cls}">
        <span class="tl-dot"></span>
        <div class="tl-head">
          <span class="tl-type">${esc(s.title)}</span>
          <span class="tl-time">${esc(ts)}</span>
        </div>
        <div class="tl-desc">${esc(s.desc)}</div>
      </div>
    `;
  }).join('');
}

function renderGithubDiff(patchText) {
  const lines = patchText.split('\\n');
  const files = [];
  let cur = null;
  for (const ln of lines) {
    if (ln.startsWith('diff --git ')) {
      const m = ln.match(/diff --git a\\/(.+?) b\\/(.+)/);
      cur = { name: m ? m[2] : ln.slice(11), lines: [], adds: 0, dels: 0 };
      files.push(cur);
      continue;
    }
    if (!cur) continue;
    if (ln.startsWith('--- ') || ln.startsWith('+++ ') || ln.startsWith('new file mode') || ln.startsWith('deleted file mode')) {
      continue;
    }
    if (ln.startsWith('+')) cur.adds++;
    else if (ln.startsWith('-')) cur.dels++;
    cur.lines.push(ln);
  }
  if (!files.length) {
    return { html: `<pre class="raw-pre">${esc(patchText)}</pre>`, totalAdd: 0, totalDel: 0, fileCount: 0 };
  }
  let totalAdd = 0, totalDel = 0;
  const html = files.map(f => {
    totalAdd += f.adds; totalDel += f.dels;
    const body = f.lines.map(l => {
      let cls = 'ctx';
      if (l.startsWith('@@')) cls = 'hunk';
      else if (l.startsWith('+')) cls = 'add';
      else if (l.startsWith('-')) cls = 'del';
      return `<div class="d-line ${cls}">${esc(l)}</div>`;
    }).join('');
    return `
      <div class="diff-file">
        <div class="diff-file-hdr">
          <span>📄 ${esc(f.name)}</span>
          <span class="diff-stats"><span class="stat-add">+${f.adds}</span><span class="stat-del">-${f.dels}</span></span>
        </div>
        <div class="diff-code">${body}</div>
      </div>
    `;
  }).join('');
  return { html, totalAdd, totalDel, fileCount: files.length };
}

async function loadSelectedDetail() {
  if (!selectedRunId) return;
  const [rRun, rEv] = await Promise.all([
    fetch('/runs/' + encodeURIComponent(selectedRunId)),
    fetch('/runs/' + encodeURIComponent(selectedRunId) + '/events'),
  ]);
  if (!rRun.ok) return;
  cachedRun = await rRun.json();
  cachedEvents = await rEv.json();

  document.getElementById('stage-composer').style.display = 'none';
  document.getElementById('stage-detail').style.display = 'flex';
  document.getElementById('d-goal').textContent = cachedRun.goal;
  const badge = document.getElementById('d-badge');
  badge.className = 'badge st-' + cachedRun.status;
  badge.textContent = STATUS_ZH[cachedRun.status] || cachedRun.status;
  document.getElementById('d-id').textContent = cachedRun.run_id;
  document.getElementById('d-lease').textContent = `Worker: ${cachedRun.lease_owner || '空闲'} · 围栏 e${cachedRun.lease_epoch ?? 0}`;
  const b = cachedRun.budget || {};
  document.getElementById('d-budget').textContent = `步数 ${b.used_calls ?? 0}/${b.max_calls ?? '-'} · Token ${b.used_tokens ?? 0}/${b.max_tokens ?? '∞'}`;

  const isAct = cachedRun.status === 'pending' || cachedRun.status === 'running';
  document.getElementById('btn-stop').style.display = isAct ? 'inline-block' : 'none';

  renderTimelinePane();

  cachedPatchRaw = '';
  cachedArtifactName = '';
  for (const cand of ['solution.patch', 'HANDOFF.md', 'summary.md']) {
    const res = await fetch('/runs/' + encodeURIComponent(selectedRunId) + '/artifacts/' + cand);
    if (res.ok) {
      cachedArtifactName = cand;
      cachedPatchRaw = await res.text();
      break;
    }
  }

  const diffBox = document.getElementById('d-diff-view');
  const diffHdr = document.getElementById('d-diff-hdr');
  const diffSum = document.getElementById('d-diff-summary');
  const hasPatch = cachedArtifactName === 'solution.patch' && cachedPatchRaw.trim().length > 0;
  document.getElementById('btn-copy').style.display = cachedPatchRaw ? 'inline-block' : 'none';
  document.getElementById('btn-dl').style.display = cachedArtifactName ? 'inline-block' : 'none';

  if (hasPatch) {
    const parsed = renderGithubDiff(cachedPatchRaw);
    diffHdr.textContent = `代码变更审阅（${parsed.fileCount} 个文件）`;
    diffSum.innerHTML = `<span class="stat-add">+${parsed.totalAdd}</span> <span class="stat-del">-${parsed.totalDel}</span>`;
    diffBox.innerHTML = parsed.html;
  } else if (cachedPatchRaw) {
    diffHdr.textContent = `交付文档（${cachedArtifactName}）`;
    diffSum.textContent = '';
    diffBox.innerHTML = `<div class="diff-file" style="padding:14px"><pre class="raw-pre">${esc(cachedPatchRaw)}</pre></div>`;
  } else if (cachedRun.status === 'running') {
    diffHdr.textContent = '代码变更审阅（Unified Diff）';
    diffSum.textContent = '执行中...';
    diffBox.innerHTML = '<div class="empty-stage">⚡ 后台 Worker 正在 --network none 无网 Docker 沙箱中自主定位、修改并验证代码，完成后将在此直接展示 GitHub 风格红绿 Diff...</div>';
  } else if (cachedRun.error) {
    diffHdr.textContent = '任务状态说明';
    diffSum.textContent = '';
    diffBox.innerHTML = `<div class="empty-stage" style="border-color:rgba(248,81,73,0.45);color:#ff7b72">${esc(cachedRun.error)}</div>`;
  } else {
    diffHdr.textContent = '代码变更审阅（Unified Diff）';
    diffSum.textContent = '';
    diffBox.innerHTML = '<div class="empty-stage">任务排队中，等待后台 Worker 领单执行...</div>';
  }
}

async function selectRun(runId) {
  selectedRunId = runId;
  renderSideAndRecent();
  await loadSelectedDetail();
}

async function submitCodingJob() {
  const msg = document.getElementById('submit-msg');
  const repo_dir = document.getElementById('f-repo').value.trim();
  const hidden_tests_dir = document.getElementById('f-hidden').value.trim() || null;
  const goal = document.getElementById('f-goal').value.trim();
  const key = document.getElementById('f-key').value.trim() || null;
  const max_tokens = parseInt(document.getElementById('f-tokens').value, 10) || null;
  const headers = {'Content-Type': 'application/json'};
  if (key) headers['Idempotency-Key'] = key;
  const resp = await fetch('/coding-runs', {
    method: 'POST',
    headers,
    body: JSON.stringify({repo_dir, hidden_tests_dir, goal, max_tokens}),
  });
  const body = await resp.json();
  if (!resp.ok) {
    msg.textContent = '提交失败: ' + (body.detail || resp.status);
    return;
  }
  const tag = body.created ? '已派发后台任务 ' : '幂等命中（已存在）';
  showToast(`${tag}${body.run_id}`);
  msg.textContent = '';
  await refreshRuns();
  await selectRun(body.run_id);
}

function setBenchFilter(mode, el) {
  benchFilter = mode;
  document.querySelectorAll('.chip').forEach(c => c.classList.remove('active'));
  if (el) el.classList.add('active');
  renderBenchTable();
}

function renderBenchTable() {
  const q = (document.getElementById('b-search').value || '').trim().toLowerCase();
  const tbody = document.getElementById('b-rows');
  tbody.innerHTML = '';
  const filtered = cachedBenchTasks.filter(t => {
    if (q && !(t.instance_id || '').toLowerCase().includes(q)) return false;
    if (benchFilter === 'django') return (t.repo || '').includes('django');
    if (benchFilter === 'sympy') return (t.repo || '').includes('sympy');
    if (benchFilter === 'ca_exclusive') {
      return (t.agentrun_codeatlas || {}).passed && !(t.agentrun || {}).passed && !(t.miniswe || {}).passed;
    }
    return true;
  });
  for (const t of filtered) {
    const m = t.miniswe || {};
    const b = t.agentrun || {};
    const c = t.agentrun_codeatlas || {};
    const mCls = m.passed ? (m.strict_ci_passed === false ? 'reset-pass' : 'pass') : 'fail';
    const mTxt = m.passed
      ? (m.strict_ci_passed === false ? `PASS* (${m.steps ?? 0}步)` : `PASS (${m.steps ?? 0}步)`)
      : `FAIL (${m.steps ?? 0}步)`;
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${esc(t.instance_id)}</td>
      <td style="color:var(--muted)">${esc((t.repo || '').split('/')[0])} · ${esc(t.difficulty || '')}</td>
      <td class="${mCls}">${mTxt}</td>
      <td class="${b.passed ? 'pass' : 'fail'}">${b.passed ? 'PASS' : 'FAIL'} (${b.turns ?? 0}步)</td>
      <td class="${c.passed ? 'pass' : 'fail'}">${c.passed ? 'PASS' : 'FAIL'} (${c.turns ?? 0}步 · RAG×${c.codeatlas_calls ?? 0})</td>
    `;
    tbody.appendChild(tr);
  }
}

async function refreshBenchmark() {
  const r = await fetch('/benchmark-status');
  const data = await r.json();
  if (!data.available || !data.report) return;
  const rep = data.report;
  const n = rep.total_tasks || 0;
  if (data.kind === 'swebench_abc') {
    const sm = rep.summary || {};
    const ms = sm.miniswe || {};
    const ar = sm.agentrun || {};
    const ca = sm.agentrun_codeatlas || {};
    const dj = (rep.repo_breakdown || {})['django/django'] || {};
    const djCaPct = dj.total ? ((dj.agentrun_codeatlas_passed / dj.total) * 100).toFixed(1) : '0.0';

    document.getElementById('b-subtitle').textContent =
      `模型: ${rep.model}（DeepSeek-V4.1-Flash） · 步数上限: ${rep.max_steps} · 普林斯顿官方口径 + 严格 CI 零污染双审计`;
    document.getElementById('b-v1').textContent = `${ca.passed ?? 0}/${n} (${ca.pass_rate_pct ?? 0}%)`;
    document.getElementById('b-s1').textContent = `Django ${dj.agentrun_codeatlas_passed ?? 0}/${dj.total ?? 0} (${djCaPct}%) · ${ca.total_codeatlas_calls ?? 0} 次检索`;
    document.getElementById('b-v2').textContent = `${ar.passed ?? 0}/${n} (${ar.pass_rate_pct ?? 0}%)`;
    document.getElementById('b-s2').textContent = `严格 CI ${ar.strict_ci_pass_rate_pct ?? ar.pass_rate_pct ?? 0}% · 均步 ${ar.avg_steps_passed ?? 0}`;
    document.getElementById('b-v3').textContent = `${ms.passed ?? 0}/${n} (${ms.pass_rate_pct ?? 0}%)`;
    document.getElementById('b-s3').textContent = `严格 CI ${ms.strict_ci_pass_rate_pct ?? 0}% · ${ms.test_patch_conflicts ?? 0} 次测试冲突`;
    document.getElementById('b-v4').textContent = `${ca.prompt_cache_hit_pct ?? 0}% / ${rep.leaked_containers ?? 0} 泄漏`;
    document.getElementById('b-s4').textContent = `B组缓存 ${ar.prompt_cache_hit_pct ?? 0}% · A组缓存 ${ms.prompt_cache_hit_pct ?? 0}%`;

    cachedBenchTasks = rep.tasks || [];
    renderBenchTable();
  }
}

async function refreshAll() {
  await Promise.all([refreshHealth(), refreshRuns(), refreshBenchmark(), loadSelectedDetail()]);
}

syncRepoChip();
refreshAll();
setInterval(refreshAll, 3000);
</script>
</body>
</html>
"""
