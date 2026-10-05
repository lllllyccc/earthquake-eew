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
  const r = await fetch(url, Object.assign({ credentials: 'same-origin' }, opts || {}));
  if (r.status === 401) {
    const err = new Error('未登录');
    err.status = 401;
    throw err;
  }
  if (!r.ok) {
    let detail = 'HTTP ' + r.status + ' ' + url;
    try {
      const j = await r.json();
      if (j && j.detail) detail = j.detail;
    } catch (e) { /* ignore */ }
    const err = new Error(detail);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

/* ================= 会话 ================= */
const AUTH = { user: null, loaded: false };

async function loadMe() {
  try {
    const r = await api('/api/auth/me');
    AUTH.user = r.user;
  } catch (e) {
    AUTH.user = null;
  }
  AUTH.loaded = true;
  renderNavAuth();
  return AUTH.user;
}

function renderNavAuth() {
  const el = document.getElementById('nav-auth');
  if (!el) return;
  const u = AUTH.user;
  if (u) {
    el.innerHTML = `
      <span class="user-chip" title="${esc(u.email)}">${esc(u.display_name || u.email)}</span>
      ${u.role === 'admin' ? '<a href="#/admin" data-route="/admin" class="admin-link">管理</a>' : ''}
      <button class="btn ghost sm" id="logout-btn">退出</button>`;
    const b = document.getElementById('logout-btn');
    if (b) b.addEventListener('click', async () => {
      try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
      AUTH.user = null;
      location.hash = '#/';
      route();
    });
  } else {
    el.innerHTML = `<a href="#/login" data-route="/login">登录</a>
      <a href="#/register" data-route="/register" class="btn primary sm">注册</a>`;
  }
  // 管理链接高亮
  document.querySelectorAll('#nav-links a').forEach(a => a.classList.toggle('active', a.dataset.route === parseHash().path));
}

function ensureUser() {
  if (!AUTH.user) {
    location.hash = '#/login';
    throw new Error('请先登录');
  }
}

function ensureAdmin() {
  ensureUser();
  if (AUTH.user.role !== 'admin') {
    location.hash = '#/';
    throw new Error('需要管理员权限');
  }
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

/* ================= 地图选点 ================= */
/* ================= 地名搜索（多源 + 模糊） ================= */
function _scorePlace(name, label, q) {
  const n = (name || '').toLowerCase();
  const l = (label || '').toLowerCase();
  const s = q.toLowerCase();
  if (n === s || l.startsWith(s)) return 0;
  if (n.startsWith(s)) return 1;
  if (n.includes(s) || l.includes(s)) return 2;
  // 拼音/前缀：查询是名称前缀的前缀也算模糊命中
  if (s.length >= 2 && (n.startsWith(s.slice(0, 2)) || n.startsWith(s.slice(0, 3)))) return 3;
  return 4;
}

async function searchPlaces(q) {
  const variants = [q];
  // 去掉常见行政后缀，有利于「武侯」→武侯区、「攀枝花市区」→攀枝花
  const stripped = q.replace(/[市省县区镇乡村街道]{1,3}$/, '').trim();
  if (stripped && stripped !== q && stripped.length >= 2) variants.push(stripped);
  if (q.length >= 3) variants.push(q.slice(0, 2));
  if (q.length >= 4) variants.push(q.slice(0, 3));

  const tasks = [];
  for (const v of variants.slice(0, 3)) {
    // Nominatim：中文/地名权威
    tasks.push(
      fetch('https://nominatim.openstreetmap.org/search?format=json&limit=5&accept-language=zh&addressdetails=1&q=' + encodeURIComponent(v), {
        headers: { 'Accept': 'application/json' }
      }).then(r => r.ok ? r.json() : []).then(list => (list || []).map(p => ({
        lat: Number(p.lat), lng: Number(p.lon),
        name: (p.name || p.display_name || '').split(',')[0],
        label: p.display_name || p.name || '',
        src: 'nom'
      }))).catch(() => [])
    );
    // Photon：拼音/英文/模糊前缀更强；不要加 lang=zh（会搜空）
    tasks.push(
      fetch('https://photon.komoot.io/api/?limit=5&q=' + encodeURIComponent(v))
        .then(r => r.ok ? r.json() : { features: [] })
        .then(d => (d.features || []).map(f => {
          const p = f.properties || {};
          const parts = [p.name, p.street, p.district, p.city, p.state, p.country].filter(Boolean);
          return {
            lat: Number(f.geometry.coordinates[1]),
            lng: Number(f.geometry.coordinates[0]),
            name: p.name || parts[0] || '',
            label: parts.join(', '),
            src: 'photon'
          };
        })).catch(() => [])
    );
  }

  const all = (await Promise.all(tasks)).flat().filter(p => isFinite(p.lat) && isFinite(p.lng) && p.label);
  const seen = new Set();
  const uniq = [];
  for (const p of all) {
    const key = p.lat.toFixed(3) + ',' + p.lng.toFixed(3);
    if (seen.has(key)) continue;
    seen.add(key);
    p.score = _scorePlace(p.name, p.label, q);
    uniq.push(p);
  }
  uniq.sort((a, b) => a.score - b.score);
  return uniq.slice(0, 8);
}

function openLocationPicker(opts) {
  const o = opts || {};
  const initLat = Number(o.lat);
  const initLng = Number(o.lng);
  const startLat = isFinite(initLat) && initLat ? initLat : 33;
  const startLng = isFinite(initLng) && initLng ? initLng : 105;
  const startZoom = (isFinite(initLat) && initLat) ? 7 : 4;
  if (!window.L) { toast('Leaflet 未加载（CDN 不可用），无法地图选点', 'err'); return; }

  const root = $('#modal-root');
  root.innerHTML = '';
  const mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.innerHTML = `<div class="modal picker-modal">
    <div class="modal-head"><span class="t">地图选点</span><button class="modal-close">&times;</button></div>
    <div class="modal-body">
      <div class="picker-toolbar">
        <input id="picker-q" type="text" placeholder="搜索地名，支持模糊：成都东 / 攀枝 / panzhi / 武侯" />
        <button class="btn sm" type="button" id="picker-search">搜索</button>
      </div>
      <div id="picker-hits" class="picker-hits"></div>
      <div class="map-box picker-map-box"><div id="picker-map"></div></div>
      <div class="picker-foot">
        <div class="picker-coord" id="picker-coord">纬度 ${startLat.toFixed(5)} · 经度 ${startLng.toFixed(5)}</div>
        <div class="picker-actions">
          <button class="btn ghost sm" type="button" id="picker-cancel">取消</button>
          <button class="btn primary sm" type="button" id="picker-ok">使用此位置</button>
        </div>
      </div>
      <div class="hint-text">点击地图放置标记，也可拖动微调；搜索地名可快速定位。</div>
    </div>
  </div>`;
  root.appendChild(mask);

  let map = null;
  let marker = null;
  let picked = { lat: startLat, lng: startLng };
  const coordEl = mask.querySelector('#picker-coord');
  const hitsEl = mask.querySelector('#picker-hits');

  const close = () => {
    try { if (map) map.remove(); } catch (e) { /* 忽略 */ }
    map = null;
    mask.remove();
  };
  mask.addEventListener('click', e => {
    if (e.target === mask || e.target.classList.contains('modal-close') || e.target.id === 'picker-cancel') close();
  });

  const setPicked = (lat, lng, pan) => {
    picked = { lat: Number(lat), lng: Number(lng) };
    coordEl.textContent = '纬度 ' + picked.lat.toFixed(5) + ' · 经度 ' + picked.lng.toFixed(5);
    if (marker) marker.setLatLng([picked.lat, picked.lng]);
    else marker = L.marker([picked.lat, picked.lng], { draggable: true }).addTo(map);
    if (pan) map.setView([picked.lat, picked.lng], Math.max(map.getZoom(), 10));
  };

  requestAnimationFrame(() => {
    map = L.map('picker-map').setView([startLat, startLng], startZoom);
    addBaseMap(map);
    setPicked(startLat, startLng, false);
    map.on('click', e => setPicked(e.latlng.lat, e.latlng.lng, false));
    marker.on('dragend', () => {
      const p = marker.getLatLng();
      setPicked(p.lat, p.lng, false);
    });
    setTimeout(() => map.invalidateSize(), 80);
  });

  const doSearch = async () => {
    const q = mask.querySelector('#picker-q').value.trim();
    if (!q) return;
    hitsEl.innerHTML = '<div class="empty" style="padding:10px;">搜索中…</div>';
    try {
      const list = await searchPlaces(q);
      if (!list.length) {
        hitsEl.innerHTML = '<div class="empty" style="padding:10px;">未找到「' + esc(q) + '」，试试拼音、少打几个字，或直接点地图</div>';
        return;
      }
      hitsEl.innerHTML = list.map((p, i) =>
        `<button type="button" class="picker-hit" data-i="${i}">${esc(p.label)}</button>`
      ).join('');
      hitsEl.querySelectorAll('.picker-hit').forEach(btn => {
        btn.addEventListener('click', () => {
          const p = list[Number(btn.dataset.i)];
          setPicked(p.lat, p.lng, true);
          hitsEl.innerHTML = '';
        });
      });
    } catch (e) {
      hitsEl.innerHTML = '<div class="empty" style="padding:10px;">搜索失败：' + esc(e.message || e) + '（可直接点击地图选点）</div>';
    }
  };
  mask.querySelector('#picker-search').addEventListener('click', doSearch);
  mask.querySelector('#picker-q').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); doSearch(); }
  });
  mask.querySelector('#picker-ok').addEventListener('click', () => {
    if (typeof o.onConfirm === 'function') o.onConfirm(picked.lat, picked.lng);
    close();
  });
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

