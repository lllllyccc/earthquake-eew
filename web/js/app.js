'use strict';

/* ================= 工具函数 ================= */
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

function esc(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function fmt(x, d) {
  if (x === null || x === undefined || isNaN(Number(x))) return '—';
  return Number(x).toFixed(d === undefined ? 1 : d);
}
function fmtP(x) {
  if (x === null || x === undefined || isNaN(Number(x))) return '—';
  return (Number(x) * 100).toFixed(0) + '%';
}
async function api(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + url);
  return r.json();
}
function postForm(url, form) {
  return fetch(url, { method: 'POST', body: new URLSearchParams(new FormData(form)) });
}
function toast(msg, kind) {
  const root = $('#toast-root');
  const t = document.createElement('div');
  t.className = 'toast ' + (kind || '');
  t.textContent = msg;
  root.appendChild(t);
  setTimeout(() => t.remove(), 3600);
}

const I_COLORS = [
  '#4b5563', '#6aa8f0', '#45d6a8', '#a3e635', '#facc15',
  '#fb923c', '#f87171', '#ef4444', '#dc2626', '#b91c1c',
  '#a855f7', '#e879f9', '#ffffff'
];
function colorI(v) {
  const i = Math.max(0, Math.min(12, Math.round(Number(v) || 0)));
  return I_COLORS[i];
}

function modal(html) {
  const root = $('#modal-root');
  root.innerHTML = '';
  const mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.innerHTML = `<div class="modal">
    <div class="modal-head"><span class="t">预览</span><button class="modal-close">&times;</button></div>
    <div class="modal-body">${html}</div>
  </div>`;
  mask.addEventListener('click', e => { if (e.target === mask || e.target.classList.contains('modal-close')) mask.remove(); });
  root.appendChild(mask);
  return mask;
}

function renderMath(el) {
  if (window.renderMathInElement) {
    try {
      window.renderMathInElement(el, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '$', right: '$', display: false }
        ],
        throwOnError: false
      });
    } catch (e) { /* 忽略个别公式渲染失败 */ }
  }
}

function renderMarkdown(el, mdText) {
  if (!window.marked) throw new Error('marked.js 未加载（CDN 不可用）');
  el.innerHTML = window.marked.parse(mdText, { gfm: true, breaks: true });
  renderMath(el);
  // 清理 marked 在代码块里加的多余空行
}

/* ================= 路由 ================= */
// Leaflet 实例跟踪：SPA 切路由只替换 innerHTML，地图 DOM 被移除但 Leaflet 实例
// 及其 window resize 监听不会自动释放，导航多次后累积泄漏。切页前统一销毁。
const _liveMaps = [];
function _trackMap(map) { if (map) _liveMaps.push(map); return map; }
function _destroyMaps() {
  while (_liveMaps.length) {
    try { _liveMaps.pop().remove(); } catch (e) { /* 忽略已失效实例 */ }
  }
}

function parseHash() {
  const h = (location.hash || '#/').slice(1);
  const q = h.indexOf('?');
  const path = q >= 0 ? h.slice(0, q) : h;
  const params = new URLSearchParams(q >= 0 ? h.slice(q + 1) : '');
  return { path: path || '/', params };
}

async function route() {
  const { path, params } = parseHash();
  _destroyMaps();
  $$('#nav-links a').forEach(a => a.classList.toggle('active', a.dataset.route === path));
  const view = $('#view');
  try {
    if (path === '/') await pageDashboard(view);
    else if (path === '/lab') await pageLab(view, params);
    else if (path === '/validate') await pageValidate(view);
    else if (path === '/paper') await pagePaper(view, params);
    else if (path === '/map') await pageMap(view);
    else if (path === '/logs') await pageLogs(view, params);
    else if (path === '/push') await pagePush(view);
    else view.innerHTML = '<div class="empty">页面不存在：' + esc(path) + '</div>';
  } catch (e) {
    view.innerHTML = '<div class="error-box">加载失败：' + esc(e.message || e) + '</div>';
  }
}

