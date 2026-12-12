"""Token 用量板块：生成可交互的看板区块并幂等注入 ``scholar_dashboard.html``。

区块自带样式与脚本，数据以 JSON 内嵌，不依赖 CDN，也不改动看板已有区块。
重复注入时先删掉旧的 ``#token-usage-panel``，保证页面里始终只有一份。
"""
from __future__ import annotations

import json
from pathlib import Path

PANEL_ID = "token-usage-panel"
MAX_RECORDS = 1500

_STYLE = """
#token-usage-panel { max-width: 1480px; margin: 0 auto; padding: 8px 48px 56px; }
#token-usage-panel .tk-sub { color: var(--text-muted, #718096); font-size: 12.5px; margin: -8px 0 18px; }
#token-usage-panel .tk-kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 16px; margin-bottom: 20px; }
#token-usage-panel .tk-kpi { background: var(--surface, #fff); border: 1px solid var(--border, #dde2f0);
  border-radius: 10px; padding: 18px 18px 16px; box-shadow: var(--shadow-sm, 0 1px 4px rgba(0,0,0,.06));
  position: relative; overflow: hidden; }
#token-usage-panel .tk-kpi::after { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 3px;
  background: var(--tk-accent, var(--teal, #3b82c4)); opacity: .85; }
#token-usage-panel .tk-kpi-label { font-size: 11px; letter-spacing: .6px; color: var(--text-muted, #718096);
  text-transform: uppercase; margin-bottom: 8px; }
#token-usage-panel .tk-kpi-value { font-size: 25px; font-weight: 700; color: var(--text-bright, #1a202c);
  line-height: 1.15; font-variant-numeric: tabular-nums; }
#token-usage-panel .tk-kpi-note { font-size: 11.5px; color: var(--text-light, #a0aec0); margin-top: 6px; }
#token-usage-panel .tk-grid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 20px; margin-bottom: 20px; }
#token-usage-panel .card { background: var(--surface, #fff); border: 1px solid var(--border, #dde2f0);
  border-radius: 10px; padding: 22px 24px; box-shadow: var(--shadow-sm, 0 1px 4px rgba(0,0,0,.06)); }
#token-usage-panel .card-title { display: flex; align-items: center; gap: 7px; font-size: 12px;
  font-weight: 600; letter-spacing: .8px; color: var(--text-muted, #718096); text-transform: uppercase;
  padding-bottom: 12px; border-bottom: 1px solid var(--border, #dde2f0); margin-bottom: 16px; }
#token-usage-panel .tk-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--teal, #3b82c4); }
#token-usage-panel .tk-tools { margin-left: auto; display: flex; gap: 6px; }
#token-usage-panel .tk-tab { border: 1px solid var(--border, #dde2f0); background: var(--surface, #fff);
  color: var(--text-muted, #718096); font-size: 11.5px; padding: 3px 10px; border-radius: 20px;
  cursor: pointer; transition: .15s; font-weight: 500; letter-spacing: 0; text-transform: none; }
#token-usage-panel .tk-tab:hover { border-color: var(--teal, #3b82c4); color: var(--teal, #3b82c4); }
#token-usage-panel .tk-tab.is-on { background: var(--teal, #3b82c4); border-color: var(--teal, #3b82c4); color: #fff; }
#token-usage-panel .tk-bars { display: flex; flex-direction: column; gap: 10px; }
#token-usage-panel .tk-row { display: grid; grid-template-columns: var(--tk-name-w, 132px) 1fr 108px;
  align-items: center; gap: 12px; padding: 3px 4px; border-radius: 6px; cursor: pointer; transition: background .15s; }
#token-usage-panel .tk-row:hover, #token-usage-panel .tk-row.is-active { background: var(--surface2, #f0f2fa); }
#token-usage-panel .tk-name { font-size: 12.5px; color: var(--text, #2d3748); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
#token-usage-panel .tk-track { height: 16px; background: var(--surface2, #f0f2fa); border-radius: 4px;
  display: flex; overflow: hidden; min-width: 40px; }
#token-usage-panel .tk-seg { height: 100%; transition: width .5s cubic-bezier(.4,0,.2,1), opacity .15s; }
#token-usage-panel .tk-seg-prompt { background: var(--teal, #3b82c4); }
#token-usage-panel .tk-seg-completion { background: var(--sage, #4caf8a); }
#token-usage-panel .tk-val { font-size: 12px; color: var(--text, #2d3748); text-align: right;
  font-variant-numeric: tabular-nums; white-space: nowrap; }
#token-usage-panel .tk-legend { display: flex; gap: 16px; align-items: center; margin-top: 14px;
  font-size: 11.5px; color: var(--text-muted, #718096); }
#token-usage-panel .tk-swatch { display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 5px; }
#token-usage-panel .tk-donut-wrap { display: flex; flex-direction: column; align-items: center; gap: 10px; }
#token-usage-panel .tk-donut { position: relative; width: 100%; max-width: 250px; }
#token-usage-panel .tk-donut svg { width: 100%; height: auto; display: block; }
#token-usage-panel .tk-donut-center { position: absolute; inset: 0; display: flex; flex-direction: column;
  align-items: center; justify-content: center; pointer-events: none; text-align: center; }
#token-usage-panel .tk-donut-num { font-size: 22px; font-weight: 700; color: var(--text-bright, #1a202c);
  font-variant-numeric: tabular-nums; }
#token-usage-panel .tk-donut-cap { font-size: 11px; color: var(--text-muted, #718096); margin-top: 2px; }
#token-usage-panel .tk-donut path { cursor: pointer; transition: opacity .15s, transform .15s;
  transform-origin: center; }
#token-usage-panel .tk-donut path:hover { opacity: .85; }
#token-usage-panel .tk-breakdown { width: 100%; display: flex; flex-direction: column; gap: 5px;
  max-height: 168px; overflow-y: auto; }
#token-usage-panel .tk-bd-row { display: flex; align-items: center; gap: 7px; font-size: 11.5px;
  color: var(--text, #2d3748); padding: 2px 4px; border-radius: 4px; cursor: pointer; }
#token-usage-panel .tk-bd-row:hover { background: var(--surface2, #f0f2fa); }
#token-usage-panel .tk-bd-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#token-usage-panel .tk-bd-val { color: var(--text-muted, #718096); font-variant-numeric: tabular-nums; }
#token-usage-panel .tk-table-tools { display: flex; gap: 10px; align-items: center; margin-bottom: 12px; flex-wrap: wrap; }
#token-usage-panel .tk-input { flex: 1; min-width: 180px; max-width: 320px; border: 1px solid var(--border, #dde2f0);
  border-radius: 6px; padding: 6px 10px; font-size: 12.5px; color: var(--text, #2d3748);
  background: var(--surface, #fff); outline: none; }
#token-usage-panel .tk-input:focus { border-color: var(--teal, #3b82c4); }
#token-usage-panel .tk-count { font-size: 11.5px; color: var(--text-light, #a0aec0); }
#token-usage-panel .tk-scroll { max-height: 460px; overflow-y: auto; border-bottom: 1px solid var(--surface2, #f0f2fa); }
#token-usage-panel .tk-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
#token-usage-panel .tk-table th { text-align: left; font-weight: 600; color: var(--text-muted, #718096);
  font-size: 11px; letter-spacing: .5px; text-transform: uppercase; padding: 8px 10px;
  border-bottom: 1px solid var(--border, #dde2f0); white-space: nowrap; cursor: pointer; user-select: none;
  position: sticky; top: 0; background: var(--surface, #fff); z-index: 2; }
#token-usage-panel .tk-table th:hover { color: var(--teal, #3b82c4); }
#token-usage-panel .tk-table th .tk-arrow { font-size: 9px; margin-left: 3px; opacity: .45; }
#token-usage-panel .tk-table td { padding: 6px 10px; border-bottom: 1px solid var(--surface2, #f0f2fa);
  color: var(--text, #2d3748); vertical-align: top; }
#token-usage-panel .tk-table th.num, #token-usage-panel .tk-table td.num { text-align: right; }
#token-usage-panel .tk-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
#token-usage-panel .tk-table tr:hover td { background: var(--surface2, #f0f2fa); }
#token-usage-panel .tk-model { color: var(--text-light, #a0aec0); font-size: 11.5px; }
#token-usage-panel .tk-note { font-size: 11.5px; color: var(--text-light, #a0aec0); margin-top: 12px; line-height: 1.7; }
#token-usage-panel .tk-tip { position: fixed; z-index: 9999; pointer-events: none; background: #1a202c;
  color: #fff; font-size: 11.5px; line-height: 1.6; padding: 7px 10px; border-radius: 6px;
  box-shadow: 0 6px 20px rgba(0,0,0,.18); opacity: 0; transition: opacity .12s; max-width: 280px; }
#token-usage-panel .tk-empty { font-size: 12.5px; color: var(--text-light, #a0aec0); padding: 12px 0; }
@media (max-width: 1100px) {
  #token-usage-panel { padding: 8px 20px 40px; }
  #token-usage-panel .tk-kpis { grid-template-columns: repeat(2, 1fr); }
  #token-usage-panel .tk-grid { grid-template-columns: 1fr; }
  #token-usage-panel .tk-row { grid-template-columns: 96px 1fr 92px; }
}
"""