/* 瓦片源说明：OSM 官方有使用政策会 403；CARTO 无 key 会打水印。改用高德（中文标注、免 key） */
function addBaseMap(map) {
  return L.tileLayer('https://wprd0{s}.is.autonavi.com/appmaptile?x={x}&y={y}&z={z}&lang=zh_cn&size=1&scl=1&style=7', {
    subdomains: ['1', '2', '3', '4'],
    maxZoom: 18,
    attribution: '&copy; 高德地图'
  }).addTo(map);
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
  if (!AUTH.loaded) await loadMe();
  renderNavAuth();
  $$('#nav-links a, #nav-auth a').forEach(a => a.classList.toggle('active', a.dataset.route === path));
  const view = $('#view');
  try {
    if (path === '/') await pageDashboard(view);
    else if (path === '/login') await pageLogin(view);
    else if (path === '/register') await pageRegister(view);
    else if (path === '/admin') { ensureAdmin(); await pageAdmin(view); }
    else if (path === '/lab') { ensureUser(); await pageLab(view, params); }
    else if (path === '/validate') await pageValidate(view);
    else if (path === '/paper') await pagePaper(view, params);
    else if (path === '/map') await pageMap(view);
    else if (path === '/logs') await pageLogs(view, params);
    else if (path === '/push') { ensureUser(); await pagePush(view); }
    else view.innerHTML = '<div class="empty">页面不存在：' + esc(path) + '</div>';
  } catch (e) {
    if (e && e.status === 401) {
      view.innerHTML = '<div class="empty">请先 <a href="#/login">登录</a> 后使用该功能</div>';
      return;
    }
    view.innerHTML = '<div class="error-box">加载失败：' + esc(e.message || e) + '</div>';
  }
}