/* ================= 总览 ================= */
async function pageDashboard(view) {
  const [st, cfg, evs, prm] = await Promise.all([
    api('/api/status'), api('/api/config'), api('/api/events?limit=8'), api('/api/engine/params')
  ]);
  const wsCls = st.ws_connected ? 'ok' : 'bad';
  const wsTxt = st.ws_connected ? '已连接' : '断开';
  const bkCls = st.backup_active ? 'warn' : 'muted';
  const mechCls = st.usgs_mech_updated > 0 ? 'ok' : 'muted';
  const cpuCls = st.cpu > 85 ? 'bad' : (st.cpu > 60 ? 'warn' : 'ok');
  const memCls = st.memory > 85 ? 'bad' : (st.memory > 60 ? 'warn' : 'ok');

  const stratCards = (cfg || []).map(c => strategyCard(c)).join('');
  const addForm = `
    <details class="strategy"><summary class="strategy-head" style="cursor:pointer;list-style:none;">
      <div><div class="name">+ 新增监控策略</div><div class="meta">填写位置与推送参数</div></div>
    </summary>
    <div class="strategy-body" style="display:block;">
      <form id="add-strategy" class="form-grid" style="grid-template-columns:1fr 1fr;">
        <div class="fg" style="grid-column:1/-1;"><label>策略名称</label><input name="name" value="新策略" required></div>
        <div class="fg"><label>纬度</label><input type="number" step="0.0001" name="lat" value="26.57" required></div>
        <div class="fg"><label>经度</label><input type="number" step="0.0001" name="lng" value="101.71" required></div>
        <div class="fg"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="1.0" required></div>
        <div class="fg"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="12.0" required></div>
        <div class="fg"><label>距离上限 (km)</label><input type="number" step="10" name="max_distance" value="1000" required></div>
        <div class="fg"><label>警报声音</label>
          <select name="sound"><option value="alarm">防空警报</option><option value="electronic" selected>电子音</option><option value="normal">普通通知</option></select>
        </div>
        <div class="fg"><label>持续呼叫</label>
          <select name="call"><option value="0" selected>关闭</option><option value="1">开启</option></select>
        </div>
        <div class="fg"><label>eqlist 兜底</label>
          <select name="eqlist_fallback"><option value="off" selected>关闭</option><option value="on">开启</option></select>
        </div>
        <div class="fg" style="grid-column:1/-1;"><label>Bark PUSH URL</label><input name="push_url" placeholder="https://api.day.app/REDACTED"></div>
        <div class="fg" style="grid-column:1/-1;"><label>详情页地址</label><input name="panel_url" placeholder="https://eew.example.com"></div>
        <div class="form-actions" style="grid-column:1/-1;"><button class="btn primary" type="submit">添加策略</button></div>
      </form>
    </div></details>`;

  const paramsKeys = ['FAR_FIELD_KM', 'PGA_FLOOR_CM_S2', 'PGV_FLOOR_CM_S', 'PRUNE_INTENSITY',
    'INTENSITY_FLOOR', 'ZONE_BUFFER_KM', 'MAG_JUMP_TOLERANCE', 'MAG_DOWNGRADE_TOLERANCE',
    'FAULT_RADIUS_KM', 'FAULT_CANDIDATE_MAX', 'FAULT_PROB_SIGMA_KM', 'KAPPA_MIN', 'KAPPA_MAX',
    'MECH_MATCH_DIST_KM', 'MECH_MATCH_TIME_S', 'MECH_MATCH_MAG', 'SUBDUCTION_PRIOR_MAG',
    'SIGMA_EXTRA_DEEP', 'SIGMA_EXTRA_FAR'];
  const chips = paramsKeys.filter(k => prm && prm.params && prm.params[k] !== undefined)
    .map(k => `<span class="chip">${esc(k)}=<b>${esc(prm.params[k])}</b></span>`).join('');

  view.innerHTML = `
    <div class="page-head">
      <h1>系统总览</h1>
      <div class="page-sub">地震预警烈度引擎 · GB 18306—2015 四分区衰减 + GB/T 17742—2020 仪器烈度 · GEM 断层概率加权</div>
    </div>
    <section class="stat-grid">
      <div class="stat"><div class="k">数据源（wolfx 主通道）</div><div class="v ${wsCls}">${wsTxt}</div>
        <div class="s">来源 ${esc(st.ws_source || '—')} · 重连 ${st.ws_reconnects || 0} 次${st.ws_last_data ? ' · 最近数据 ' + esc(st.ws_last_data) : ''}</div></div>
      <div class="stat"><div class="k">备用源 / P2P</div><div class="v ${bkCls}">${st.backup_active ? '接管中' : '待命'}</div>
        <div class="s">${esc(st.backup_source || '—')}${st.backup_last_check ? ' · ' + esc(st.backup_last_check) : ''}</div></div>
      <div class="stat"><div class="k">USGS 机制解</div><div class="v ${mechCls}">${st.usgs_mech_updated ? '已更新 ×' + st.usgs_mech_updated : '未更新'}</div>
        <div class="s">${st.usgs_mech_last_check ? '最近检查 ' + esc(st.usgs_mech_last_check) : '等待轮询'}</div></div>
      <div class="stat"><div class="k">服务器资源</div><div class="v ${cpuCls}">CPU ${fmt(st.cpu, 0)}%</div>
        <div class="s">内存 ${fmt(st.memory, 0)}% · 面板在线</div></div>
    </section>
    <div class="cols-2">
      <section class="card"><h2>监控策略 <span class="hint">推送 / 触发配置</span></h2>
        ${stratCards}${addForm}
        <div class="form-actions">
          <button class="btn warn sm" id="push-status-btn">推送服务器状态</button>
        </div>
      </section>
      <section class="card"><h2>最近地震</h2>
        <div class="ev-list">${recentEvents(evs.events || [])}</div>
      </section>
    </div>
    <section class="card"><h2>引擎参数 <span class="hint">engine_config.json / 环境变量</span></h2>
      ${chips ? '<div class="param-chips">' + chips + '</div>' : '<div class="empty">参数不可用</div>'}
    </section>`;

  $('#push-status-btn').addEventListener('click', async () => {
    try {
      const r = await api('/api/push_status');
      toast(r.msg, r.success ? 'ok' : 'err');
    } catch (e) { toast('推送请求失败：' + e.message, 'err'); }
  });
  const addF = $('#add-strategy');
  if (addF) addF.addEventListener('submit', async e => {
    e.preventDefault();
    await postForm('/add', addF);
    location.reload();
  });
  $$('.strategy[data-id] .strategy-head').forEach(h => h.addEventListener('click', () => {
    const s = h.closest('.strategy');
    s.classList.toggle('open');
  }));
  $$('form.strategy-form').forEach(f => f.addEventListener('submit', async e => {
    e.preventDefault();
    await postForm('/update/' + f.dataset.id, f);
    location.reload();
  }));
}

