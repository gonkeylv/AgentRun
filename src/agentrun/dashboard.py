"""Self-contained dark-theme Chinese Mini Codex Cloud Web Dashboard (zero CDN dependencies)."""
# ruff: noqa: E501

from __future__ import annotations

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>AgentRun Control Plane — Mini Codex Cloud 控制台</title>
<style>
  :root {
    --bg: #0b0f14; --panel: #131922; --panel2: #1a222d; --border: #273242;
    --fg: #e6edf3; --muted: #8b949e; --cyan: #2ea8ff; --green: #2ea043;
    --amber: #d29922; --red: #f85149; --purple: #a371f7;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "PingFang SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--fg); line-height: 1.5; }
  header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
           padding: 14px 24px; background: rgba(19, 25, 34, 0.96); border-bottom: 1px solid var(--border);
           position: sticky; top: 0; z-index: 20; backdrop-filter: blur(8px); }
  .brand { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  .brand h1 { margin: 0; font-size: 18px; letter-spacing: 0.2px; }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; background: #56d364; }
  .dot.pulse { animation: pulse 1.4s infinite; background: var(--cyan); }
  @keyframes pulse { 0% { opacity: 1; transform: scale(1); } 50% { opacity: 0.4; transform: scale(1.25); } 100% { opacity: 1; transform: scale(1); } }
  .pill { font-size: 12px; padding: 3px 10px; border-radius: 999px; border: 1px solid var(--border);
          background: var(--panel2); color: var(--muted); font-family: var(--mono); display: inline-flex; align-items: center; }
  .pill.ok { color: #56d364; border-color: #238636; background: rgba(46,160,67,0.1); }
  .pill.warn { color: var(--amber); border-color: #9e6a03; background: rgba(210,153,34,0.1); }
  .pill.info { color: var(--cyan); border-color: #1f6feb; background: rgba(46,168,255,0.1); }
  main { display: grid; grid-template-columns: 390px 1fr; gap: 18px; padding: 18px 24px;
         max-width: 1560px; margin: 0 auto; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
          padding: 16px; box-shadow: 0 4px 16px rgba(0, 0, 0, 0.22); }
  .card h2 { margin: 0 0 12px 0; font-size: 14px; letter-spacing: 0.3px; color: #f0f6fc;
             display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .hint { font-size: 11px; color: var(--muted); font-weight: 400; }
  label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
  input, textarea { width: 100%; background: var(--bg); color: var(--fg); border: 1px solid var(--border);
                    border-radius: 7px; padding: 8px 10px; font-family: var(--mono); font-size: 12px; transition: border-color 0.15s; }
  input:focus, textarea:focus { outline: none; border-color: var(--cyan); }
  textarea { min-height: 58px; resize: vertical; font-family: inherit; }
  .row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .btn-row { display: flex; gap: 8px; margin-top: 12px; }
  button { background: var(--cyan); color: #051019; border: none; border-radius: 7px;
           padding: 8px 14px; font-weight: 600; cursor: pointer; font-size: 13px; transition: all 0.15s; }
  button.secondary { background: var(--panel2); color: var(--fg); border: 1px solid var(--border); }
  button.danger { background: rgba(248, 81, 73, 0.16); color: #ff7b72; border: 1px solid rgba(248, 81, 73, 0.55); }
  button.danger:hover { background: rgba(248, 81, 73, 0.3); color: #ffffff; }
  button.sm { padding: 3px 9px; font-size: 11px; border-radius: 6px; }
  button:hover { filter: brightness(1.08); }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  .run-list { display: flex; flex-direction: column; gap: 8px; max-height: 440px; overflow-y: auto; }
  .run-item { padding: 10px 12px; border: 1px solid var(--border); border-radius: 9px;
              background: var(--panel2); cursor: pointer; transition: border-color 0.15s, background 0.15s; }
  .run-item:hover, .run-item.active { border-color: var(--cyan); background: #1e2836; }
  .run-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
  .run-id { font-family: var(--mono); font-size: 12px; color: var(--cyan); }
  .run-actions { display: flex; align-items: center; gap: 6px; }
  .badge { font-size: 11px; padding: 2px 8px; border-radius: 999px; font-family: var(--mono); font-weight: 600; }
  .st-succeeded { background: rgba(46,160,67,0.18); color: #56d364; }
  .st-running, .st-pending { background: rgba(46,168,255,0.18); color: var(--cyan); }
  .st-budget_exceeded { background: rgba(210,153,34,0.2); color: var(--amber); }
  .st-failed { background: rgba(248,81,73,0.2); color: var(--red); }
  .run-goal { font-size: 12px; color: var(--muted); margin-top: 5px; white-space: nowrap;
              overflow: hidden; text-overflow: ellipsis; }
  .detail-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px; }
  .kpi { background: var(--panel2); border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px; }
  .kpi .k { font-size: 11px; color: var(--muted); }
  .kpi .v { font-size: 15px; font-family: var(--mono); margin-top: 4px; font-weight: 600; }
  .kpi .sub { font-size: 11px; color: var(--muted); margin-top: 2px; font-family: var(--mono); }
  .tabs { display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; align-items: center; justify-content: space-between; }
  .tab-group { display: flex; gap: 8px; }
  .tab { margin-top: 0; padding: 6px 12px; font-size: 12px; background: var(--panel2);
         color: var(--muted); border: 1px solid var(--border); }
  .tab.active { background: var(--cyan); color: #051019; border-color: var(--cyan); }
  .filter-bar { display: flex; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; align-items: center; }
  .chip { padding: 4px 10px; font-size: 11px; border-radius: 999px; background: var(--panel2);
          color: var(--muted); border: 1px solid var(--border); cursor: pointer; }
  .chip.active { background: rgba(46,168,255,0.18); color: var(--cyan); border-color: var(--cyan); }
  .filter-search { max-width: 210px; padding: 4px 9px; font-size: 11px; margin-left: auto; }
  pre { margin: 0; background: #090d12; border: 1px solid var(--border); border-radius: 9px;
        padding: 12px; overflow: auto; max-height: 410px; font-family: var(--mono); font-size: 12px; }
  .timeline { background: #090d12; border: 1px solid var(--border); border-radius: 9px;
              padding: 10px 12px; overflow: auto; max-height: 410px; display: flex; flex-direction: column; gap: 7px; }
  .ev-row { display: grid; grid-template-columns: 70px 190px 1fr; gap: 10px; font-size: 12px;
            padding: 6px 8px; border-radius: 6px; background: rgba(26,34,45,0.65); border-left: 3px solid var(--border); }
  .ev-row.ok { border-left-color: #56d364; }
  .ev-row.warn { border-left-color: var(--amber); }
  .ev-row.err { border-left-color: var(--red); }
  .ev-row.info { border-left-color: var(--cyan); }
  .ev-ts { font-family: var(--mono); color: var(--muted); font-size: 11px; }
  .ev-type { font-family: var(--mono); color: #79c0ff; font-size: 11px; font-weight: 600; word-break: break-all; }
  .ev-desc { color: var(--fg); font-size: 12px; word-break: break-word; }
  .diff-add { color: #56d364; }
  .diff-del { color: #ff7b72; }
  .diff-hdr { color: #79c0ff; font-weight: 600; }
  .msg { font-size: 12px; margin-top: 8px; font-family: var(--mono); color: var(--amber); min-height: 18px; }
  .bench-table { width: 100%; border-collapse: collapse; font-family: var(--mono); font-size: 12px; }
  .bench-table th, .bench-table td { padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; }
  .bench-table th { color: var(--muted); font-size: 11px; position: sticky; top: 0; background: var(--panel2); }
  .pass { color: #56d364; font-weight: 600; }
  .reset-pass { color: #58a6ff; font-weight: 600; }
  .fail { color: #ff7b72; }
  #toast { position: fixed; right: 22px; bottom: 22px; padding: 10px 16px; border-radius: 8px;
           background: #1f2937; color: #f0f6fc; border: 1px solid var(--cyan); font-size: 13px;
           box-shadow: 0 8px 24px rgba(0,0,0,0.45); display: none; z-index: 50; }
  @media (max-width: 980px) { main { grid-template-columns: 1fr; } .detail-grid { grid-template-columns: 1fr 1fr; } }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>AgentRun Control Plane</h1>
    <span class="pill info">Mini Codex Cloud</span>
    <span class="pill" id="h-wal">SQLite: 检测中...</span>
    <span class="pill" id="h-worker">后台 Worker: 检测中...</span>
    <span class="pill" id="h-active">排队/运行中: ...</span>
    <span class="pill" id="h-containers">活跃沙箱容器: ...</span>
  </div>
  <div>
    <button class="secondary" onclick="refreshAll()">立即刷新</button>
  </div>
</header>

<main>
  <section style="display:flex;flex-direction:column;gap:16px">
    <div class="card">
      <h2>派发后台修 Bug 任务 <span class="hint">幂等入队 · 自动拉起沙箱</span></h2>
      <label>代码仓库路径（宿主机绝对路径）</label>
      <input id="f-repo" value="/mnt/d/项目目录/AgentRun/examples/coding_paginator/repo" />
      <label>隐藏测试目录（宿主机 :ro 只读反作弊验收，可选）</label>
      <input id="f-hidden" value="/mnt/d/项目目录/AgentRun/examples/coding_paginator/hidden_tests" />
      <label>修复目标描述</label>
      <textarea id="f-goal">修复分页边界 Bug，使公开测试与宿主机隐藏测试全部通过（禁止修改测试文件）。</textarea>
      <div class="row">
        <div>
          <label>幂等键（Idempotency-Key）</label>
          <input id="f-key" value="demo-job-001" />
        </div>
        <div>
          <label>Token 预算硬上限</label>
          <input id="f-tokens" type="number" value="200000" />
        </div>
      </div>
      <div class="btn-row">
        <button onclick="submitCodingJob()" style="flex:1">提交幂等任务</button>
        <button class="secondary" onclick="newRandomKey()">换一个新 Key</button>
      </div>
      <div class="msg" id="submit-msg"></div>
    </div>

    <div class="card">
      <h2>任务队列 (<span id="run-count">0</span>) <span class="hint">每 3 秒自动同步 · 支持随时停止</span></h2>
      <div class="run-list" id="run-list"></div>
    </div>
  </section>

  <section style="display:flex;flex-direction:column;gap:16px">
    <div class="card" id="bench-card">
      <h2 id="b-title">51 题真实 SWE-bench_Verified 三组双口径消融总榜 <span class="hint" id="b-subtitle">加载中...</span></h2>
      <div class="detail-grid" style="margin-bottom:10px">
        <div class="kpi">
          <div class="k">C: AgentRun + CodeAtlas</div>
          <div class="v" id="b-v1" style="color:#56d364">-</div>
          <div class="sub" id="b-s1">-</div>
        </div>
        <div class="kpi">
          <div class="k">B: 独立 AgentRun</div>
          <div class="v" id="b-v2" style="color:var(--cyan)">-</div>
          <div class="sub" id="b-s2">-</div>
        </div>
        <div class="kpi">
          <div class="k">A: 官方 mini-swe-agent</div>
          <div class="v" id="b-v3">-</div>
          <div class="sub" id="b-s3">-</div>
        </div>
        <div class="kpi">
          <div class="k">Prompt Cache / 容器泄漏</div>
          <div class="v" id="b-v4" style="color:var(--amber)">-</div>
          <div class="sub" id="b-s4">-</div>
        </div>
      </div>
      <div class="filter-bar">
        <span class="chip active" onclick="setBenchFilter('all', this)">全部 (51)</span>
        <span class="chip" onclick="setBenchFilter('django', this)">Django (39)</span>
        <span class="chip" onclick="setBenchFilter('sympy', this)">SymPy (12)</span>
        <span class="chip" onclick="setBenchFilter('ca_exclusive', this)">CodeAtlas 独占胜出 (4)</span>
        <input class="filter-search" id="b-search" placeholder="搜索真题 ID..." oninput="renderBenchTable()" />
      </div>
      <div style="max-height:230px;overflow:auto;border:1px solid var(--border);border-radius:8px">
        <table class="bench-table">
          <thead>
            <tr><th>真题 ID</th><th>仓库 / 难度</th><th>A: mini-swe</th><th>B: 独立 AgentRun</th><th>C: AgentRun+CodeAtlas</th></tr>
          </thead>
          <tbody id="b-rows"><tr><td colspan="5" style="color:var(--muted)">正在加载评测数据...</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="card" id="detail-panel">
      <h2>
        <span>任务详情与代码 Diff 显微镜 <span class="hint" id="d-runid-label">点击左侧任务查看</span></span>
        <button id="btn-stop-detail" class="danger sm" style="display:none" onclick="cancelSelectedRun()">停止当前任务</button>
      </h2>
      <div id="detail-empty" style="color:var(--muted);font-size:13px">
        在左侧点击任意一条任务，即可实时查看其 SQLite WAL 租约与 Fencing Token（lease_epoch）、Token 预算消耗、红绿高亮代码修复 Diff、可视化事件时间线，并支持随时强制停止运行中的任务。
      </div>
      <div id="detail-body" style="display:none">
        <div class="detail-grid">
          <div class="kpi"><div class="k">当前状态</div><div class="v" id="d-status">-</div></div>
          <div class="kpi"><div class="k">租约持有者 / 围栏版本</div><div class="v" id="d-lease">-</div></div>
          <div class="kpi"><div class="k">调用步数 / Token 预算</div><div class="v" id="d-budget">-</div></div>
          <div class="kpi"><div class="k">已发布交付产物</div><div class="v" id="d-artifacts" style="font-size:12px">-</div></div>
        </div>
        <div class="tabs">
          <div class="tab-group">
            <button class="tab active" onclick="showTab('patch', this)">代码修复 Diff / 总结</button>
            <button class="tab" onclick="showTab('events', this)">SQLite 事件时间线</button>
            <button class="tab" onclick="showTab('raw', this)">原始 Run JSON</button>
          </div>
        </div>
        <div id="d-view"></div>
      </div>
    </div>
  </section>
</main>
<div id="toast"></div>

<script>
let selectedRunId = null;
let currentTab = 'patch';
let cachedRun = null;
let cachedEvents = null;
let cachedArtifactText = '';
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
  toastTimer = setTimeout(() => { el.style.display = 'none'; }, 3500);
}

function newRandomKey() {
  const rnd = Math.floor(100 + Math.random() * 900);
  document.getElementById('f-key').value = 'demo-job-' + rnd;
}

function renderDiff(text) {
  return text.split('\\n').map(line => {
    const e = esc(line);
    if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff --git') || line.startsWith('@@')) {
      return '<span class="diff-hdr">' + e + '</span>';
    }
    if (line.startsWith('+')) return '<span class="diff-add">' + e + '</span>';
    if (line.startsWith('-')) return '<span class="diff-del">' + e + '</span>';
    return e;
  }).join('\\n');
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
  showToast(`已停止 ${runId}（围栏升至 e${body.lease_epoch}，已收割 ${nReaped} 个容器）`);
  await refreshAll();
}

function cancelSelectedRun() {
  if (selectedRunId) cancelRun(selectedRunId);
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
      wkEl.innerHTML = `<span class="dot pulse"></span>后台 Worker: 正在修 ${esc(wk.active_run_id)}`;
      wkEl.className = 'pill info';
    } else {
      wkEl.innerHTML = `<span class="dot"></span>后台 Worker: 自动就绪 (${esc(wk.model || 'LLM')})`;
      wkEl.className = 'pill ok';
    }
  } else {
    wkEl.textContent = '后台 Worker: 未启用（仅接单）';
    wkEl.className = 'pill warn';
  }

  document.getElementById('h-active').textContent = '排队/运行中: ' + h.pending_or_active_runs;
  const c = document.getElementById('h-containers');
  c.textContent = '活跃沙箱容器: ' + h.managed_containers;
  c.className = 'pill ' + (h.managed_containers === 0 ? 'ok' : 'warn');
}

async function refreshRuns() {
  const r = await fetch('/runs');
  const data = await r.json();
  document.getElementById('run-count').textContent = data.count;
  const list = document.getElementById('run-list');
  list.innerHTML = '';
  for (const item of data.runs) {
    const el = document.createElement('div');
    el.className = 'run-item' + (item.run_id === selectedRunId ? ' active' : '');
    el.onclick = () => selectRun(item.run_id);
    const label = STATUS_ZH[item.status] || item.status;
    const active = item.status === 'pending' || item.status === 'running';
    const stopBtn = active
      ? `<button class="danger sm" onclick="cancelRun('${esc(item.run_id)}', event)">停止</button>`
      : '';
    el.innerHTML = `
      <div class="run-top">
        <span class="run-id">${esc(item.run_id)}</span>
        <div class="run-actions">
          ${stopBtn}
          <span class="badge st-${esc(item.status)}">${esc(label)}</span>
        </div>
      </div>
      <div class="run-goal">${esc(item.goal)}</div>
    `;
    list.appendChild(el);
  }
}

function summarizeEvent(ev) {
  const p = ev.payload || {};
  const t = ev.event_type;
  if (t === 'llm_turn_recorded') {
    const calls = (p.tool_calls || []).map(c => c.tool_name).join(', ') || '(无工具调用)';
    const u = p.usage || {};
    return { cls: 'info', text: `第 ${p.turn ?? '?'} 轮模型调用 [${calls}] · 本轮 ${u.total_tokens ?? 0} tok (缓存命中 ${u.cached_tokens ?? 0})` };
  }
  if (t === 'coding_tool_result_recorded') {
    const tr = p.tool_result || {};
    return {
      cls: tr.ok ? 'ok' : 'warn',
      text: `工具 ${tr.tool_name} -> ${tr.ok ? '成功' : ('失败 ' + (tr.error_code || ''))} (${tr.duration_ms ?? 0} ms)`
    };
  }
  if (t === 'coding_verification_passed' || t === 'run_succeeded') {
    return { cls: 'ok', text: `宿主机独立反作弊验收通过！变更文件: ${(p.changed_files || []).join(', ') || '已发布'}` };
  }
  if (t === 'run_cancelled') {
    return { cls: 'err', text: `${p.reason || '已取消'}（旧状态: ${p.previous_status} -> 新围栏 e${p.new_lease_epoch}）` };
  }
  if (t === 'budget_exceeded') {
    return { cls: 'warn', text: `触发硬预算止损: ${p.reason || ''}，已保存 HANDOFF.md 与 wip.patch` };
  }
  if (t === 'coding_tool_call_healed') {
    return { cls: 'warn', text: `断电自愈：自动补齐悬空 tool_call，防止 API 400 死锁` };
  }
  return { cls: '', text: JSON.stringify(p).slice(0, 140) };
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

  document.getElementById('detail-empty').style.display = 'none';
  document.getElementById('detail-body').style.display = 'block';
  document.getElementById('d-runid-label').textContent = cachedRun.run_id;
  const isActive = cachedRun.status === 'pending' || cachedRun.status === 'running';
  document.getElementById('btn-stop-detail').style.display = isActive ? 'inline-block' : 'none';

  document.getElementById('d-status').textContent =
    (STATUS_ZH[cachedRun.status] || cachedRun.status) + ' (' + cachedRun.status + ')';
  document.getElementById('d-lease').textContent =
    (cachedRun.lease_owner || '空闲') + ' / e' + (cachedRun.lease_epoch ?? 0);
  const b = cachedRun.budget || {};
  document.getElementById('d-budget').textContent =
    `${b.used_calls ?? 0}/${b.max_calls ?? '-'} 步 | ${b.used_tokens ?? 0}/${b.max_tokens ?? '∞'}`;
  const arts = (cachedRun.artifacts || []).map(a => a.name);
  document.getElementById('d-artifacts').textContent = arts.length ? arts.join(', ') : '暂无';

  cachedArtifactText = '';
  for (const cand of ['solution.patch', 'summary.md', 'HANDOFF.md']) {
    const res = await fetch('/runs/' + encodeURIComponent(selectedRunId) + '/artifacts/' + cand);
    if (res.ok) {
      cachedArtifactText = `# ${cand}\\n\\n` + (await res.text());
      break;
    }
  }
  if (!cachedArtifactText) {
    if (cachedRun.error) {
      cachedArtifactText = `状态说明: ${cachedRun.error}`;
    } else if (cachedRun.status === 'running') {
      cachedArtifactText = '(后台 Worker 正在无网 Docker 沙箱中自主定位并修复 Bug，页面每 3 秒自动刷新...)';
    } else {
      cachedArtifactText = '(任务尚未生成最终补丁产物)';
    }
  }
  renderTab();
}

async function selectRun(runId) {
  selectedRunId = runId;
  await refreshRuns();
  await loadSelectedDetail();
}

function showTab(name, btn) {
  currentTab = name;
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  if (btn) btn.classList.add('active');
  renderTab();
}

function renderTab() {
  const box = document.getElementById('d-view');
  if (currentTab === 'patch') {
    box.innerHTML = `<pre>${renderDiff(cachedArtifactText)}</pre>`;
  } else if (currentTab === 'events') {
    const evs = (cachedEvents && cachedEvents.events) || [];
    if (!evs.length) {
      box.innerHTML = '<pre>(暂无事件)</pre>';
      return;
    }
    const rows = evs.map(ev => {
      const s = summarizeEvent(ev);
      const ts = (ev.created_at || '').slice(11, 19);
      return `<div class="ev-row ${s.cls}"><span class="ev-ts">${esc(ts)}</span><span class="ev-type">${esc(ev.event_type)}</span><span class="ev-desc">${esc(s.text)}</span></div>`;
    }).join('');
    box.innerHTML = `<div class="timeline">${rows}</div>`;
  } else {
    box.innerHTML = `<pre>${esc(JSON.stringify(cachedRun, null, 2))}</pre>`;
  }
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
  const tag = body.created ? '已创建新任务 ' : '幂等命中（未重复创建）';
  msg.textContent = `${tag}${body.run_id}（${STATUS_ZH[body.status] || body.status}）`;
  showToast(msg.textContent);
  await refreshAll();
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
      `模型: ${rep.model} · 步数上限: ${rep.max_steps} · 普林斯顿官方口径 + 严格 CI 零污染双审计`;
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

refreshAll();
setInterval(refreshAll, 3000);
</script>
</body>
</html>
"""