_SCRIPT = """
(function () {
  var root = document.getElementById('token-usage-panel');
  if (!root) return;
  var node = document.getElementById('token-usage-data');
  if (!node) return;
  var DATA;
  try { DATA = JSON.parse(node.textContent); } catch (e) { return; }

  var stageColor = { prompt: 'var(--teal, #3b82c4)', completion: 'var(--sage, #4caf8a)' };
  var palette = ['#3b82c4', '#4caf8a', '#d4892a', '#7c5cbf', '#c45a5a', '#2d8ca8', '#8a9a5b', '#a0522d'];

  function fmt(n) {
    n = Number(n) || 0;
    return n.toString().replace(/\\B(?=(\\d{3})+(?!\\d))/g, ',');
  }
  function pct(a, b) { return b ? (a / b * 100) : 0; }

  var tip = document.createElement('div');
  tip.className = 'tk-tip';
  document.body.appendChild(tip);
  function showTip(html, ev) {
    tip.innerHTML = html;
    tip.style.opacity = '1';
    moveTip(ev);
  }
  function moveTip(ev) {
    if (!ev) return;
    var x = ev.clientX + 14, y = ev.clientY + 14;
    var w = tip.offsetWidth, h = tip.offsetHeight;
    if (x + w > window.innerWidth - 12) x = ev.clientX - w - 14;
    if (y + h > window.innerHeight - 12) y = ev.clientY - h - 14;
    tip.style.left = x + 'px';
    tip.style.top = y + 'px';
  }
  function hideTip() { tip.style.opacity = '0'; }

  var totals = DATA.totals || {};
  var grand = totals.total_tokens || 0;

  // ── KPI ──
  var kpis = [
    { label: '总 token', value: fmt(grand), note: 'prompt + completion，仅计量成功的调用', accent: '#3b82c4' },
    { label: 'prompt', value: fmt(totals.prompt_tokens), note: '输入 · 占 ' + pct(totals.prompt_tokens, grand).toFixed(1) + '%', accent: '#2d8ca8' },
    { label: 'completion', value: fmt(totals.completion_tokens), note: '输出 · 占 ' + pct(totals.completion_tokens, grand).toFixed(1) + '%', accent: '#4caf8a' },
    { label: '调用次数', value: fmt(totals.calls), note: '计量 ' + fmt(totals.metered_calls) + ' · 未计量 ' + fmt(totals.unmetered_calls), accent: '#d4892a' },
    { label: '均次 token', value: fmt(Math.round(totals.average_tokens || 0)), note: '耗时 ' + Math.round(DATA.duration_seconds || 0) + ' 秒', accent: '#7c5cbf' }
  ];
  var kpiBox = root.querySelector('.tk-kpis');
  kpis.forEach(function (k) {
    var el = document.createElement('div');
    el.className = 'tk-kpi';
    el.style.setProperty('--tk-accent', k.accent);
    var a = document.createElement('div'); a.className = 'tk-kpi-label'; a.textContent = k.label;
    var b = document.createElement('div'); b.className = 'tk-kpi-value'; b.textContent = k.value;
    var c = document.createElement('div'); c.className = 'tk-kpi-note'; c.textContent = k.note;
    el.appendChild(a); el.appendChild(b); el.appendChild(c);
    kpiBox.appendChild(el);
  });

  // ── 条形图 ──
  var bars = root.querySelector('.tk-bars');
  var barState = { dim: 'stage' }, activeName = null;
  function rowsFor() { return barState.dim === 'stage' ? (DATA.by_stage || []) : (DATA.by_model || []); }
  function drawBars() {
    bars.innerHTML = '';
    bars.style.setProperty('--tk-name-w', barState.dim === 'model' ? '196px' : '132px');
    var rows = rowsFor();
    if (!rows.length) {
      var empty = document.createElement('div'); empty.className = 'tk-empty';
      empty.textContent = '本轮没有计量到 token。'; bars.appendChild(empty); return;
    }
    var peak = 0;
    rows.forEach(function (r) { peak = Math.max(peak, r.total_tokens || 0); });
    rows.forEach(function (r) {
      var row = document.createElement('div');
      row.className = 'tk-row' + (activeName === r[barState.dim] ? ' is-active' : '');
      var name = document.createElement('div');
      name.className = 'tk-name'; name.textContent = r[barState.dim]; name.title = r[barState.dim];
      var track = document.createElement('div'); track.className = 'tk-track';
      var width = peak ? (r.total_tokens / peak * 100) : 0;
      track.style.width = Math.max(width, 1.5) + '%';
      var sp = document.createElement('div');
      sp.className = 'tk-seg tk-seg-prompt';
      sp.style.width = (r.total_tokens ? r.prompt_tokens / r.total_tokens * 100 : 0) + '%';
      var sc = document.createElement('div');
      sc.className = 'tk-seg tk-seg-completion';
      sc.style.width = (r.total_tokens ? r.completion_tokens / r.total_tokens * 100 : 0) + '%';
      track.appendChild(sp); track.appendChild(sc);
      var val = document.createElement('div');
      val.className = 'tk-val';
      val.textContent = fmt(r.total_tokens) + ' · ' + pct(r.total_tokens, grand).toFixed(1) + '%';
      row.appendChild(name); row.appendChild(track); row.appendChild(val);
      row.addEventListener('mousemove', function (ev) {
        showTip('<b>' + r[barState.dim] + '</b><br>prompt ' + fmt(r.prompt_tokens) +
                ' · completion ' + fmt(r.completion_tokens) + '<br>合计 ' + fmt(r.total_tokens) +
                '（' + pct(r.total_tokens, grand).toFixed(1) + '%）<br>调用 ' + fmt(r.calls) + ' 次', ev);
      });
      row.addEventListener('mouseleave', hideTip);
      row.addEventListener('click', function () {
        activeName = (activeName === r[barState.dim]) ? null : r[barState.dim];
        drawBars(); drawTable();
      });
      bars.appendChild(row);
    });
  }

  // ── 环形图 ──
  function drawDonut() {
    var host = root.querySelector('.tk-donut');
    var legendBox = root.querySelector('.tk-breakdown');
    host.innerHTML = ''; legendBox.innerHTML = '';
    var rows = (DATA.by_model || []).slice(0, 8);
    if (!rows.length) { host.innerHTML = '<div class="tk-empty">无模型数据</div>'; return; }
    var total = rows.reduce(function (s, r) { return s + r.total_tokens; }, 0) || 1;
    var R = 60, C = 2 * Math.PI * R, acc = 0;
    var svgNS = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 160 160');
    var bg = document.createElementNS(svgNS, 'circle');
    bg.setAttribute('cx', '80'); bg.setAttribute('cy', '80'); bg.setAttribute('r', String(R));
    bg.setAttribute('fill', 'none'); bg.setAttribute('stroke', 'var(--surface2, #f0f2fa)');
    bg.setAttribute('stroke-width', '18'); svg.appendChild(bg);

    var center = document.createElement('div');
    center.className = 'tk-donut-center';
    var centerNum = document.createElement('div'); centerNum.className = 'tk-donut-num';
    var centerCap = document.createElement('div'); centerCap.className = 'tk-donut-cap';
    center.appendChild(centerNum); center.appendChild(centerCap);
    function setCenter(num, cap) { centerNum.textContent = num; centerCap.textContent = cap; }
    setCenter(fmt(grand), 'token 合计');

    rows.forEach(function (r, i) {
      var len = r.total_tokens / total * C;
      var arc = document.createElementNS(svgNS, 'circle');
      arc.setAttribute('cx', '80'); arc.setAttribute('cy', '80'); arc.setAttribute('r', String(R));
      arc.setAttribute('fill', 'none');
      arc.setAttribute('stroke', palette[i % palette.length]);
      arc.setAttribute('stroke-width', '18');
      arc.setAttribute('stroke-dasharray', len + ' ' + (C - len));
      arc.setAttribute('stroke-dashoffset', String(-acc));
      arc.setAttribute('transform', 'rotate(-90 80 80)');
      acc += len;
      arc.addEventListener('mousemove', function (ev) {
        showTip('<b>' + r.model + '</b><br>' + fmt(r.total_tokens) + ' token（' +
                pct(r.total_tokens, grand).toFixed(1) + '%）<br>调用 ' + fmt(r.calls) + ' 次', ev);
        setCenter(fmt(r.total_tokens), r.model.length > 22 ? r.model.slice(0, 20) + '…' : r.model);
      });
      arc.addEventListener('mouseleave', function () {
        hideTip(); setCenter(fmt(grand), 'token 合计');
      });
      svg.appendChild(arc);

      var bd = document.createElement('div'); bd.className = 'tk-bd-row';
      var sw = document.createElement('span'); sw.className = 'tk-swatch';
      sw.style.background = palette[i % palette.length];
      var nm = document.createElement('span'); nm.className = 'tk-bd-name';
      nm.textContent = r.model; nm.title = r.model;
      var vv = document.createElement('span'); vv.className = 'tk-bd-val';
      vv.textContent = pct(r.total_tokens, grand).toFixed(1) + '% · ' + fmt(r.calls) + ' 次';
      bd.appendChild(sw); bd.appendChild(nm); bd.appendChild(vv);
      bd.addEventListener('mouseenter', function () {
        setCenter(fmt(r.total_tokens), pct(r.total_tokens, grand).toFixed(1) + '%');
      });
      bd.addEventListener('mouseleave', function () { setCenter(fmt(grand), 'token 合计'); });
      legendBox.appendChild(bd);
    });
    host.appendChild(svg);
    host.appendChild(center);
  }

  // ── 明细表 ──
  var tableState = { key: 't', desc: false }, filter = '';
  var COLS = [
    { key: 't', label: '时刻(s)', cls: 'num' },
    { key: 'stage', label: '阶段' },
    { key: 'model', label: '模型' },
    { key: 'prompt_tokens', label: 'prompt', cls: 'num' },
    { key: 'completion_tokens', label: 'completion', cls: 'num' },
    { key: 'total_tokens', label: '合计', cls: 'num' }
  ];
  function drawTable() {
    var head = root.querySelector('.tk-thead'), body = root.querySelector('.tk-tbody');
    head.innerHTML = ''; body.innerHTML = '';
    var tr = document.createElement('tr');
    COLS.forEach(function (c) {
      var th = document.createElement('th');
      if (c.cls === 'num') th.className = 'num';
      th.textContent = c.label;
      if (tableState.key === c.key) {
        var arrow = document.createElement('span'); arrow.className = 'tk-arrow';
        arrow.textContent = tableState.desc ? '▼' : '▲'; th.appendChild(arrow);
      }
      th.addEventListener('click', function () {
        if (tableState.key === c.key) { tableState.desc = !tableState.desc; }
        else { tableState.key = c.key; tableState.desc = (c.cls === 'num'); }
        drawTable();
      });
      tr.appendChild(th);
    });
    head.appendChild(tr);

    var rows = (DATA.records || []).slice();
    if (activeName) {
      rows = rows.filter(function (r) {
        return (barState.dim === 'stage' ? r.stage : r.model) === activeName;
      });
    }
    if (filter) {
      var needle = filter.toLowerCase();
      rows = rows.filter(function (r) {
        return (r.stage + ' ' + r.model + ' ' + (r.module || '')).toLowerCase().indexOf(needle) !== -1;
      });
    }
    rows.sort(function (a, b) {
      var x = a[tableState.key], y = b[tableState.key];
      if (typeof x === 'string' || typeof y === 'string') {
        x = String(x || ''); y = String(y || '');
        return tableState.desc ? y.localeCompare(x) : x.localeCompare(y);
      }
      return tableState.desc ? (y - x) : (x - y);
    });
    var shown = rows.slice(0, 200);
    shown.forEach(function (r) {
      var row = document.createElement('tr');
      COLS.forEach(function (c) {
        var td = document.createElement('td');
        if (c.cls === 'num') { td.className = 'num'; td.textContent = fmt(r[c.key]); }
        else if (c.key === 'model') {
          td.innerHTML = ''; var sp = document.createElement('span'); sp.className = 'tk-model';
          sp.textContent = r.model; td.appendChild(sp);
        } else { td.textContent = r[c.key] || ''; }
        row.appendChild(td);
      });
      body.appendChild(row);
    });
    var count = root.querySelector('.tk-count');
    count.textContent = '显示 ' + shown.length + ' / ' + rows.length + ' 条' +
      (rows.length > shown.length ? '（最多 200 条）' : '');
  }

  root.querySelectorAll('.tk-tab').forEach(function (btn) {
    btn.addEventListener('click', function () {
      root.querySelectorAll('.tk-tab').forEach(function (b) { b.classList.remove('is-on'); });
      btn.classList.add('is-on');
      barState.dim = btn.getAttribute('data-dim');
      activeName = null;
      drawBars(); drawTable();
    });
  });
  var input = root.querySelector('.tk-input');
  if (input) {
    input.addEventListener('input', function () { filter = input.value.trim(); drawTable(); });
  }

  drawBars(); drawDonut(); drawTable();
})();
"""