function strategyCard(c) {
  const safe = esc(c.name);
  const soundMap = { alarm: '防空警报', electronic: '电子音', normal: '普通通知' };
  const sound = soundMap[c.SOUND_TYPE] || c.SOUND_TYPE || '电子音';
  return `
  <div class="strategy" data-id="${c.id}">
    <div class="strategy-head">
      <div>
        <div class="name">${safe}</div>
        <div class="meta">烈度 ${c.MIN_INTENSITY}–${c.MAX_INTENSITY} · 距离≤${c.MAX_DISTANCE_KM || 1000}km · ${sound}${c.CALL_DURATION === '1' ? ' · 持续呼叫' : ''}${c.EQLIST_FALLBACK ? ' · ⚡兜底' : ''}</div>
      </div>
      <div class="ops">
        <a class="btn warn sm" href="/test/${c.id}">测试</a>
        <a class="btn danger sm" href="/delete/${c.id}" onclick="return confirm('确定删除该策略？')">删除</a>
        <span class="chev">▾</span>
      </div>
    </div>
    <div class="strategy-body">
      <form class="strategy-form form-grid" data-id="${c.id}" style="grid-template-columns:1fr 1fr;">
        <div class="fg" style="grid-column:1/-1;"><label>名称</label><input name="name" value="${safe}" required></div>
        <div class="fg"><label>纬度</label><input type="number" step="0.0001" name="lat" value="${c.MY_LAT}" required></div>
        <div class="fg"><label>经度</label><input type="number" step="0.0001" name="lng" value="${c.MY_LNG}" required></div>
        <div class="fg"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="${c.MIN_INTENSITY}" required></div>
        <div class="fg"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="${c.MAX_INTENSITY}" required></div>
        <div class="fg"><label>距离上限 (km)</label><input type="number" step="10" name="max_distance" value="${c.MAX_DISTANCE_KM || 1000}" required></div>
        <div class="fg"><label>警报声音</label><select name="sound">
          <option value="alarm" ${c.SOUND_TYPE === 'alarm' ? 'selected' : ''}>防空警报</option>
          <option value="electronic" ${c.SOUND_TYPE === 'electronic' ? 'selected' : ''}>电子音</option>
          <option value="normal" ${c.SOUND_TYPE === 'normal' ? 'selected' : ''}>普通通知</option>
        </select></div>
        <div class="fg"><label>持续呼叫</label><select name="call">
          <option value="0" ${String(c.CALL_DURATION) !== '1' ? 'selected' : ''}>关闭</option>
          <option value="1" ${String(c.CALL_DURATION) === '1' ? 'selected' : ''}>开启</option>
        </select></div>
        <div class="fg"><label>eqlist 兜底</label><select name="eqlist_fallback">
          <option value="off" ${!c.EQLIST_FALLBACK ? 'selected' : ''}>关闭</option>
          <option value="on" ${c.EQLIST_FALLBACK ? 'selected' : ''}>开启</option>
        </select></div>
        <div class="fg" style="grid-column:1/-1;"><label>Bark PUSH URL</label><input name="push_url" value="${esc(c.PUSH_URL || '')}"></div>
        <div class="fg" style="grid-column:1/-1;"><label>详情页地址</label><input name="panel_url" value="${esc(c.PANEL_URL || '')}" placeholder="https://eew.example.com"></div>
        <div class="form-actions" style="grid-column:1/-1;"><button class="btn primary sm" type="submit">保存修改</button></div>
      </form>
    </div>
  </div>`;
}

function recentEvents(events) {
  if (!events.length) return '<div class="empty">暂无地震事件记录</div>';
  return events.map(ev => `
    <div class="ev">
      <div>
        <div class="loc">${esc(ev.location || '未知位置')} ${ev.triggered ? '<span class="badge on">已触发</span>' : ''}</div>
        <div class="sub">${esc(ev.time || '')} · ${esc(ev.source || '')} · 深 ${fmt(ev.depth, 0)} km</div>
      </div>
      <div class="mag ${ev.magnitude >= 7 ? 'big' : ''}">M${fmt(ev.magnitude)}</div>
    </div>`).join('');
}

/* ================= 算法实验室 ================= */
async function pageLab(view, params) {
  const tab = params.get('tab') || 'calc';
  view.innerHTML = `
    <div class="page-head"><h1>算法实验室</h1>
      <div class="page-sub">逐环节展示烈度计算链路：震源几何（点源/线源 smoothstep + GEM 概率加权）→ 分区衰减 → Vs30 场地放大 → 仪器烈度 → 多源 σ 与超越概率</div>
    </div>
    <div class="tabs">
      <div class="tab ${tab === 'calc' ? 'active' : ''}" data-tab="calc">单点计算</div>
      <div class="tab ${tab === 'grid' ? 'active' : ''}" data-tab="grid">烈度网格</div>
      <div class="tab ${tab === 'cands' ? 'active' : ''}" data-tab="cands">GEM 断层候选</div>
    </div>
    <div id="lab-body"></div>`;
  $$('.tabs .tab').forEach(t => t.addEventListener('click', () => {
    location.hash = '#/lab?tab=' + t.dataset.tab;
  }));
  const body = $('#lab-body');
  if (tab === 'calc') labCalc(body);
  else if (tab === 'grid') labGrid(body);
  else labCands(body);
}

function labCalc(body) {
  body.innerHTML = `
  <div class="lab-grid">
    <section class="card">
      <h2>震源与目标点</h2>
      <div class="form-grid">
        <div class="fg"><label>震级 M</label><input id="lc-mag" type="number" step="0.1" value="7.0"></div>
        <div class="fg"><label>震源深度 km</label><input id="lc-depth" type="number" step="1" value="16"></div>
        <div class="fg"><label>震中纬度</label><input id="lc-elat" type="number" step="0.0001" value="30.30"></div>
        <div class="fg"><label>震中经度</label><input id="lc-elng" type="number" step="0.0001" value="103.00"></div>
        <div class="fg"><label>目标纬度</label><input id="lc-tlat" type="number" step="0.0001" value="29.36"></div>
        <div class="fg"><label>目标经度</label><input id="lc-tlng" type="number" step="0.0001" value="102.24"></div>
        <div class="fg"><label>Vs30 (留空自动)</label><input id="lc-vs30" type="number" step="1" placeholder="自动"></div>
        <div class="fg"><label>报次</label><select id="lc-report">
          <option value="">自动</option><option value="1">第 1 报</option><option value="2">第 2 报</option>
          <option value="3">第 3 报</option><option value="4">第 4 报</option><option value="5">最终报</option>
        </select></div>
        <div class="fg"><label>事件时间 (unix, 可选)</label><input id="lc-et" type="number" placeholder="留空跳过机制解匹配"></div>
        <div class="fg"><label>计算模式</label><select id="lc-mode">
          <option value="product">产品模式（默认）</option>
          <option value="academic">学术模式</option>
        </select></div>
      </div>
      <div class="form-actions">
        <button class="btn primary" id="lc-run">开始计算</button>
        <button class="btn ghost" id="lc-fill">填充: 汶川→北川</button>
      </div>
      <div class="hint-text" style="margin-top:10px;">产品模式：远场无感置 0、叠加最坏候选保守抬升（宁过勿漏）。学术模式：保留物理外推值、去掉最坏候选抬升，无感按国标取 1.0——两种烈度都会展示，便于对照。</div>
    </section>
    <section class="card" id="lc-result"><div class="empty">输入参数后点击「开始计算」，展示完整算法链路。</div></section>
  </div>`;
  const run = async () => {
    const q = new URLSearchParams({
      mag: $('#lc-mag').value, lat: $('#lc-elat').value, lng: $('#lc-elng').value,
      depth: $('#lc-depth').value || '0', tlat: $('#lc-tlat').value, tlng: $('#lc-tlng').value
    });
    if ($('#lc-vs30').value) q.set('vs30', $('#lc-vs30').value);
    if ($('#lc-report').value) q.set('report_no', $('#lc-report').value);
    if ($('#lc-et').value) q.set('event_time', $('#lc-et').value);
    if ($('#lc-mode').value === 'academic') q.set('academic', '1');
    $('#lc-result').innerHTML = '<div class="empty">计算中…</div>';
    try {
      const r = await api('/api/engine/detail?' + q.toString());
      if (r.error) throw new Error(r.error);
      $('#lc-result').innerHTML = renderDetail(r);
    } catch (e) {
      $('#lc-result').innerHTML = '<div class="error-box">计算失败：' + esc(e.message) + '</div>';
    }
  };
  $('#lc-run').addEventListener('click', run);
  $('#lc-fill').addEventListener('click', () => {
    $('#lc-mag').value = 8.0; $('#lc-depth').value = 14;
    $('#lc-elat').value = 31.0; $('#lc-elng').value = 103.4;
    $('#lc-tlat').value = 31.82; $('#lc-tlng').value = 104.46;
    $('#lc-vs30').value = 600; $('#lc-et').value = 1210576081;
  });
  $$('#lc-result input, #lc-result select').forEach(i => i.addEventListener('keydown', e => { if (e.key === 'Enter') run(); }));
}