/* ================= 总览 ================= */
async function pageDashboard(view) {
  const [st, evs] = await Promise.all([
    api('/api/status'), api('/api/events?limit=8')
  ]);
  let prm = { params: {} };
  let strategies = [];
  if (AUTH.user) {
    try {
      const [p, s] = await Promise.all([api('/api/engine/params'), api('/api/strategies')]);
      prm = p;
      strategies = s.strategies || [];
    } catch (e) {
      if (e.status !== 401) console.warn(e);
    }
  }
  const wsCls = st.ws_connected ? 'ok' : 'bad';
  const wsTxt = st.ws_connected ? '已连接' : '断开';
  const bkCls = st.backup_active ? 'warn' : 'muted';
  const mechCls = st.usgs_mech_updated > 0 ? 'ok' : 'muted';
  const cpuCls = st.cpu > 85 ? 'bad' : (st.cpu > 60 ? 'warn' : 'ok');
  const memCls = st.memory > 85 ? 'bad' : (st.memory > 60 ? 'warn' : 'ok');

  const stratCards = strategies.map(c => strategyCard(c)).join('');
  const addForm = AUTH.user ? `
    <details class="strategy"><summary class="strategy-head" style="cursor:pointer;list-style:none;">
      <div><div class="name">+ 新增监控策略</div><div class="meta">填写位置与推送参数</div></div>
    </summary>
    <div class="strategy-body" style="display:block;">
      <form id="add-strategy" class="form-grid" style="grid-template-columns:1fr 1fr;">
        <div class="fg" style="grid-column:1/-1;"><label>策略名称</label><input name="name" value="新策略" required></div>
        <div class="fg"><label>纬度</label><input type="number" step="any" name="lat" value="26.57" required></div>
        <div class="fg"><label>经度</label><input type="number" step="any" name="lng" value="101.71" required></div>
        <div class="fg" style="grid-column:1/-1;"><label>监控位置</label>
          <button class="btn ghost sm pick-loc-btn" type="button">📍 地图选点</button>
        </div>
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
        <div class="fg"><label>启用策略</label>
          <select name="enabled"><option value="on" selected>启用</option><option value="off">停用</option></select>
        </div>
        <div class="fg" style="grid-column:1/-1;"><label>Bark PUSH URL</label><input name="push_url" placeholder="https://api.day.app/REDACTED"></div>
        <div class="fg" style="grid-column:1/-1;"><label>详情页地址</label><input name="panel_url" placeholder="https://eew.example.com"></div>
        <div class="form-actions" style="grid-column:1/-1;"><button class="btn primary" type="submit">添加策略</button></div>
      </form>
    </div></details>` : `
    <div class="empty">登录后可管理你的监控策略与 Bark 推送 · <a href="#/login">去登录</a></div>`;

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
        ${AUTH.user ? '<div class="form-actions"><button class="btn warn sm" id="push-status-btn">推送服务器状态</button></div>' : ''}
      </section>
      <section class="card"><h2>最近地震</h2>
        <div class="ev-list">${recentEvents(evs.events || [])}</div>
      </section>
    </div>
    <section class="card"><h2>引擎参数 <span class="hint">engine_config.json / 环境变量</span></h2>
      ${chips ? '<div class="param-chips">' + chips + '</div>' : '<div class="empty">登录后可见算法实验室参数</div>'}
    </section>`;

  const psb = $('#push-status-btn');
  if (psb) psb.addEventListener('click', async () => {
    try {
      const r = await api('/api/push_status', { method: 'POST' });
      toast(r.msg, r.success ? 'ok' : 'err');
    } catch (e) { toast('推送请求失败：' + e.message, 'err'); }
  });
  const addF = $('#add-strategy');
  if (addF) addF.addEventListener('submit', async e => {
    e.preventDefault();
    try {
      await api('/api/strategies', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(formToStrategy(addF))
      });
      toast('策略已添加', 'ok');
      route();
    } catch (err) { toast(err.message, 'err'); }
  });
  $$('.strategy[data-id] .strategy-head').forEach(h => h.addEventListener('click', e => {
    if (e.target.closest('.switch') || e.target.closest('a') || e.target.closest('button')) return;
    const s = h.closest('.strategy');
    s.classList.toggle('open');
  }));
  $$('form.strategy-form').forEach(f => f.addEventListener('submit', async e => {
    e.preventDefault();
    try {
      await api('/api/strategies/' + f.dataset.id, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(formToStrategy(f))
      });
      toast('已保存', 'ok');
      route();
    } catch (err) { toast(err.message, 'err'); }
  }));
  wirePickLocButtons();
  wireEnableToggles();
}

function wirePickLocButtons() {
  $$('.pick-loc-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const form = btn.closest('form');
      if (!form) return;
      const latIn = form.querySelector('input[name="lat"]');
      const lngIn = form.querySelector('input[name="lng"]');
      openLocationPicker({
        lat: Number(latIn && latIn.value),
        lng: Number(lngIn && lngIn.value),
        onConfirm: (lat, lng) => {
          if (latIn) { latIn.value = lat.toFixed(5); latIn.setCustomValidity(''); }
          if (lngIn) { lngIn.value = lng.toFixed(5); lngIn.setCustomValidity(''); }
          toast('已更新监控位置：' + lat.toFixed(4) + ', ' + lng.toFixed(4), 'ok');
        }
      });
    });
  });
}

function wireEnableToggles() {
  $$('.strategy-toggle').forEach(input => {
    input.addEventListener('change', async () => {
      const id = input.dataset.id;
      const on = input.checked;
      input.disabled = true;
      try {
        await api('/api/strategies/' + id + '/enabled', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: on })
        });
        const card = input.closest('.strategy');
        if (card) {
          card.classList.toggle('disabled', !on);
          const nameEl = card.querySelector('.strategy-head .name');
          if (nameEl) {
            const badge = nameEl.querySelector('.badge');
            if (!on && !badge) nameEl.insertAdjacentHTML('beforeend', ' <span class="badge off">已停用</span>');
            if (on && badge) badge.remove();
          }
          const sel = card.querySelector('form.strategy-form select[name="enabled"]');
          if (sel) sel.value = on ? 'on' : 'off';
        }
        toast(on ? '策略已启用' : '策略已停用', 'ok');
      } catch (e) {
        input.checked = !on;
        toast('切换失败：' + (e.message || e), 'err');
      } finally {
        input.disabled = false;
      }
    });
  });
}

function formToStrategy(form) {
  const fd = new FormData(form);
  return {
    name: fd.get('name') || '',
    lat: Number(fd.get('lat')),
    lng: Number(fd.get('lng')),
    min_intensity: Number(fd.get('min_intensity')),
    max_intensity: Number(fd.get('max_intensity')),
    max_distance: Number(fd.get('max_distance')),
    sound: fd.get('sound') || 'electronic',
    call: String(fd.get('call') || '0'),
    push_url: fd.get('push_url') || '',
    panel_url: fd.get('panel_url') || '',
    eqlist_fallback: fd.get('eqlist_fallback') === 'on',
    enabled: fd.get('enabled') !== 'off'
  };
}

function strategyCard(c) {
  const safe = esc(c.name);
  const soundMap = { alarm: '防空警报', electronic: '电子音', normal: '普通通知' };
  const sound = soundMap[c.sound] || c.sound || '电子音';
  const enabled = c.enabled !== false;
  return `
  <div class="strategy${enabled ? '' : ' disabled'}" data-id="${c.id}">
    <div class="strategy-head">
      <div>
        <div class="name">${safe}${enabled ? '' : ' <span class="badge off">已停用</span>'}</div>
        <div class="meta">烈度 ${c.min_intensity}–${c.max_intensity} · 距离≤${c.max_distance || 1000}km · ${sound}${String(c.call) === '1' ? ' · 持续呼叫' : ''}${c.eqlist_fallback ? ' · ⚡兜底' : ''}</div>
      </div>
      <div class="ops">
        <label class="switch" title="${enabled ? '点击停用该策略' : '点击启用该策略'}">
          <input type="checkbox" class="strategy-toggle" data-id="${c.id}" ${enabled ? 'checked' : ''}>
          <span class="slider"></span>
        </label>
        <button class="btn warn sm" data-test="${c.id}">测试</button>
        <button class="btn danger sm" data-del="${c.id}">删除</button>
        <span class="chev">▾</span>
      </div>
    </div>
    <div class="strategy-body">
      <form class="strategy-form form-grid" data-id="${c.id}" style="grid-template-columns:1fr 1fr;">
        <div class="fg" style="grid-column:1/-1;"><label>名称</label><input name="name" value="${safe}" required></div>
        <div class="fg"><label>纬度</label><input type="number" step="any" name="lat" value="${c.lat}" required></div>
        <div class="fg"><label>经度</label><input type="number" step="any" name="lng" value="${c.lng}" required></div>
        <div class="fg" style="grid-column:1/-1;"><label>监控位置</label>
          <button class="btn ghost sm pick-loc-btn" type="button">📍 地图选点</button>
        </div>
        <div class="fg"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="${c.min_intensity}" required></div>
        <div class="fg"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="${c.max_intensity}" required></div>
        <div class="fg"><label>距离上限 (km)</label><input type="number" step="10" name="max_distance" value="${c.max_distance || 1000}" required></div>
        <div class="fg"><label>警报声音</label><select name="sound">
          <option value="alarm" ${c.sound === 'alarm' ? 'selected' : ''}>防空警报</option>
          <option value="electronic" ${c.sound === 'electronic' ? 'selected' : ''}>电子音</option>
          <option value="normal" ${c.sound === 'normal' ? 'selected' : ''}>普通通知</option>
        </select></div>
        <div class="fg"><label>持续呼叫</label><select name="call">
          <option value="0" ${String(c.call) !== '1' ? 'selected' : ''}>关闭</option>
          <option value="1" ${String(c.call) === '1' ? 'selected' : ''}>开启</option>
        </select></div>
        <div class="fg"><label>eqlist 兜底</label><select name="eqlist_fallback">
          <option value="off" ${!c.eqlist_fallback ? 'selected' : ''}>关闭</option>
          <option value="on" ${c.eqlist_fallback ? 'selected' : ''}>开启</option>
        </select></div>
        <div class="fg"><label>启用策略</label><select name="enabled">
          <option value="on" ${enabled ? 'selected' : ''}>启用</option>
          <option value="off" ${!enabled ? 'selected' : ''}>停用</option>
        </select></div>
        <div class="fg" style="grid-column:1/-1;"><label>Bark PUSH URL</label><input name="push_url" value="${esc(c.push_url || '')}" placeholder="留空则保持原地址"></div>
        <div class="fg" style="grid-column:1/-1;"><label>详情页地址</label><input name="panel_url" value="${esc(c.panel_url || '')}" placeholder="https://eew.example.com"></div>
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
  addBaseMap(map);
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
        <div class="row"><span class="sw" style="background:#37e39b"></span>监控点（启用）</div>
        <div class="row"><span class="sw" style="background:#6b7280"></span>监控点（停用）</div>
        <div class="row"><span class="sw" style="background:#ff4d4d"></span>地震 M≥7</div>
        <div class="row"><span class="sw" style="background:#ffb020"></span>地震 M&lt;7</div>
      </div>
    </div></div>`;
  if (!window.L) { $('#main-map').innerHTML = '<div class="empty">Leaflet 未加载（CDN 不可用）</div>'; return; }
  const map = _trackMap(L.map('main-map').setView([33, 105], 4));
  addBaseMap(map);
  const pts = [];
  (d.devices || []).forEach(dev => {
    const lat = Number(dev.lat), lng = Number(dev.lng);
    if (!isFinite(lat) || !isFinite(lng) || (!lat && !lng)) return;
    pts.push([lat, lng]);
    const on = dev.enabled !== false;
    L.circleMarker([lat, lng], {
      radius: 7, color: '#fff', weight: 2,
      fillColor: on ? '#37e39b' : '#6b7280', fillOpacity: on ? 1 : 0.55
    }).addTo(map).bindPopup(
      '<b>' + esc(dev.name) + '</b>' + (on ? '' : ' <span style="color:#93a4b8">（已停用）</span>') +
      '<br>烈度阈值 ' + dev.min_intensity + '–' + dev.max_intensity
    );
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
  const cfg = (await api('/api/strategies')).strategies || [];
  const urls = Array.from(new Set(cfg.map(c => (c.push_url || '').trim()).filter(Boolean)));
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
      const r = await api('/api/push_status', { method: 'POST' });
      toast(r.msg, r.success ? 'ok' : 'err');
    } catch (e) { toast('推送请求失败：' + e.message, 'err'); }
  });
}

/* ================= 策略卡片事件委托 ================= */
document.addEventListener('click', async (e) => {
  const testBtn = e.target.closest && e.target.closest('[data-test]');
  const delBtn = e.target.closest && e.target.closest('[data-del]');
  if (testBtn) {
    e.preventDefault();
    try {
      const r = await api('/api/strategies/' + testBtn.dataset.test + '/test', { method: 'POST' });
      toast(r.msg || '已发送', r.ok ? 'ok' : 'err');
    } catch (err) { toast(err.message, 'err'); }
    return;
  }
  if (delBtn) {
    e.preventDefault();
    if (!confirm('确定删除该策略？')) return;
    try {
      await api('/api/strategies/' + delBtn.dataset.del, { method: 'DELETE' });
      toast('已删除', 'ok');
      route();
    } catch (err) { toast(err.message, 'err'); }
  }
});

/* ================= 登录 / 注册 / 管理 ================= */
async function pageLogin(view) {
  view.innerHTML = `
    <div class="page-head"><h1>登录</h1><div class="page-sub">使用邮箱登录以管理监控策略</div></div>
    <section class="card" style="max-width:420px;">
      <form id="login-form" class="form-grid" style="grid-template-columns:1fr;">
        <div class="fg"><label>邮箱</label><input type="email" name="email" required autocomplete="username"></div>
        <div class="fg"><label>密码</label><input type="password" name="password" required autocomplete="current-password"></div>
        <div class="form-actions"><button class="btn primary" type="submit">登录</button>
          <a class="btn ghost" href="#/register">没有账号？注册</a></div>
      </form>
    </section>`;
  $('#login-form').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const r = await api('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: fd.get('email'), password: fd.get('password') })
      });
      AUTH.user = r.user;
      renderNavAuth();
      toast('登录成功', 'ok');
      location.hash = '#/';
      route();
    } catch (err) { toast(err.message, 'err'); }
  });
}

async function pageRegister(view) {
  view.innerHTML = `
    <div class="page-head"><h1>注册</h1><div class="page-sub">需要有效邀请码 · 新用户可配置自己的预警策略</div></div>
    <section class="card" style="max-width:420px;">
      <form id="reg-form" class="form-grid" style="grid-template-columns:1fr;">
        <div class="fg"><label>邮箱</label><input type="email" name="email" required autocomplete="username"></div>
        <div class="fg"><label>显示名（可选）</label><input name="display_name" autocomplete="nickname"></div>
        <div class="fg"><label>密码（至少 8 位）</label><input type="password" name="password" required minlength="8" autocomplete="new-password"></div>
        <div class="fg"><label>邀请码</label><input name="invite_code" required></div>
        <div class="form-actions"><button class="btn primary" type="submit">注册并登录</button>
          <a class="btn ghost" href="#/login">已有账号</a></div>
      </form>
    </section>`;
  $('#reg-form').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const r = await api('/api/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: fd.get('email'),
          password: fd.get('password'),
          invite_code: fd.get('invite_code'),
          display_name: fd.get('display_name') || ''
        })
      });
      AUTH.user = r.user;
      renderNavAuth();
      toast('注册成功', 'ok');
      location.hash = '#/';
      route();
    } catch (err) { toast(err.message, 'err'); }
  });
}

async function pageAdmin(view) {
  view.innerHTML = `
    <div class="page-head"><h1>开发者后台</h1><div class="page-sub">用户治理 · 邀请码 · 系统状态 · 全局配置</div></div>
    <div class="tabs">
      <div class="tab active" data-tab="users">用户</div>
      <div class="tab" data-tab="invites">邀请码</div>
      <div class="tab" data-tab="system">系统</div>
      <div class="tab" data-tab="settings">全局配置</div>
    </div>
    <div id="admin-body"></div>`;
  $$('.tabs .tab').forEach(t => t.addEventListener('click', () => {
    $$('.tabs .tab').forEach(x => x.classList.remove('active'));
    t.classList.add('active');
    adminTab(t.dataset.tab);
  }));
  await adminTab('users');
}

async function adminTab(tab) {
  const body = $('#admin-body');
  body.innerHTML = '<div class="loading">加载中…</div>';
  try {
    if (tab === 'users') {
      const r = await api('/api/admin/users');
      body.innerHTML = `<div class="card"><div class="tbl-wrap"><table class="tbl">
        <thead><tr><th>ID</th><th>邮箱</th><th>角色</th><th>状态</th><th class="num">策略</th><th>注册</th><th>最近登录</th><th>操作</th></tr></thead>
        <tbody>${(r.users || []).map(u => `<tr>
          <td>${u.id}</td><td>${esc(u.email)}</td>
          <td>${u.role === 'admin' ? '<span class="badge on">admin</span>' : 'user'}</td>
          <td>${u.status === 'active' ? '<span class="ok">正常</span>' : '<span class="bad">封禁</span>'}</td>
          <td class="num">${u.strategy_count}</td>
          <td>${esc(u.created_at || '')}</td><td>${esc(u.last_login_at || '—')}</td>
          <td>
            ${u.status === 'active'
              ? `<button class="btn danger sm" data-ban="${u.id}">封禁</button>`
              : `<button class="btn warn sm" data-unban="${u.id}">解封</button>`}
            <button class="btn ghost sm" data-reset="${u.id}">重置密码</button>
          </td></tr>`).join('')}</tbody></table></div></div>`;
      body.onclick = async (e) => {
        const ban = e.target.closest('[data-ban]'), unban = e.target.closest('[data-unban]'), reset = e.target.closest('[data-reset]');
        try {
          if (ban) { await api('/api/admin/users/' + ban.dataset.ban + '/ban', { method: 'POST' }); toast('已封禁', 'ok'); adminTab('users'); }
          else if (unban) { await api('/api/admin/users/' + unban.dataset.unban + '/unban', { method: 'POST' }); toast('已解封', 'ok'); adminTab('users'); }
          else if (reset) {
            const r = await api('/api/admin/users/' + reset.dataset.reset + '/reset_password', {
              method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
            });
            prompt('临时密码（仅显示一次）', r.temporary_password || '');
            adminTab('users');
          }
        } catch (err) { toast(err.message, 'err'); }
      };
    } else if (tab === 'invites') {
      const r = await api('/api/admin/invite-codes');
      body.innerHTML = `
        <div class="card">
          <div class="form-actions">
            <button class="btn primary sm" id="inv-new">生成邀请码</button>
            <label class="hint-text">有效期(天) <input id="inv-days" type="number" value="7" min="1" style="width:70px;background:var(--bg2);border:1px solid var(--border2);color:var(--text);border-radius:8px;padding:6px;"></label>
          </div>
          <div class="tbl-wrap" style="margin-top:12px;"><table class="tbl">
            <thead><tr><th>邀请码</th><th>创建</th><th>过期</th><th>状态</th><th>使用者</th><th>操作</th></tr></thead>
            <tbody>${(r.invite_codes || []).map(i => `<tr>
              <td><code>${esc(i.code)}</code></td>
              <td>${esc(i.created_at || '')}</td><td>${esc(i.expires_at || '')}</td>
              <td>${i.used_by ? '<span class="muted">已使用</span>' : (i.revocable ? '<span class="ok">可用</span>' : '—')}</td>
              <td>${esc(i.used_by_email || '—')}</td>
              <td>${i.revocable ? `<button class="btn danger sm" data-revoke="${esc(i.code)}">作废</button>` : ''}</td>
            </tr>`).join('')}</tbody></table></div>
        </div>`;
      $('#inv-new').addEventListener('click', async () => {
        try {
          const days = Number($('#inv-days').value) || 7;
          const r = await api('/api/admin/invite-codes', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ expires_days: days })
          });
          toast('已生成: ' + r.code, 'ok');
          adminTab('invites');
        } catch (err) { toast(err.message, 'err'); }
      });
      body.onclick = async (e) => {
        const rev = e.target.closest('[data-revoke]');
        if (!rev) return;
        try {
          await api('/api/admin/invite-codes/' + encodeURIComponent(rev.dataset.revoke) + '/revoke', { method: 'POST' });
          toast('已作废', 'ok');
          adminTab('invites');
        } catch (err) { toast(err.message, 'err'); }
      };
    } else if (tab === 'system') {
      const r = await api('/api/admin/system');
      body.innerHTML = `
        <div class="stat-grid">
          <div class="stat"><div class="k">用户</div><div class="v">${r.counts.users}</div><div class="s">管理员 ${r.counts.admins} · 策略 ${r.counts.strategies}</div></div>
          <div class="stat"><div class="k">数据源</div><div class="v ${r.ws.connected ? 'ok' : 'bad'}">${r.ws.connected ? '已连接' : '断开'}</div><div class="s">${esc(r.ws.error || '')}</div></div>
          <div class="stat"><div class="k">推送</div><div class="v">${r.metrics.push_ok || 0}/${r.metrics.push_total || 0}</div><div class="s">失败 ${r.metrics.push_fail || 0}</div></div>
          <div class="stat"><div class="k">引擎延迟</div><div class="v">${fmt(r.metrics.engine_latency_ms_avg, 2)} ms</div><div class="s">EEW ${r.metrics.eew_messages || 0}</div></div>
        </div>
        <div class="card"><h2>原始状态</h2><pre class="hint-text" style="white-space:pre-wrap;">${esc(JSON.stringify(r, null, 2))}</pre></div>`;
    } else if (tab === 'settings') {
      const r = await api('/api/admin/settings');
      const eng = r.engine || {};
      body.innerHTML = `
        <div class="card">
          <div class="hint-text" style="margin-bottom:12px;">修改引擎可调参数并立即生效（写入 engine_config.json）。环境变量仍优先。</div>
          <form id="settings-form" class="form-grid" style="grid-template-columns:1fr 1fr 1fr;">
            ${Object.keys(eng).map(k => `<div class="fg"><label>${esc(k)}</label><input name="${esc(k)}" value="${esc(eng[k])}"></div>`).join('')}
            <div class="form-actions" style="grid-column:1/-1;"><button class="btn primary" type="submit">保存并热更新</button></div>
          </form>
        </div>`;
      $('#settings-form').addEventListener('submit', async e => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const settings = {};
        for (const [k, v] of fd.entries()) {
          const s = String(v).trim();
          if (s === '') continue;
          if (s === 'true') settings[k] = true;
          else if (s === 'false') settings[k] = false;
          else if (s !== '' && !isNaN(Number(s)) && !/^0[^.]/.test(s)) settings[k] = Number(s);
          else settings[k] = s;
        }
        try {
          await api('/api/admin/settings', {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ settings })
          });
          toast('已保存并应用', 'ok');
        } catch (err) { toast(err.message, 'err'); }
      });
    }
  } catch (e) {
    body.innerHTML = '<div class="error-box">' + esc(e.message || e) + '</div>';
  }
}

/* ================= 启动 ================= */
window.addEventListener('hashchange', route);
loadMe().finally(() => route());
