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
    --bg: #0d1117; --panel: #161b22; --panel2: #1c222b; --border: #2b3441;
    --fg: #e6edf3; --muted: #8b949e; --cyan: #2ea8ff; --green: #2ea043;
    --amber: #d29922; --red: #f85149; --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "PingFang SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--fg); line-height: 1.5; }
  header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
           padding: 14px 24px; background: var(--panel); border-bottom: 1px solid var(--border); }
  .brand { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  .brand h1 { margin: 0; font-size: 18px; letter-spacing: 0.2px; }
  .pill { font-size: 12px; padding: 3px 10px; border-radius: 999px; border: 1px solid var(--border);
          background: var(--panel2); color: var(--muted); font-family: var(--mono); }
  .pill.ok { color: #56d364; border-color: #238636; }
  .pill.warn { color: var(--amber); border-color: #9e6a03; }
  .pill.info { color: var(--cyan); border-color: #1f6feb; }
  main { display: grid; grid-template-columns: 380px 1fr; gap: 18px; padding: 18px 24px;
         max-width: 1540px; margin: 0 auto; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
          padding: 16px; }
  .card h2 { margin: 0 0 12px 0; font-size: 14px; letter-spacing: 0.4px; color: #c9d1d9;
             display: flex; justify-content: space-between; align-items: center; }
  .hint { font-size: 11px; color: var(--muted); font-weight: 400; }
  label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
  input, textarea { width: 100%; background: var(--bg); color: var(--fg); border: 1px solid var(--border);
                    border-radius: 6px; padding: 8px 10px; font-family: var(--mono); font-size: 12px; }
  textarea { min-height: 60px; resize: vertical; font-family: inherit; }
  .row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .btn-row { display: flex; gap: 8px; margin-top: 10px; }
  button { background: var(--cyan); color: #051019; border: none; border-radius: 6px;
           padding: 8px 14px; font-weight: 600; cursor: pointer; font-size: 13px; }
  button.secondary { background: var(--panel2); color: var(--fg); border: 1px solid var(--border); }
  button:hover { filter: brightness(1.08); }
  .run-list { display: flex; flex-direction: column; gap: 8px; max-height: 440px; overflow-y: auto; }
  .run-item { padding: 10px 12px; border: 1px solid var(--border); border-radius: 8px;
              background: var(--panel2); cursor: pointer; transition: border-color 0.15s; }
  .run-item:hover, .run-item.active { border-color: var(--cyan); }
  .run-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .run-id { font-family: var(--mono); font-size: 12px; color: var(--cyan); }
  .badge { font-size: 11px; padding: 2px 8px; border-radius: 999px; font-family: var(--mono); font-weight: 600; }
  .st-succeeded { background: rgba(46,160,67,0.18); color: #56d364; }
  .st-running, .st-pending { background: rgba(46,168,255,0.18); color: var(--cyan); }
  .st-budget_exceeded { background: rgba(210,153,34,0.2); color: var(--amber); }
  .st-failed { background: rgba(248,81,73,0.2); color: var(--red); }
  .run-goal { font-size: 12px; color: var(--muted); margin-top: 5px; white-space: nowrap;
              overflow: hidden; text-overflow: ellipsis; }
  .detail-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 14px; }
  .kpi { background: var(--panel2); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
  .kpi .k { font-size: 11px; color: var(--muted); }
  .kpi .v { font-size: 15px; font-family: var(--mono); margin-top: 4px; font-weight: 600; }
  .kpi .sub { font-size: 11px; color: var(--muted); margin-top: 2px; font-family: var(--mono); }
  .tabs { display: flex; gap: 8px; margin-bottom: 10px; }
  .tab { margin-top: 0; padding: 6px 12px; font-size: 12px; background: var(--panel2);
         color: var(--muted); border: 1px solid var(--border); }
  .tab.active { background: var(--cyan); color: #051019; border-color: var(--cyan); }
  pre { margin: 0; background: #0a0e14; border: 1px solid var(--border); border-radius: 8px;
        padding: 12px; overflow: auto; max-height: 420px; font-family: var(--mono); font-size: 12px; }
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
          <input id="f-tokens" type="number" value="60000" />
        </div>
      </div>
      <div class="btn-row">
        <button onclick="submitCodingJob()" style="flex:1">提交幂等任务</button>
        <button class="secondary" onclick="newRandomKey()">换一个新 Key</button>
      </div>
      <div class="msg" id="submit-msg"></div>
    </div>

    <div class="card">
      <h2>任务队列 (<span id="run-count">0</span>) <span class="hint">每 3 秒自动同步</span></h2>
      <div class="run-list" id="run-list"></div>
    </div>
  </section>

  <section style="display:flex;flex-direction:column;gap:16px">
    <div class="card" id="bench-card">
      <h2 id="b-title">51 题真实 SWE-bench_Verified 三组双口径消融总榜 <span class="hint" id="b-subtitle">加载中...</span></h2>
      <div class="detail-grid" style="margin-bottom:10px">
        <div class="kpi">
          <div class="k" id="b-k1">C: AgentRun + CodeAtlas</div>
          <div class="v" id="b-v1" style="color:#56d364">-</div>
          <div class="sub" id="b-s1">-</div>
        </div>
        <div class="kpi">
          <div class="k" id="b-k2">B: 独立 AgentRun</div>
          <div class="v" id="b-v2" style="color:var(--cyan)">-</div>
          <div class="sub" id="b-s2">-</div>
        </div>
        <div class="kpi">
          <div class="k" id="b-k3">A: 官方 mini-swe-agent</div>
          <div class="v" id="b-v3">-</div>
          <div class="sub" id="b-s3">-</div>
        </div>
        <div class="kpi">
          <div class="k" id="b-k4">Prompt Cache / 容器泄漏</div>
          <div class="v" id="b-v4" style="color:var(--amber)">-</div>
          <div class="sub" id="b-s4">-</div>
        </div>
      </div>
      <div style="max-height:245px;overflow:auto;border:1px solid var(--border);border-radius:8px">
        <table class="bench-table">
          <thead id="b-head">
            <tr><th>真题 ID</th><th>仓库 / 难度</th><th>A: mini-swe</th><th>B: 独立 AgentRun</th><th>C: AgentRun+CodeAtlas</th></tr>
          </thead>
          <tbody id="b-rows"><tr><td colspan="5" style="color:var(--muted)">正在加载评测数据...</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="card" id="detail-panel">
      <h2>任务详情与代码 Diff 显微镜 <span class="hint" id="d-runid-label">点击左侧任务查看</span></h2>
      <div id="detail-empty" style="color:var(--muted);font-size:13px">
        在左侧点击任意一条任务，即可实时查看其 SQLite WAL 租约与 Fencing Token（lease_epoch）、Token 预算消耗、红绿高亮代码修复 Diff 以及完整持久化事件流。
      </div>
      <div id="detail-body" style="display:none">
        <div class="detail-grid">
          <div class="kpi"><div class="k">当前状态</div><div class="v" id="d-status">-</div></div>
          <div class="kpi"><div class="k">租约持有者 / 围栏版本</div><div class="v" id="d-lease">-</div></div>
          <div class="kpi"><div class="k">调用步数 / Token 预算</div><div class="v" id="d-budget">-</div></div>
          <div class="kpi"><div class="k">已发布交付产物</div><div class="v" id="d-artifacts" style="font-size:12px">-</div></div>
        </div>
        <div class="tabs">
          <button class="tab active" onclick="showTab('patch', this)">代码修复 Diff / 总结</button>
          <button class="tab" onclick="showTab('events', this)">SQLite 持久化事件流</button>
          <button class="tab" onclick="showTab('raw', this)">原始 Run JSON</button>
        </div>
        <pre id="d-content"></pre>
      </div>
    </div>
  </section>
</main>

<script>
let selectedRunId = null;
let currentTab = 'patch';
let cachedRun = null;
let cachedEvents = null;
let cachedArtifactText = '';

const STATUS_ZH = {
  pending: '排队中',
  running: '运行中',
  succeeded: '已通过',
  failed: '失败',
  budget_exceeded: '超预算交接',
};

function esc(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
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

async function refreshHealth() {
  const r = await fetch('/health');
  const h = await r.json();
  const wal = document.getElementById('h-wal');
  wal.textContent = 'SQLite: ' + h.journal_mode.toUpperCase();
  wal.className = 'pill ' + (h.journal_mode === 'wal' ? 'ok' : 'warn');

  const wk = h.auto_worker || {};
  const wkEl = document.getElementById('h-worker');
  if (wk.enabled) {
    wkEl.textContent = wk.active_run_id
      ? `后台 Worker: 正在修 ${wk.active_run_id}`
      : `后台 Worker: 自动就绪 (${wk.model || 'LLM'})`;
    wkEl.className = 'pill ok';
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
    el.innerHTML = `
      <div class="run-top">
        <span class="run-id">${esc(item.run_id)}</span>
        <span class="badge st-${esc(item.status)}">${esc(label)}</span>
      </div>
      <div class="run-goal">${esc(item.goal)}</div>
    `;
    list.appendChild(el);
  }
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
      cachedArtifactText = `错误详情: ${cachedRun.error}`;
    } else if (cachedRun.status === 'running') {
      cachedArtifactText = '(后台 Worker 正在无网 Docker 沙箱中自主定位并修复 Bug，页面每 3 秒自动刷新...)';
    } else {
      cachedArtifactText = '(任务尚未生成最终补丁产物，请确认已启用后台自动 Worker)';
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
  const pre = document.getElementById('d-content');
  if (currentTab === 'patch') {
    pre.innerHTML = renderDiff(cachedArtifactText);
  } else if (currentTab === 'events') {
    pre.textContent = JSON.stringify(cachedEvents, null, 2);
  } else {
    pre.textContent = JSON.stringify(cachedRun, null, 2);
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
  await refreshAll();
  await selectRun(body.run_id);
}

async function refreshBenchmark() {
  const r = await fetch('/benchmark-status');
  const data = await r.json();
  if (!data.available || !data.report) return;
  const rep = data.report;
  const n = rep.total_tasks || 0;
  const tbody = document.getElementById('b-rows');
  tbody.innerHTML = '';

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

    for (const t of (rep.tasks || [])) {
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
    return;
  }

  // Fallback for Polyglot 34-task report
  const s = rep.summary || {};
  document.getElementById('b-title').firstChild.textContent = '34 题官方 Polyglot 实时对决看板 ';
  document.getElementById('b-v1').textContent = `${s.agentrun_passed ?? 0}/${n} (${s.agentrun_pass_rate_pct ?? 0}%)`;
  document.getElementById('b-v3').textContent = `${s.miniswe_passed ?? 0}/${n} (${s.miniswe_pass_rate_pct ?? 0}%)`;
  document.getElementById('b-v4').textContent = `${s.agentrun_prompt_cache_hit_pct ?? 0}%`;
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