function renderDetail(r) {
  const c = r.sigma_components || {};
  const cands = r.fault_candidates || [];
  const candRows = cands.map(x => `
    <tr><td>${esc(x.name || '')}</td><td class="num">${fmt(x.strike, 1)}°</td>
    <td class="num">${fmt(x.distance_km, 1)}</td><td class="num">${fmtP(x.prob)}</td>
    <td>${esc(x.slip_type || '—')}</td></tr>`).join('');
  const sigmaComps = ['att', 'mag', 'dist', 'site', 'source', 'extra'].map(k => {
    const v = c[k] || 0;
    return `<div class="sigma-bar"><span class="lbl">σ_${k}</span>
      <div class="track"><div class="fill" style="width:${Math.min(100, v / 1.5 * 100)}%"></div></div>
      <span class="val">${fmt(v, 3)}</span></div>`;
  }).join('');
  const m = (k, v, cls) => `<div class="metric ${cls || ''}"><div class="k">${k}</div><div class="v${v === undefined || v === null ? ' muted' : ''}">${v === undefined || v === null ? '—' : esc(v)}</div></div>`;
  // 含 HTML 的指标需手工拼（m() 会对值再 esc 一遍，把 <span> 显示成字面文本）
  const zoneVal = r.zone ? esc(r.zone) + (r.zone_blend !== undefined && r.zone_blend !== null ? ' <span class="muted">×' + fmt(r.zone_blend, 2) + '</span>' : '') : null;
  const mHtml = (k, vHtml, cls) => `<div class="metric ${cls || ''}"><div class="k">${k}</div><div class="v${vHtml === null || vHtml === undefined ? ' muted' : ''}">${vHtml === null || vHtml === undefined ? '—' : vHtml}</div></div>`;
  const vsSrc = (r.vs30_source || '—').replace(/_/g, ' ');
  return `
    <div class="intensity-hero"><div class="num">${fmt(r.intensity)}</div>
      <div class="unit">预估烈度（级）· 区间 [${fmt(r.intensity_range && r.intensity_range[0])}, ${fmt(r.intensity_range && r.intensity_range[1])}]</div>
      <span class="badge ${r.intensity >= 6 ? 'off' : (r.intensity >= 3 ? 'mid' : 'on')}">${esc(r.intensity_control || '')}</span>
    </div>
    <div class="metric-grid">
      ${m('学术烈度 I*', r.intensity_academic === null || r.intensity_academic === undefined ? '—' : fmt(r.intensity_academic), r.academic ? 'hl' : '')}
      ${m('计算模式', r.academic ? '学术' : '产品')}
      ${m('PGA (cm/s²)', fmt(r.pga_cm_s2), 'hl')}
      ${m('PGV (cm/s)', fmt(r.pgv_cm_s))}
      ${m('PGA* 物理值', fmt(r.pga_academic))}
      ${m('I_A', fmt(r.ia))} ${m('I_V', fmt(r.iv))}
      ${m('R_epi', fmt(r.dist_km) + ' km')} ${m('R_hyp', fmt(r.rhyp_km) + ' km')}
      ${m('R_eff', fmt(r.r_used_km) + ' km')}
      ${mHtml('衰减分区', zoneVal)}
      ${m('震源模型', esc(r.source_model))}
      ${m('线源权重 w', fmt(r.weight_line, 3))}
      ${m('破裂长度 L', fmt(r.rupture_km, 1) + ' km')}
      ${m('包络长度 κL', fmt(r.envelope_km, 1) + ' km')}
      ${m('包络系数 κ', fmt(r.envelope_factor, 3))}
      ${m('走向 strike', r.strike === null || r.strike === undefined ? '—' : fmt(r.strike, 1) + '°')}
      ${m('主控断层', esc(r.fault_name || '—'))}
      ${m('Vs30', fmt(r.vs30, 0) + ' m/s')}
      ${m('Vs30 来源', esc(vsSrc))}
      ${m('场地放大 A_pga', fmt(r.amp_pga, 3))}
      ${m('场地放大 A_pgv', fmt(r.amp_pgv, 3))}
      ${m('σ 总量', fmt(r.sigma, 3))}
      ${m('σ_M / σ_R', fmt(r.sigma_m, 2) + ' / ' + fmt(r.sigma_r, 0))}
      ${m('P(≥6)', fmtP(r.p_ge_6))} ${m('P(≥7)', fmtP(r.p_ge_7))}
    </div>
    <div class="metric-grid" style="grid-template-columns:repeat(auto-fill,minmax(120px,1fr));">
      ${m('深源修正', r.deep_event ? '是' : '否')}
      ${m('远场截断', r.truncated ? '是' : '否')}
      ${m('无感', r.no_feel ? '是' : '否')}
      ${m('机制解', r.mechanism_used ? '已融合' : '未使用')}
      ${m('走向冲突', r.source_conflict ? '是' : '否')}
      ${m('PGV 修正', fmt(r.pgv_correction, 3))}
      ${m('事件 PGV 偏差', fmt(r.pgv_bias_event, 3))}
      ${m('ML 残差', fmt(r.ml_residual, 3))}
    </div>
    <h2 style="font-size:14px;margin:16px 0 8px;">σ 分量分解</h2>
    ${sigmaComps}
    ${cands.length ? `<h2 style="font-size:14px;margin:16px 0 8px;">GEM 断层候选（概率加权）</h2>
      <div class="tbl-wrap"><table class="tbl"><thead><tr><th>断层</th><th class="num">走向</th><th class="num">距震中 km</th><th class="num">概率</th><th>滑动类型</th></tr></thead>
      <tbody>${candRows}</tbody></table></div>` : ''}
    <h2 style="font-size:14px;margin:16px 0 8px;">计算链路日志</h2>
    <div class="chain">${esc(r.chain || '')}</div>`;
}

