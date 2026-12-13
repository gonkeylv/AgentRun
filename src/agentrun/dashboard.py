"""Self-contained dark-theme Mini Codex Cloud Web Task Dashboard HTML (zero CDN dependencies)."""
# ruff: noqa: E501

from __future__ import annotations

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>AgentRun Control Plane — Mini Codex Cloud</title>
<style>
  :root {
    --bg: #0d1117; --panel: #161b22; --panel2: #1c222b; --border: #2b3441;
    --fg: #e6edf3; --muted: #8b949e; --cyan: #2ea8ff; --green: #2ea043;
    --amber: #d29922; --red: #f85149; --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--fg); line-height: 1.45; }
  header { display: flex; justify-content: space-between; align-items: center;
           padding: 14px 24px; background: var(--panel); border-bottom: 1px solid var(--border); }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand h1 { margin: 0; font-size: 18px; letter-spacing: 0.2px; }
  .pill { font-size: 12px; padding: 3px 9px; border-radius: 999px; border: 1px solid var(--border);
          background: var(--panel2); color: var(--muted); font-family: var(--mono); }
  .pill.ok { color: #56d364; border-color: #238636; }
  .pill.warn { color: var(--amber); border-color: #9e6a03; }
  main { display: grid; grid-template-columns: 360px 1fr; gap: 18px; padding: 18px 24px;
         max-width: 1500px; margin: 0 auto; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
          padding: 16px; }
  .card h2 { margin: 0 0 12px 0; font-size: 14px; text-transform: uppercase;
             letter-spacing: 0.6px; color: var(--muted); }
  label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
  input, textarea { width: 100%; background: var(--bg); color: var(--fg); border: 1px solid var(--border);
                    border-radius: 6px; padding: 8px 10px; font-family: var(--mono); font-size: 12px; }
  textarea { min-height: 62px; resize: vertical; }
  .row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  button { margin-top: 10px; background: var(--cyan); color: #051019; border: none; border-radius: 6px;
           padding: 8px 14px; font-weight: 600; cursor: pointer; font-size: 13px; }
  button.secondary { background: var(--panel2); color: var(--fg); border: 1px solid var(--border); }
  button:hover { filter: brightness(1.08); }
  .run-list { display: flex; flex-direction: column; gap: 8px; max-height: 460px; overflow-y: auto; }
  .run-item { padding: 10px 12px; border: 1px solid var(--border); border-radius: 8px;
              background: var(--panel2); cursor: pointer; transition: border-color 0.15s; }
  .run-item:hover, .run-item.active { border-color: var(--cyan); }
  .run-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .run-id { font-family: var(--mono); font-size: 12px; color: var(--cyan); }
  .badge { font-size: 11px; padding: 2px 7px; border-radius: 999px; font-family: var(--mono);
           text-transform: uppercase; font-weight: 600; }
  .st-succeeded { background: rgba(46,160,67,0.18); color: #56d364; }
  .st-running, .st-pending { background: rgba(46,168,255,0.18); color: var(--cyan); }
  .st-budget_exceeded { background: rgba(210,153,34,0.2); color: var(--amber); }
  .st-failed { background: rgba(248,81,73,0.2); color: var(--red); }
  .run-goal { font-size: 12px; color: var(--muted); margin-top: 5px; white-space: nowrap;
              overflow: hidden; text-overflow: ellipsis; }
  .detail-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 14px; }
  .kpi { background: var(--panel2); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
  .kpi .k { font-size: 11px; color: var(--muted); text-transform: uppercase; }
  .kpi .v { font-size: 15px; font-family: var(--mono); margin-top: 4px; font-weight: 600; }
  .tabs { display: flex; gap: 8px; margin-bottom: 10px; }
  .tab { margin-top: 0; padding: 6px 12px; font-size: 12px; background: var(--panel2);
         color: var(--muted); border: 1px solid var(--border); }
  .tab.active { background: var(--cyan); color: #051019; border-color: var(--cyan); }
  pre { margin: 0; background: #0a0e14; border: 1px solid var(--border); border-radius: 8px;
        padding: 12px; overflow: auto; max-height: 460px; font-family: var(--mono); font-size: 12px; }
  .diff-add { color: #56d364; }
  .diff-del { color: #ff7b72; }
  .diff-hdr { color: #79c0ff; font-weight: 600; }
  .msg { font-size: 12px; margin-top: 8px; font-family: var(--mono); color: var(--amber); }
  @media (max-width: 960px) { main { grid-template-columns: 1fr; } .detail-grid { grid-template-columns: 1fr 1fr; } }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>AgentRun Control Plane</h1>
    <span class="pill">Mini Codex Cloud</span>
    <span class="pill" id="h-wal">SQLite: ...</span>
    <span class="pill" id="h-active">Active: ...</span>
    <span class="pill" id="h-containers">Containers: ...</span>
  </div>
  <div>
    <button class="secondary" style="margin-top:0" onclick="refreshAll()">Refresh</button>
  </div>
</header>

<main>
  <section style="display:flex;flex-direction:column;gap:16px">
    <div class="card">
      <h2>Dispatch Background Coding Job</h2>
      <label>Repository Directory (absolute path)</label>
      <input id="f-repo" placeholder="/mnt/d/项目目录/AgentRun/examples/coding_paginator/repo" />
      <label>Hidden Tests Directory (optional, host-only :ro)</label>
      <input id="f-hidden" placeholder="/mnt/d/项目目录/AgentRun/examples/coding_paginator/hidden_tests" />
      <label>Task Goal</label>
      <textarea id="f-goal">Fix the pagination bug so all public and hidden tests pass without modifying test files.</textarea>
      <div class="row">
        <div>
          <label>Idempotency-Key</label>
          <input id="f-key" placeholder="coding-job-001" />
        </div>
        <div>
          <label>Max Tokens Budget</label>
          <input id="f-tokens" type="number" value="60000" />
        </div>
      </div>
      <button onclick="submitCodingJob()">Submit Idempotent Run</button>
      <div class="msg" id="submit-msg"></div>
    </div>

    <div class="card">
      <h2>Runs Queue (<span id="run-count">0</span>)</h2>
      <div class="run-list" id="run-list"></div>
    </div>
  </section>

  <section class="card" id="detail-panel">
    <h2>Run Inspector</h2>
    <div id="detail-empty" style="color:var(--muted);font-size:13px">
      Select a run on the left to inspect its SQLite WAL lease state, token budget, verified patch diff, and persisted ReAct event timeline.
    </div>
    <div id="detail-body" style="display:none">
      <div class="detail-grid">
        <div class="kpi"><div class="k">Status</div><div class="v" id="d-status">-</div></div>
        <div class="kpi"><div class="k">Lease Owner / Epoch</div><div class="v" id="d-lease">-</div></div>
        <div class="kpi"><div class="k">Calls / Tokens</div><div class="v" id="d-budget">-</div></div>
        <div class="kpi"><div class="k">Artifacts</div><div class="v" id="d-artifacts">-</div></div>
      </div>
      <div class="tabs">
        <button class="tab active" onclick="showTab('patch', this)">Patch / Summary</button>
        <button class="tab" onclick="showTab('events', this)">SQLite Events</button>
        <button class="tab" onclick="showTab('raw', this)">Run JSON</button>
      </div>
      <pre id="d-content"></pre>
    </div>
  </section>
</main>

<script>
let selectedRunId = null;
let currentTab = 'patch';
let cachedRun = null;
let cachedEvents = null;
let cachedArtifactText = '';

function esc(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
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
  document.getElementById('h-active').textContent = 'Pending/Active: ' + h.pending_or_active_runs;
  const c = document.getElementById('h-containers');
  c.textContent = 'Managed Containers: ' + h.managed_containers;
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
    el.innerHTML = `
      <div class="run-top">
        <span class="run-id">${esc(item.run_id)}</span>
        <span class="badge st-${esc(item.status)}">${esc(item.status)}</span>
      </div>
      <div class="run-goal">${esc(item.goal)}</div>
    `;
    list.appendChild(el);
  }
}

async function selectRun(runId) {
  selectedRunId = runId;
  await refreshRuns();
  const [rRun, rEv] = await Promise.all([
    fetch('/runs/' + encodeURIComponent(runId)),
    fetch('/runs/' + encodeURIComponent(runId) + '/events'),
  ]);
  cachedRun = await rRun.json();
  cachedEvents = await rEv.json();

  document.getElementById('detail-empty').style.display = 'none';
  document.getElementById('detail-body').style.display = 'block';
  document.getElementById('d-status').textContent = cachedRun.status.toUpperCase();
  document.getElementById('d-lease').textContent =
    (cachedRun.lease_owner || 'idle') + ' / e' + (cachedRun.lease_epoch ?? 0);
  const b = cachedRun.budget || {};
  document.getElementById('d-budget').textContent =
    `${b.used_calls ?? 0}/${b.max_calls ?? '-'} | ${b.used_tokens ?? 0}/${b.max_tokens ?? 'inf'}`;
  const arts = (cachedRun.artifacts || []).map(a => a.name);
  document.getElementById('d-artifacts').textContent = arts.length ? arts.join(', ') : 'none';

  cachedArtifactText = '';
  for (const cand of ['solution.patch', 'summary.md', 'HANDOFF.md']) {
    const res = await fetch('/runs/' + encodeURIComponent(runId) + '/artifacts/' + cand);
    if (res.ok) {
      cachedArtifactText = `# ${cand}\\n\\n` + (await res.text());
      break;
    }
  }
  if (!cachedArtifactText) {
    cachedArtifactText = cachedRun.error ? `Error: ${cachedRun.error}` : '(No published patch/summary artifact yet)';
  }
  renderTab();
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
    msg.textContent = 'Error: ' + (body.detail || resp.status);
    return;
  }
  msg.textContent = (body.created ? 'Created ' : 'Deduplicated ') + body.run_id + ' (' + body.status + ')';
  await refreshAll();
  await selectRun(body.run_id);
}

async function refreshAll() {
  await Promise.all([refreshHealth(), refreshRuns()]);
}

refreshAll();
setInterval(refreshAll, 5000);
</script>
</body>
</html>
"""