def _fallback_number(value) -> str:
    return f"{int(value or 0):,}"


def render(summary: dict, title: str = "Token 用量 · 模型与阶段分布") -> str:
    """把汇总数据渲染成完整 section。"""

    totals = summary.get("totals") or {}
    duration = summary.get("duration_seconds") or 0
    records = summary.get("records") or []
    overflow = max(0, len(records) - MAX_RECORDS)
    payload_summary = dict(summary)
    if overflow:
        # 明细只带最近的记录，汇总数字仍按完整样本计算。
        payload_summary["records"] = records[-MAX_RECORDS:]
        payload_summary["records_total"] = len(records)
        payload_summary["notes"] = list(summary.get("notes") or []) + [
            f"逐次明细仅保留最近 {MAX_RECORDS} 条，其余 {overflow} 条只计入汇总。"
        ]
    subtitle = (
        f"本轮共 {_fallback_number(totals.get('calls'))} 次大模型调用，"
        f"合计 {_fallback_number(totals.get('total_tokens'))} token，"
        f"耗时 {duration:.0f} 秒。数据取自每次响应的 usage 字段。"
    )
    if overflow:
        subtitle += f" 明细保留最近 {MAX_RECORDS} 条（共 {len(records)} 条）。"
    payload = json.dumps(payload_summary, ensure_ascii=False).replace("</", "<\\/")
    return f"""<section id="{PANEL_ID}">
<style>{_STYLE}</style>
<div class="section-header">
<span class="section-num">TOKEN</span>
<span class="section-title">{title}</span>
<div class="section-divider"></div>
</div>
<p class="tk-sub">{subtitle}</p>
<div class="tk-kpis"></div>
<div class="tk-grid">
<div class="card">
<div class="card-title"><div class="tk-dot"></div>用量分布
<div class="tk-tools">
<button class="tk-tab is-on" data-dim="stage" type="button">按阶段</button>
<button class="tk-tab" data-dim="model" type="button">按模型</button>
</div>
</div>
<div class="tk-bars"></div>
<div class="tk-legend">
<span><span class="tk-swatch" style="background:var(--teal, #3b82c4)"></span>prompt</span>
<span><span class="tk-swatch" style="background:var(--sage, #4caf8a)"></span>completion</span>
<span style="margin-left:auto">点击条形可按该维度筛选下表</span>
</div>
</div>
<div class="card">
<div class="card-title"><div class="tk-dot" style="background:var(--violet, #7c5cbf)"></div>模型占比</div>
<div class="tk-donut-wrap">
<div class="tk-donut">
<div class="tk-donut-center">
<div class="tk-donut-num">{_fallback_number(totals.get('total_tokens'))}</div>
<div class="tk-donut-cap">token 合计</div>
</div>
</div>
<div class="tk-breakdown"></div>
</div>
</div>
</div>
<div class="card">
<div class="card-title"><div class="tk-dot" style="background:var(--amber, #d4892a)"></div>逐次调用明细</div>
<div class="tk-table-tools">
<input class="tk-input" type="search" placeholder="筛选阶段 / 模型 / 模块" />
<span class="tk-count"></span>
</div>
<div class="tk-scroll">
<table class="tk-table">
<thead class="tk-thead"></thead>
<tbody class="tk-tbody"></tbody>
</table>
</div><p class="tk-note">口径：token 数来自供应商返回的 usage；流式或未返回 usage 的调用只计次数、不推算 token；本页不折算金额。明细按调用时刻排序，可点击表头切换排序。</p>
</div>
<script type="application/json" id="token-usage-data">{payload}</script>
<script>{_SCRIPT}</script>
</section>"""