function labGrid(body) {
  let gridMap = null;
  body.innerHTML = `
  <div class="lab-grid">
    <section class="card">
      <h2>网格参数</h2>
      <div class="form-grid">
        <div class="fg"><label>震级 M</label><input id="lg-mag" type="number" step="0.1" value="7.0"></div>
        <div class="fg"><label>震源深度 km</label><input id="lg-depth" type="number" step="1" value="16"></div>
        <div class="fg"><label>震中纬度</label><input id="lg-elat" type="number" step="0.0001" value="30.30"></div>
        <div class="fg"><label>震中经度</label><input id="lg-elng" type="number" step="0.0001" value="103.00"></div>
        <div class="fg"><label>分辨率 km</label><input id="lg-res" type="number" step="1" value="15"></div>
        <div class="fg"><label>范围</label><select id="lg-bounds">
          <option value="auto">自动剪枝</option>
          <option value="manual">自定义</option>
        </select></div>
        <div class="fg"><label>计算模式</label><select id="lg-mode">
          <option value="product">产品模式</option>
          <option value="academic">学术模式</option>
        </select></div>
        <div class="fg"><label>西南纬 / 东北纬</label><input id="lg-lat1" type="number" step="0.1" placeholder="lat1" disabled><input id="lg-lat2" type="number" step="0.1" placeholder="lat2" disabled style="margin-top:4px;"></div>
        <div class="fg"><label>西南经 / 东北经</label><input id="lg-lng1" type="number" step="0.1" placeholder="lng1" disabled><input id="lg-lng2" type="number" step="0.1" placeholder="lng2" disabled style="margin-top:4px;"></div>
      </div>
      <div class="form-actions"><button class="btn primary" id="lg-run">生成烈度网格</button></div>
      <div class="hint-text" style="margin-top:10px;">M&lt;7 圆形剪枝；M≥7 沿破裂走向膨胀矩形剪枝，防止汶川式东北向极灾区被圆形剪枝误杀。PGA&lt;0.005 m/s² 或烈度&lt;1.5 截断为 1.0（无感下限）。</div>
    </section>
    <section class="card"><h2>烈度分布图</h2>
      <div class="map-box"><div id="grid-map"></div>
        <div class="map-legend">${[0, 2, 4, 6, 8, 10, 12].map(i => `<div class="row"><span class="sw" style="background:${colorI(i)}"></span>≥${i} 度</div>`).join('')}</div>
      </div>
      <div class="map-stats" id="lg-stats"></div>
    </section>
  </div>`;
  const boundsSel = $('#lg-bounds');
  boundsSel.addEventListener('change', () => {
    const manual = boundsSel.value === 'manual';
    ['lg-lat1', 'lg-lat2', 'lg-lng1', 'lg-lng2'].forEach(id => {
      const el = $('#' + id); el.disabled = !manual;
      if (!manual) el.value = '';
    });
  });
  $('#lg-run').addEventListener('click', async () => {
    if (gridMap) { gridMap.remove(); gridMap = null; }
    const q = new URLSearchParams({
      mag: $('#lg-mag').value, lat: $('#lg-elat').value, lng: $('#lg-elng').value,
      depth: $('#lg-depth').value || '0', res_km: $('#lg-res').value || '15'
    });
    if (boundsSel.value === 'manual') {
      q.set('lat1', $('#lg-lat1').value); q.set('lat2', $('#lg-lat2').value);
      q.set('lng1', $('#lg-lng1').value); q.set('lng2', $('#lg-lng2').value);
    }
    if ($('#lg-mode').value === 'academic') q.set('academic', '1');
    const box = $('#grid-map');
    box.innerHTML = '<div class="empty">计算中…</div>';
    try {
      const t0 = performance.now();
      const r = await api('/api/intensity_grid?' + q.toString());
      if (r.error) throw new Error(r.error);
      const dt = performance.now() - t0;
      gridMap = renderGridMap(r, dt);
    } catch (e) {
      box.innerHTML = '<div class="empty" style="color:var(--red)">网格计算失败：' + esc(e.message) + '</div>';
    }
  });
}

function renderGridMap(r, dt) {
  const box = $('#grid-map');
  if (!window.L) { box.innerHTML = '<div class="empty">Leaflet 未加载（CDN 不可用）</div>'; return; }
  box.innerHTML = '';
  const map = _trackMap(L.map('grid-map', { zoomControl: true }).setView([r.epicenter.lat, r.epicenter.lng], 7));
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '&copy; OpenStreetMap', maxZoom: 14
  }).addTo(map);
  const latStep = r.lats.length > 1 ? r.lats[1] - r.lats[0] : r.res_km / 111;
  const lngStep = r.lngs.length > 1 ? r.lngs[1] - r.lngs[0] : r.res_km / 111;
  let maxI = -1, cnt6 = 0;
  for (let i = 0; i < r.rows; i++) {
    for (let j = 0; j < r.cols; j++) {
      const v = r.intensity[i][j];
      if (v > maxI) maxI = v;
      if (v >= 6) cnt6++;
      if (v < 1.0) continue;
      L.rectangle([
        [r.lats[i] - latStep / 2, r.lngs[j] - lngStep / 2],
        [r.lats[i] + latStep / 2, r.lngs[j] + lngStep / 2]
      ], { color: colorI(v), weight: 0, fillColor: colorI(v), fillOpacity: 0.62 }).addTo(map);
    }
  }
  L.circleMarker([r.epicenter.lat, r.epicenter.lng], {
    radius: 9, color: '#fff', weight: 2, fillColor: '#ff4d4d', fillOpacity: 1
  }).addTo(map).bindPopup('M' + fmt(r.magnitude) + ' 震中');
  api('/api/map_data').then(d => {
      (d.devices || []).forEach(dev => {
        L.circleMarker([dev.lat, dev.lng], {
          radius: 6, color: '#fff', weight: 1.5, fillColor: '#37e39b', fillOpacity: 1
        }).addTo(map).bindPopup(esc(dev.name));
      });
    }).catch(() => {});
  $('#lg-stats').innerHTML = `
    <span>网格点数 <b>${r.rows}×${r.cols}</b></span>
    <span>最高烈度 <b>${fmt(maxI)} 级</b></span>
    <span>烈度≥6 点 <b>${cnt6}</b></span>
    <span>分辨率 <b>${fmt(r.res_km, 0)} km</b></span>
    <span>耗时 <b>${fmt(dt, 0)} ms</b></span>`;
  return map;
}