def relabel(summary: dict, mapping: dict) -> dict:
    """按显式映射改写阶段名，并重算按阶段汇总。

    只用于「某一轮的调用方被事件循环遮住、但有独立日志可核对」时的事后修正；
    映射必须由调用方给出，不做任何推断。
    """

    if not mapping:
        return summary
    records = []
    for record in summary.get("records") or []:
        item = dict(record)
        if item.get("stage") in mapping:
            item["stage"] = mapping[item["stage"]]
        records.append(item)
    buckets: dict[str, dict] = {}
    for item in records:
        bucket = buckets.setdefault(item["stage"], {
            "stage": item["stage"], "calls": 0, "prompt_tokens": 0,
            "completion_tokens": 0, "total_tokens": 0, "elapsed": 0.0,
        })
        bucket["calls"] += 1
        bucket["prompt_tokens"] += item["prompt_tokens"]
        bucket["completion_tokens"] += item["completion_tokens"]
        bucket["total_tokens"] += item["total_tokens"]
        bucket["elapsed"] = round(bucket["elapsed"] + item["elapsed"], 3)
    updated = dict(summary)
    updated["records"] = records
    updated["by_stage"] = sorted(buckets.values(), key=lambda i: -i["total_tokens"])
    pairs = "，".join(f"{old} → {new}" for old, new in mapping.items())
    updated["notes"] = list(summary.get("notes") or []) + [f"阶段名经人工确认修正：{pairs}。"]
    return updated


def inject(html_path, summary: dict) -> dict:
    """把板块写到页面末尾；已存在则替换。返回写入状态。"""

    from bs4 import BeautifulSoup

    html_path = Path(html_path)
    soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "html.parser")
    if soup.body is None:
        raise ValueError(f"{html_path} 没有 body，无法注入 Token 板块。")
    for old in soup.find_all(id=PANEL_ID):
        old.decompose()
    panel = BeautifulSoup(render(summary), "html.parser")
    node = panel.find(id=PANEL_ID)
    soup.body.append(node)
    html_path.write_text(str(soup), encoding="utf-8")
    return {"dashboard": str(html_path), "total_tokens": (summary.get("totals") or {}).get("total_tokens", 0)}