function labCands(body) {
  body.innerHTML = `
  <div class="lab-grid">
    <section class="card">
      <h2>震中参数</h2>
      <div class="form-grid">
        <div class="fg"><label>纬度</label><input id="lc2-lat" type="number" step="0.0001" value="31.0"></div>
        <div class="fg"><label>经度</label><input id="lc2-lng" type="number" step="0.0001" value="103.4"></div>
        <div class="fg"><label>震级 M</label><input id="lc2-mag" type="number" step="0.1" value="8.0"></div>
      </div>
      <div class="form-actions"><button class="btn primary" id="lc2-run">检索 GEM 断层</button></div>
      <div class="hint-text" style="margin-top:10px;">按距离似然、滑移率与俯冲逆冲先验对多候选概率加权；机制解命中后以高权重融合。示例：汶川 M8.0（龙门山）、土耳其 M7.8（EAF 37.174, 37.032）、东日本 M9.0（38.297, 142.373）。</div>
    </section>
    <section class="card" id="lc2-res"><div class="empty">点击「检索 GEM 断层」查看候选。</div></section>
  </div>`;
  $('#lc2-run').addEventListener('click', async () => {
    const q = new URLSearchParams({ lat: $('#lc2-lat').value, lng: $('#lc2-lng').value, mag: $('#lc2-mag').value });
    const res = $('#lc2-res');
    res.innerHTML = '<div class="empty">检索中…</div>';
    try {
      const r = await api('/api/engine/candidates?' + q);
      if (r.error) throw new Error(r.error);
      const rows = (r.candidates || []).map(c => `
        <tr><td>${esc(c.name || '')}</td><td class="num">${fmt(c.strike, 1)}°</td>
        <td class="num">${fmt(c.distance_km, 1)}</td><td class="num">${fmtP(c.prob)}</td>
        <td>${esc(c.slip_type || '—')}</td></tr>`).join('');
      res.innerHTML = `
        <div class="metric-grid">
          <div class="metric hl"><div class="k">概率加权走向</div><div class="v">${r.weighted_strike === null || r.weighted_strike === undefined ? '—' : fmt(r.weighted_strike, 1) + '°'}</div></div>
          <div class="metric"><div class="k">候选断层数</div><div class="v">${(r.candidates || []).length}</div></div>
        </div>
        <div class="tbl-wrap"><table class="tbl"><thead><tr><th>断层</th><th class="num">走向</th><th class="num">距震中 km</th><th class="num">概率</th><th>滑动类型</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="5">无候选</td></tr>'}</tbody></table></div>`;
    } catch (e) {
      res.innerHTML = '<div class="error-box">检索失败：' + esc(e.message) + '</div>';
    }
  });
}

/* ================= 残差验证 ================= */
async function pageValidate(view) {
  const [sum, reps] = await Promise.all([api('/api/stations/summary'), api('/api/reports')]);
  if (sum.error) throw new Error(sum.error);
  const a = sum.all || {};
  const regionRows = (sum.per_region || []).map(r => `
    <tr><td>${esc(r.region)}</td>
    <td class="num">${r.pga.n || 0}</td><td class="num">${fmt(r.pga.bias)}</td>
    <td class="num">${r.pgv.n || 0}</td><td class="num">${fmt(r.pgv.bias)}</td>
    <td class="num">${r.intensity.n || 0}</td><td class="num">${fmt(r.intensity.bias)}</td></tr>`).join('');
  const evRows = (sum.per_event || []).map(e => `
    <tr><td>${esc(e.name)}</td><td class="num">M${fmt(e.mag)}</td><td>${esc(e.region)}</td>
    <td class="num">${e.pga.n}</td><td class="num">${fmt(e.pga.bias)}</td>
    <td class="num">${e.pgv.n}</td><td class="num">${fmt(e.pgv.bias)}</td>
    <td class="num">${e.intensity.n}</td><td class="num">${fmt(e.intensity.bias)}</td></tr>`).join('');
  const repChips = (reps.reports || []).map(r =>
    `<button class="btn ghost sm rep-btn" data-name="${esc(r.name)}">${esc(r.name)}</button>`).join('');
  view.innerHTML = `
    <div class="page-head"><h1>实测残差验证</h1>
      <div class="page-sub">对照库 10 事件 / 1494 台站 / 1559 条 PGA·PGV 记录（含中国强震台网文献样本），Δlg=lg(实测)−lg(预测)</div>
    </div>
    <section class="stat-grid">
      <div class="stat"><div class="k">事件 / 台站 / 记录</div><div class="v">${sum.events} / ${sum.stations} / ${sum.records}</div><div class="s">PGV 实测样本 ${a.pgv ? a.pgv.n : '—'} 条</div></div>
      <div class="stat"><div class="k">ΔlgPGA 总偏差</div><div class="v ${a.pga && Math.abs(a.pga.bias) < 0.1 ? 'ok' : 'warn'}">${fmt(a.pga ? a.pga.bias : null, 3)}</div><div class="s">n=${a.pga ? a.pga.n : 0} · 事件等权平均</div></div>
      <div class="stat"><div class="k">ΔlgPGV 总偏差</div><div class="v warn">${fmt(a.pgv ? a.pgv.bias : null, 3)}</div><div class="s">n=${a.pgv ? a.pgv.n : 0} · 修正后系统性偏低</div></div>
      <div class="stat"><div class="k">ΔI 总偏差</div><div class="v">${fmt(a.intensity ? a.intensity.bias : null, 3)}</div><div class="s">n=${a.intensity ? a.intensity.n : 0}</div></div>
    </section>
    <div class="cols-2">
      <section class="card"><h2>按区域</h2>
        <div class="tbl-wrap"><table class="tbl"><thead><tr><th>区域</th><th class="num">n_PGA</th><th class="num">ΔlgPGA</th><th class="num">n_PGV</th><th class="num">ΔlgPGV</th><th class="num">n_I</th><th class="num">ΔI</th></tr></thead>
        <tbody>${regionRows}</tbody></table></div>
      </section>
      <section class="card"><h2>关键结论</h2>
        <ul style="margin:0 0 0 18px;font-size:13.5px;line-height:1.9;color:var(--text2);">
          ${(sum.notes || []).map(n => '<li>' + esc(n) + '</li>').join('')}
          <li>偏差并非全局常数：R_eff&lt;60 km 高估、100~400 km 低估，故采用区域×距离分段半修正，PGV 事件平均偏差 +0.32→+0.21。</li>
          <li>东日本 M9.0 1203 个 PGA 样本 ΔlgPGA≈−0.17，整体接近零，说明早期小样本 +0.625 是抽样假象。</li>
          <li>软土台站极端值（ΔlgPGA 达 +1.5）指向场地非线性放大与 ML 残差修正路线（引擎已预留钩子）。</li>
        </ul>
      </section>
    </div>
    <section class="card"><h2>分事件残差</h2>
      <div class="tbl-wrap"><table class="tbl"><thead><tr><th>事件</th><th class="num">震级</th><th>区域</th><th class="num">n_PGA</th><th class="num">ΔlgPGA</th><th class="num">n_PGV</th><th class="num">ΔlgPGV</th><th class="num">n_I</th><th class="num">ΔI</th></tr></thead>
      <tbody>${evRows}</tbody></table></div>
    </section>
    <section class="card"><h2>分析报告 <span class="hint">点击预览 Markdown</span></h2>
      <div class="param-chips">${repChips || '<span class="empty">暂无报告</span>'}</div>
    </section>`;
  $$('.rep-btn').forEach(b => b.addEventListener('click', async () => {
    try {
      const r = await fetch('/api/reports/md?name=' + encodeURIComponent(b.dataset.name));
      const md = await r.text();
      const m = modal('');
      const body = $('.modal-body', m);
      body.className = 'modal-body paper-body';
      $('.modal-head .t', m).textContent = b.dataset.name;
      renderMarkdown(body, md);
    } catch (e) { toast('报告加载失败：' + e.message, 'err'); }
  }));
}

/* ================= 论文 ================= */
async function pagePaper(view) {
  const [meta, md] = await Promise.all([
    api('/api/paper/meta'),
    fetch('/api/paper/md').then(r => r.text())
  ]);
  view.innerHTML = `
    <div class="page-head"><h1>算法论文</h1>
      <div class="page-sub">${esc(meta.path || '')} · ${fmt(meta.size / 1024, 0)} KB · 更新于 ${esc(meta.modified || '')}
      <a href="/api/paper/md?download=1" style="margin-left:10px;">下载 Markdown ↓</a></div>
    </div>
    <div class="paper-layout">
      <nav class="paper-toc" id="paper-toc"></nav>
      <article class="paper-body" id="paper-body"></article>
    </div>`;
  const body = $('#paper-body');
  renderMarkdown(body, md);
  const toc = $('#paper-toc');
  const heads = $$('h1, h2, h3', body).slice(0, 80);
  if (heads.length) {
    heads.forEach((h, i) => {
      if (!h.id) h.id = 'sec-' + i;
      const lv = h.tagName === 'H1' ? 1 : h.tagName === 'H2' ? 2 : 3;
      const a = document.createElement('a');
      a.href = '#' + h.id;
      a.textContent = h.textContent.slice(0, 34);
      a.className = 'l' + lv;
      a.addEventListener('click', e => {
        e.preventDefault();
        h.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
      toc.appendChild(a);
    });
  } else {
    toc.innerHTML = '<div class="empty">无目录</div>';
  }
}

/* ================= 地图 ================= */
async function pageMap(view) {
  const d = await api('/api/map_data');
  view.innerHTML = `
    <div class="page-head"><h1>预警地图</h1>
      <div class="page-sub">监控策略位置（绿）与最近 100 条地震事件（红）</div>
    </div>
    <div class="card"><div class="map-box" style="height:640px;"><div id="main-map"></div>
      <div class="map-legend">
        <div class="row"><span class="sw" style="background:#37e39b"></span>监控点</div>
        <div class="row"><span class="sw" style="background:#ff4d4d"></span>地震 M≥7</div>
        <div class="row"><span class="sw" style="background:#ffb020"></span>地震 M&lt;7</div>
      </div>
    </div></div>`;
  if (!window.L) { $('#main-map').innerHTML = '<div class="empty">Leaflet 未加载（CDN 不可用）</div>'; return; }
  const map = _trackMap(L.map('main-map').setView([33, 105], 4));
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '&copy; OpenStreetMap', maxZoom: 14
  }).addTo(map);
  const pts = [];
  (d.devices || []).forEach(dev => {
    const lat = Number(dev.lat), lng = Number(dev.lng);
    if (!isFinite(lat) || !isFinite(lng) || (!lat && !lng)) return;
    pts.push([lat, lng]);
    L.circleMarker([lat, lng], {
      radius: 7, color: '#fff', weight: 2, fillColor: '#37e39b', fillOpacity: 1
    }).addTo(map).bindPopup('<b>' + esc(dev.name) + '</b><br>烈度阈值 ' + dev.min_intensity + '–' + dev.max_intensity);
  });
  (d.earthquakes || []).forEach(ev => {
    const lat = Number(ev.lat), lng = Number(ev.lng);
    if (!isFinite(lat) || !isFinite(lng) || (!lat && !lng)) return;
    pts.push([lat, lng]);
    const big = ev.magnitude >= 7;
    L.circleMarker([lat, lng], {
      radius: big ? 9 : 5, color: '#fff', weight: 1.5,
      fillColor: big ? '#ff4d4d' : '#ffb020', fillOpacity: 0.9
    }).addTo(map).bindPopup(
      '<b>' + esc(ev.location) + '</b><br>M' + fmt(ev.magnitude) + ' · ' + esc(ev.time) + (ev.triggered ? '<br><span style="color:#37e39b">已触发预警</span>' : '')
    );
  });
  if (pts.length) map.fitBounds(L.latLngBounds(pts).pad(0.2));
}

/* ================= 日志 ================= */
async function pageLogs(view, params) {
  const tab = params.get('tab') || 'events';
  view.innerHTML = `
    <div class="page-head"><h1>日志</h1></div>
    <div class="tabs">
      <div class="tab ${tab === 'events' ? 'active' : ''}" data-tab="events">地震事件</div>
      <div class="tab ${tab === 'ws' ? 'active' : ''}" data-tab="ws">WS 连接</div>
    </div>
    <div id="logs-body"></div>`;
  $$('.tabs .tab').forEach(t => t.addEventListener('click', () => {
    location.hash = '#/logs?tab=' + t.dataset.tab;
  }));
  const body = $('#logs-body');
  if (tab === 'events') logsEvents(body);
  else logsWs(body);
}

async function logsEvents(body) {
  body.innerHTML = `
    <section class="card">
      <div class="form-actions" style="margin-top:0;margin-bottom:12px;">
        <label style="font-size:13px;color:var(--text2);display:flex;align-items:center;gap:6px;">最小震级
          <input id="le-min" type="number" step="0.1" value="0" style="width:80px;background:var(--bg2);border:1px solid var(--border2);color:var(--text);border-radius:8px;padding:6px 8px;font-family:var(--mono);"></label>
        <label style="font-size:13px;color:var(--text2);display:flex;align-items:center;gap:6px;"><input id="le-trig" type="checkbox"> 仅看已触发</label>
        <button class="btn sm" id="le-reload">刷新</button>
      </div>
      <div id="le-list"></div>
    </section>`;
  const load = async () => {
    const q = new URLSearchParams({ limit: '100', min_mag: $('#le-min').value || '0', triggered_only: $('#le-trig').checked ? '1' : '0' });
    const r = await api('/api/events?' + q);
    const list = $('#le-list');
    if (!r.events.length) { list.innerHTML = '<div class="empty">无事件</div>'; return; }
    list.innerHTML = r.events.map(ev => {
      const resRows = (ev.results || []).map(x => `
        <tr><td>${esc(x.name || '')}</td><td class="num">${fmt(x.intensity)}</td>
        <td class="num">${fmt(x.distance_km, 0)} km</td><td>${x.triggered ? '<span class="badge on">触发</span>' : '<span class="badge off">未触发</span>'}</td></tr>`).join('');
      return `<details class="log-row">
        <summary><span class="mag ${ev.magnitude >= 7 ? 'big' : ''}" style="font-weight:700;">M${fmt(ev.magnitude)}</span>
          &nbsp;${esc(ev.location || '未知')} · ${esc(ev.time || '')} · ${esc(ev.source || '')} · 深 ${fmt(ev.depth, 0)} km
          ${ev.triggered ? '<span class="badge on">已触发</span>' : ''}${ev.is_final ? '<span class="badge blue">最终报</span>' : ''}</summary>
        <div class="detail"><div class="tbl-wrap"><table class="tbl"><thead><tr><th>策略</th><th class="num">预估烈度</th><th class="num">距离</th><th>结果</th></tr></thead><tbody>${resRows}</tbody></table></div></div>
      </details>`;
    }).join('');
  };
  $('#le-reload').addEventListener('click', load);
  load().catch(e => { $('#le-list').innerHTML = '<div class="error-box">加载失败：' + esc(e.message) + '</div>'; });
}

async function logsWs(body) {
  body.innerHTML = `
    <section class="card">
      <div class="form-actions" style="margin-top:0;margin-bottom:12px;">
        ${['all', 'info', 'warn', 'error'].map(l => `<button class="btn sm ws-lv ${l === 'all' ? 'primary' : 'ghost'}" data-lv="${l}">${l}</button>`).join('')}
      </div>
      <div class="log-console" id="ws-console">加载中…</div>
    </section>`;
  const load = async lv => {
    const r = await api('/api/ws_logs?level=' + lv + '&limit=300');
    const box = $('#ws-console');
    box.innerHTML = (r.lines || []).map(l => {
      let cls = 'dim';
      if (l.includes('[ERROR]')) cls = 'err';
      else if (l.includes('[WARN]')) cls = 'warn';
      else if (l.includes('[INFO]')) cls = 'info';
      return '<div class="' + cls + '">' + esc(l) + '</div>';
    }).join('') || '<div class="dim">无日志</div>';
  };
  $$('.ws-lv').forEach(b => b.addEventListener('click', () => {
    $$('.ws-lv').forEach(x => { x.classList.remove('primary'); x.classList.add('ghost'); });
    b.classList.add('primary'); b.classList.remove('ghost');
    load(b.dataset.lv).catch(e => { $('#ws-console').innerHTML = esc('加载失败：' + e.message); });
  }));
  load('all').catch(e => { $('#ws-console').textContent = '加载失败：' + e.message; });
}

/* ================= 推送 ================= */
async function pagePush(view) {
  const cfg = await api('/api/config');
  const urls = Array.from(new Set((cfg || []).map(c => (c.PUSH_URL || '').trim()).filter(Boolean)));
  view.innerHTML = `
    <div class="page-head"><h1>推送状态</h1>
      <div class="page-sub">通过 Bark 推送服务器运行状态到手机</div>
    </div>
    <section class="card">
      <div class="metric-grid">
        <div class="metric"><div class="k">已配置推送 URL</div><div class="v">${urls.length}</div></div>
        <div class="metric"><div class="k">策略数</div><div class="v">${(cfg || []).length}</div></div>
      </div>
      <div class="form-actions">
        <button class="btn primary" id="ps-run">📲 推送服务器状态</button>
      </div>
      <div class="hint-text" style="margin-top:12px;">推送内容：监控状态、CPU、内存。配置位置：总览 → 监控策略 → PUSH URL（Bark）。</div>
    </section>`;
  $('#ps-run').addEventListener('click', async () => {
    try {
      const r = await api('/api/push_status');
      toast(r.msg, r.success ? 'ok' : 'err');
    } catch (e) { toast('推送请求失败：' + e.message, 'err'); }
  });
}

/* ================= 启动 ================= */
window.addEventListener('hashchange', route);
route();
