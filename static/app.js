/* RAQA — frontend SPA */
'use strict';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const ADMIN_VIEWS = new Set(['resources', 'models', 'settings', 'users', 'api']);
const VIEW_META = {
  dashboard: ['Bosh sahifa', 'Kameralar umumiy ko\'rinishi'],
  events: ['Hodisalar', '7-soniyali alert video va hodisalar tarixi'],
  cameras: ['Kameralar', 'Jonli oqim, model, detection classlari va ishonch chegarasi'],
  resources: ['Resurslar', 'CPU, GPU va RAM realtime yuklamasi'],
  models: ['Modellar', 'YOLO modellari, ularning detection imkoniyatlari'],
  settings: ['Sozlamalar', 'Alert qoidalari va audio signallar'],
  users: ['Foydalanuvchilar', 'Superadmin va kuzatuvchi rollari, hisoblar boshqaruvi'],
  api: ['API', 'Barcha endpointlar uchun Swagger hujjati'],
};
const RULE_INFO = {
  fire: { icon: '🔥', title: 'Yong\'in', desc: 'Olov uzluksiz 3 sekund aniqlansa signal beriladi' },
  smoke: { icon: '💨', title: 'Tutun', desc: 'Tutun uzluksiz 3 sekund aniqlansa signal beriladi' },
  no_helmet: { icon: '🪖', title: 'Kaskasiz', desc: 'Kaskasiz holat aniqlanganda signal beriladi' },
  person_count: { icon: '👥', title: 'Odam soni', desc: 'Odamlar soni belgilangan chegaradan oshsa signal beriladi' },
};
const CLASS_LABELS = {
  fire: 'OLOV', smoke: 'TUTUN', other: 'BOSHQA', kaskasiz: 'KASKASIZ',
  kaska: 'KASKA', person: 'ODAM', odam: 'ODAM', helmet: 'KASKA',
  no_helmet: 'KASKASIZ', hardhat: 'KASKA',
};
const RULE_CLASS_GROUPS = {
  fire: ['fire', 'olov', 'flame', 'yongin'],
  smoke: ['smoke', 'tutun', 'duman'],
  no_helmet: ['kaskasiz', 'no_helmet', 'nohelmet', 'helmet_off', 'no_hardhat'],
  person_count: ['person', 'odam', 'people', 'human'],
};
const TARGET_ALERT_RULES = new Set(['fire', 'smoke', 'no_helmet', 'person_count']);
function isDetectionAlertRule(rule) {
  if (!rule) return true;
  const name = String(rule).toLowerCase();
  return TARGET_ALERT_RULES.has(name) || !['other', 'boshqa'].includes(name);
}
const SKIP_ALERT_CLASSES = new Set(['other', 'boshqa', 'kaska', 'helmet', 'hardhat']);
const ACTIVE_GROUP_KEY = 'raqa_active_group';
const GROUPS_OPEN_KEY = 'raqa_groups_open';
const GROUP_OPEN_KEY = 'raqa_group_open';
// Brauzer bir domenga odatda 6 ta parallel ulanish ochadi. MJPEG oqimlar shu
// ulanishlarni uzoq vaqt band qiladi, shuning uchun bir vaqtda faqat bir nechta
// kamerani jonli oqim bilan, qolganlarini snapshot bilan ko'rsatamiz.
const LIVE_STREAM_LIMIT = 3;
// Detection bo'layotgan kameraga oqim (stream) doim ustuvor: foydalanuvchi
// kattalashtirilgan kadrni uzilishsiz ko'rsatishi uchun qo'shimcha ulanish ochiladi.
const LIVE_ALERT_EXTRA = 2;
const TRANSPARENT_GIF = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==';

const state = {
  user: null,
  view: 'dashboard',
  cameras: [],
  cameraSummary: { total: 0, online: 0, offline: 0 },
  models: [],
  audio: [],
  settings: null,
  users: [],
  events: [],
  activeAlerts: [],
  groups: [],
  activeGroupId: null,
  groupsOpen: localStorage.getItem(GROUPS_OPEN_KEY) !== '0',
  groupOpen: readStoredJson(GROUP_OPEN_KEY, {}),
  cameraSearch: { q: '', status: '', model: '' },
  eventFilters: { q: '', rule: '', cam_id: '', from: '', to: '', hasVideo: false },
  eventsTotal: 0,
  eventQuerySeq: 0,
  eventSearchTimer: null,
  eventsSig: '',
  sound: false,
  audioCtx: null,
  audioEl: null,
  audioKey: null,
  beepTimer: null,
  unlocked: false,
  timers: {},
  alertTimer: null,
  dashboardSig: '',
  cameraSig: '',
  routeSeq: 0,
  autoZoomKey: null,
  zoomCamId: null,
  pendingCameraZoom: null,
};

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */
function readStoredJson(key, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || 'null');
    return value && typeof value === 'object' ? value : fallback;
  } catch (error) {
    return fallback;
  }
}

function writeStoredJson(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (error) {
    /* localStorage to'lgan bo'lishi mumkin */
  }
}

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#039;');
}

function norm(value) {
  return String(value ?? '').trim().toLowerCase().replaceAll('-', '_').replaceAll(' ', '_');
}

function classLabel(name) {
  return CLASS_LABELS[norm(name)] || String(name || '').toUpperCase();
}

function modelAlertRules(model) {
  if (model && Array.isArray(model.alert_rules) && model.alert_rules.length) {
    return model.alert_rules;
  }
  const names = (model?.classes || []).map(norm);
  const rules = [];
  const mapped = new Set();
  Object.entries(RULE_CLASS_GROUPS).forEach(([rule, aliases]) => {
    if (names.some((item) => aliases.includes(item))) {
      rules.push(rule);
      aliases.forEach((alias) => mapped.add(alias));
    }
  });
  names.forEach((item) => {
    if (!mapped.has(item) && !SKIP_ALERT_CLASSES.has(item) && item) rules.push(item);
  });
  return rules;
}

function ruleTitle(key) {
  return RULE_INFO[key]?.title || classLabel(key);
}

function webhookRuleOptions(model) {
  return modelAlertRules(model).map((key) => [key, ruleTitle(key)]);
}

function modelsForRule(ruleKey) {
  return (state.models || []).filter((model) => modelAlertRules(model).includes(ruleKey));
}

function visibleRuleKeys() {
  const keys = [];
  (state.models || []).forEach((model) => {
    modelAlertRules(model).forEach((key) => {
      if (!keys.includes(key)) keys.push(key);
    });
  });
  return keys;
}

function isAdmin() {
  return state.user && state.user.role === 'superadmin';
}

function roleLabel(role) {
  return role === 'superadmin' ? 'Superadmin' : 'Kuzatuvchi';
}

function initials(name) {
  return String(name || '?').trim().slice(0, 2).toUpperCase();
}

function fmtTime(timestamp) {
  if (!timestamp) return '—';
  const date = new Date(timestamp * 1000);
  return date.toLocaleTimeString('uz-UZ', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function fmtDateTime(timestamp) {
  if (!timestamp) return '—';
  const d = new Date(timestamp * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  const day = pad(d.getDate());
  const month = pad(d.getMonth() + 1);
  const year = d.getFullYear();
  const hours = pad(d.getHours());
  const minutes = pad(d.getMinutes());
  const seconds = pad(d.getSeconds());
  return `${day}.${month}.${year} ${hours}:${minutes}:${seconds}`;
}

function fmtSize(bytes) {
  if (!bytes) return '0 KB';
  if (bytes > 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${Math.round(bytes / 1024)} KB`;
}

function statusLabel(status) {
  return { online: 'Online', offline: 'Offline', connecting: 'Ulanmoqda', error: 'Xatolik' }[status] || status || '—';
}

function statusClass(status) {
  if (status === 'online') return 'online';
  if (status === 'connecting') return 'connecting';
  return 'offline';
}

function toast(message, type = 'info') {
  const wrap = $('#toast-wrap');
  if (!wrap) return;
  const el = document.createElement('div');
  el.className = `toast ${type === 'error' ? 'error' : type === 'success' ? 'success' : ''}`;
  el.textContent = message;
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transform = 'translateY(6px)';
    setTimeout(() => el.remove(), 250);
  }, 3800);
}

async function api(path, options = {}) {
  const opts = { credentials: 'same-origin', ...options };
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== 'string') {
    opts.headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
    opts.body = JSON.stringify(opts.body);
  }
  const method = String(opts.method || 'GET').toUpperCase();
  let timeoutId = null;
  if (method === 'GET' && !opts.signal && typeof AbortController !== 'undefined') {
    const controller = new AbortController();
    opts.signal = controller.signal;
    timeoutId = setTimeout(() => controller.abort(), 15000);
  }
  let response;
  try {
    response = await fetch(path, opts);
  } catch (error) {
    if (error && error.name === 'AbortError') {
      throw new Error("Server javobi juda kechikdi. Qayta urinib ko'ring.");
    }
    throw error;
  } finally {
    if (timeoutId) clearTimeout(timeoutId);
  }
  if (response.status === 401) {
    window.location.replace('/login');
    throw new Error('Avtorizatsiya talab qilinadi');
  }
  let data = null;
  const type = response.headers.get('content-type') || '';
  if (type.includes('application/json')) {
    data = await response.json().catch(() => null);
  } else {
    data = await response.text().catch(() => '');
  }
  if (!response.ok) {
    let message = data && typeof data === 'object' ? (data.detail || data.message) : data;
    if (Array.isArray(message)) message = message.map((item) => item.msg || item).join(', ');
    throw new Error(message || `Xatolik (${response.status})`);
  }
  return data;
}

/* ------------------------------------------------------------------ */
/* Init                                                                */
/* ------------------------------------------------------------------ */
document.addEventListener('DOMContentLoaded', init);

async function init() {
  try {
    const me = await api('/api/auth/me');
    state.user = me.user;
  } catch (error) {
    return;
  }
  applyUser();
  bindGlobal();
  initSound();
  await Promise.allSettled([loadModels(), loadGroups(), loadCameras()]);
  if (isAdmin()) {
    await Promise.allSettled([loadAudio(), loadSettings(), loadUsers()]);
  }
  ensureActiveGroup();
  renderSidebarGroups();
  route();
  startAlertPolling();
}

function applyUser() {
  const user = state.user || {};
  const name = user.name || user.username || 'Foydalanuvchi';
  const role = roleLabel(user.role);
  $('#sidebar-name').textContent = name;
  $('#sidebar-role').textContent = role;
  $('#sidebar-role').className = `role-pill role-${user.role || 'viewer'}`;
  $('#sidebar-avatar').textContent = initials(name);
  $('#top-name').textContent = name;
  $('#top-role').textContent = role;
  $('#top-avatar').textContent = initials(name);
  $$('.nav-item[data-admin]').forEach((item) => {
    item.style.display = isAdmin() ? '' : 'none';
  });
}

function bindGlobal() {
  $('#logout-btn').addEventListener('click', async () => {
    try { await api('/api/auth/logout', { method: 'POST' }); } catch (error) { /* ignore */ }
    window.location.replace('/login');
  });
  $('#sound-btn').addEventListener('click', toggleSound);
  $('#menu-btn').addEventListener('click', () => {
    $('#app-shell').classList.toggle('nav-open');
  });
  $('#app-shell').addEventListener('click', (event) => {
    if (event.target.id === 'app-shell') $('#app-shell').classList.remove('nav-open');
  });
  $$('.nav-item').forEach((item) => {
    item.addEventListener('click', () => $('#app-shell').classList.remove('nav-open'));
  });
  $('#sidebar')?.addEventListener('click', handleSidebarClick);
  window.addEventListener('hashchange', route);
  document.addEventListener('click', unlockAudio, { passive: true });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      // Ko'rinmayotgan sahifadagi MJPEG ulanishlari tarmoqni band qilmasin.
      releaseMedia($('#view-root'));
      return;
    }
    if (state.view === 'cameras' || state.view === 'dashboard') {
      refreshLiveStreams();
    }
  });
  $('#cam-lightbox-close')?.addEventListener('click', closeCameraZoom);
  $('#cam-lightbox')?.addEventListener('click', (event) => {
    if (event.target.id === 'cam-lightbox') closeCameraZoom();
  });
  $('#event-lightbox-close')?.addEventListener('click', closeEventVideo);
  $('#event-lightbox')?.addEventListener('click', (event) => {
    if (event.target.id === 'event-lightbox') closeEventVideo();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      closeCameraZoom();
      closeEventVideo();
    }
  });

  $('#view-root').addEventListener('click', handleViewClick);
  $('#view-root').addEventListener('change', handleViewChange);
  $('#view-root').addEventListener('input', handleViewInput);
  $('#view-root').addEventListener('submit', handleViewSubmit);
}

/* ------------------------------------------------------------------ */
/* Camera groups + sidebar                                             */
/* ------------------------------------------------------------------ */
function ensureActiveGroup() {
  if (!state.groups.length) {
    state.activeGroupId = null;
    return null;
  }
  let id = state.activeGroupId || localStorage.getItem(ACTIVE_GROUP_KEY) || '';
  if (!state.groups.some((group) => group.id === id)) id = state.groups[0].id;
  state.activeGroupId = id;
  localStorage.setItem(ACTIVE_GROUP_KEY, id);
  return groupById(id);
}

function groupById(id) {
  if (!id) return null;
  return state.groups.find((group) => group.id === id) || null;
}

function groupName(id) {
  return groupById(id)?.name || 'Guruhsiz';
}

function groupChildren(id) {
  const parent = id || null;
  return state.groups
    .filter((group) => (group.parent_id || null) === parent)
    .sort((a, b) => (a.created_at || 0) - (b.created_at || 0));
}

function groupSubtreeIds(id) {
  const ids = [];
  const walk = (gid) => {
    if (!gid || ids.includes(gid)) return;
    ids.push(gid);
    groupChildren(gid).forEach((child) => walk(child.id));
  };
  walk(id);
  return ids;
}

function flattenGroups() {
  const rows = [];
  const seen = new Set();
  const walk = (parentId, depth) => {
    groupChildren(parentId).forEach((group) => {
      if (seen.has(group.id)) return;
      seen.add(group.id);
      rows.push({ group, depth });
      walk(group.id, depth + 1);
    });
  };
  walk(null, 0);
  // Ota guruhi ko'rinmay qolgan bo'lsa ham ro'yxatdan yo'qolmasin.
  state.groups.forEach((group) => {
    if (!seen.has(group.id)) rows.push({ group, depth: 0 });
  });
  return rows;
}

function camerasForGroup(groupId) {
  if (!groupId) return state.cameras || [];
  const ids = new Set(groupSubtreeIds(groupId));
  return (state.cameras || []).filter((cam) => ids.has(cam.group_id || ''));
}

function groupOptions(selected, includeEmpty = false) {
  const value = selected || state.activeGroupId || state.groups[0]?.id || '';
  const rows = flattenGroups().map(({ group, depth }) => {
    const prefix = depth ? `${'— '.repeat(depth)}` : '';
    return `<option value="${escapeHtml(group.id)}" ${group.id === value ? 'selected' : ''}>${prefix}${escapeHtml(group.name)}</option>`;
  });
  return (includeEmpty ? '<option value="">Guruhsiz</option>' : '') + rows.join('');
}

function parentGroupOptions(selected, excludeId = null) {
  const excluded = new Set(excludeId ? [excludeId, ...groupSubtreeIds(excludeId)] : []);
  const value = selected || '';
  const rows = flattenGroups()
    .filter(({ group }) => !excluded.has(group.id))
    .map(({ group, depth }) => {
      const prefix = depth ? `${'— '.repeat(depth)}` : '';
      return `<option value="${escapeHtml(group.id)}" ${group.id === value ? 'selected' : ''}>${prefix}${escapeHtml(group.name)}</option>`;
    });
  return `<option value="" ${value ? '' : 'selected'}>— Ota guruhsiz —</option>${rows.join('')}`;
}

function toggleGroupsPanel(force) {
  const panel = $('#nav-groups');
  const button = $('#nav-groups-toggle');
  if (!panel) return;
  state.groupsOpen = typeof force === 'boolean' ? force : panel.hidden;
  panel.hidden = !state.groupsOpen;
  localStorage.setItem(GROUPS_OPEN_KEY, state.groupsOpen ? '1' : '0');
  if (button) {
    button.classList.toggle('open', state.groupsOpen);
    button.setAttribute('aria-expanded', state.groupsOpen ? 'true' : 'false');
  }
}

function isGroupOpen(groupId) {
  if (state.groupOpen[groupId] !== undefined) {
    return !!state.groupOpen[groupId];
  }
  return state.groups.length > 0 && state.groups[0].id === groupId;
}

function renderSidebarGroups() {
  const holder = $('#nav-groups');
  if (!holder) return;
  if (!state.groups.length) {
    holder.innerHTML = '<div class="nav-groups-empty">Guruhlar hali yaratilmagan</div>';
  } else {
    const rows = [];
    const walk = (parentId, depth) => {
      groupChildren(parentId).forEach((group) => {
        const cameras = (state.cameras || []).filter((cam) => (cam.group_id || '') === group.id);
        const children = groupChildren(group.id);
        const opened = isGroupOpen(group.id);
        const active = group.id === state.activeGroupId;
        rows.push(`
          <div class="nav-group-node">
            <div class="nav-group-row ${active ? 'active' : ''}" style="--depth:${depth}">
              <button type="button" class="nav-group-caret ${opened ? 'open' : ''}" data-action="toggle-group" data-id="${group.id}" title="Guruh va kameralarni ochish/yopish" aria-expanded="${opened ? 'true' : 'false'}">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m9 6 6 6-6 6"/></svg>
              </button>
              <button type="button" class="nav-group-name" data-action="open-group" data-id="${group.id}">${escapeHtml(group.name)}</button>
              <span class="nav-group-count">${cameras.length}</span>
            </div>`);
        if (opened) {
          if (cameras.length || !children.length) {
            rows.push(`
              <div class="nav-group-cams" style="--depth:${depth}">
                ${cameras.length ? cameras.map((cam) => {
                  const camLabel = (cam.name && cam.name.trim()) ? cam.name.trim() : (cam.ip || cam.host ? `Kamera (${cam.ip || cam.host})` : `Kamera ${cam.id}`);
                  return `
                    <button type="button" class="nav-cam-row" data-action="open-camera" data-id="${cam.id}" data-group="${group.id}" title="${escapeHtml(camLabel)}">
                      <span class="nav-cam-dot ${statusClass(cam.status)}"></span>
                      <span class="nav-cam-name">${escapeHtml(camLabel)}</span>
                    </button>`;
                }).join('') : '<div class="nav-cam-empty">Kamera yo\'q</div>'}
              </div>`);
          }
          walk(group.id, depth + 1);
        }
        rows.push('</div>');
      });
    };
    walk(null, 0);
    holder.innerHTML = rows.join('');
  }
  toggleGroupsPanel(state.groupsOpen);
  // yangi chizilgan qatorlarga detection miltillash holatini tiklaymiz
  updateSidebarAlertStates();
}

function persistGroupOpen() {
  writeStoredJson(GROUP_OPEN_KEY, state.groupOpen);
}

function expandGroupAncestors(groupId) {
  const seen = new Set();
  let parent = groupById(groupId)?.parent_id;
  while (parent && !seen.has(parent)) {
    seen.add(parent);
    state.groupOpen[parent] = true;
    parent = groupById(parent)?.parent_id;
  }
  persistGroupOpen();
}

function handleSidebarClick(event) {
  const action = event.target.closest('[data-action]');
  if (!action) return;
  const type = action.dataset.action;
  const id = action.dataset.id;
  if (type === 'toggle-groups') {
    event.preventDefault();
    toggleGroupsPanel();
    return;
  }
  if (type === 'toggle-group') {
    event.preventDefault();
    const current = isGroupOpen(id);
    state.groupOpen[id] = !current;
    persistGroupOpen();
    renderSidebarGroups();
    return;
  }
  if (type === 'open-group') {
    event.preventDefault();
    openGroup(id);
    return;
  }
  if (type === 'open-camera') {
    event.preventDefault();
    openCameraFromSidebar(id, action.dataset.group);
  }
}

function openGroup(id) {
  const target = groupById(id) || state.groups[0];
  if (!target) return;
  state.activeGroupId = target.id;
  localStorage.setItem(ACTIVE_GROUP_KEY, target.id);
  expandGroupAncestors(target.id);
  renderSidebarGroups();
  $('#app-shell').classList.remove('nav-open');
  if (state.view === 'dashboard') {
    renderDashboard();
  } else if (window.location.hash === '#dashboard') {
    route();
  } else {
    window.location.hash = 'dashboard';
  }
}

function openCameraFromSidebar(camId, groupId) {
  if (!state.cameras.some((cam) => cam.id === camId)) return;
  state.pendingCameraZoom = camId;
  if (groupId) {
    state.activeGroupId = groupId;
    localStorage.setItem(ACTIVE_GROUP_KEY, groupId);
    expandGroupAncestors(groupId);
    renderSidebarGroups();
  }
  $('#app-shell').classList.remove('nav-open');
  if (state.view === 'dashboard') {
    renderDashboard();
    openPendingCameraZoom();
  } else if (window.location.hash === '#dashboard') {
    route();
  } else {
    window.location.hash = 'dashboard';
  }
}

function openPendingCameraZoom() {
  const id = state.pendingCameraZoom;
  if (!id) return;
  state.pendingCameraZoom = null;
  if (!state.cameras.some((cam) => cam.id === id)) return;
  setTimeout(() => openCameraZoom(id), 60);
}

function updateSidebarCameraStates() {
  $$('#nav-groups .nav-cam-row').forEach((row) => {
    const cam = state.cameras.find((item) => item.id === row.dataset.id);
    if (!cam) return;
    const dot = row.querySelector('.nav-cam-dot');
    if (dot) dot.className = `nav-cam-dot ${statusClass(cam.status)}`;
  });
}

/* ------------------------------------------------------------------ */
/* Sidebar detection alert blinking (ota guruh, bola guruh, kamera)    */
/* ------------------------------------------------------------------ */
// Faol (pending emas) detectionli kameralar to'plami.
function detectionCameraIds() {
  return new Set(
    (state.activeAlerts || [])
      .filter((alert) => alert && alert.cam_id && !alert.pending && isDetectionAlertRule(alert.rule))
      .map((alert) => alert.cam_id),
  );
}

// Berilgan guruh ichida (o'zi yoki quyi ierarxiya) detectionli kamera bor-yo'qligi.
function groupHasDetection(groupId, ids) {
  return groupSubtreeIds(groupId).some((id) => ids.has(id));
}

// Bitta sidebar qatorini qizil miltillash holatiga o'tkazamiz.
function setRowAlertState(row, alerting) {
  if (!row) return;
  const on = !!alerting;
  if (row.classList.contains('alert-blinking') === on) return;
  row.classList.toggle('alert-blinking', on);
  if (on) {
    row.setAttribute('aria-alert', 'true');
  } else {
    row.removeAttribute('aria-alert');
  }
}

// Har bir guruh qatori (ota/bola) va kamera qatoriga detection holatini qo'llash.
// Qatorlar yangilanganda ham (renderSidebarGroups) shu funksiya chaqiriladi.
function updateSidebarAlertStates() {
  const holder = $('#nav-groups');
  if (!holder) return;
  const ids = detectionCameraIds();

  $$('.nav-group-row', holder).forEach((row) => {
    const nameBtn = row.querySelector('.nav-group-name');
    const groupId = nameBtn?.dataset.id || '';
    setRowAlertState(row, !!groupId && ids.size > 0 && groupHasDetection(groupId, ids));
  });

  $$('.nav-cam-row', holder).forEach((row) => {
    setRowAlertState(row, ids.has(row.dataset.id));
  });

  // Asosiy "Bosh sahifa" yonidagi guruhlar ochish/yopish tugmasi ham miltillaydi.
  const mainToggle = $('#nav-groups-toggle');
  setRowAlertState(mainToggle, ids.size > 0);
}

/* ------------------------------------------------------------------ */
/* Camera zoom / detection spotlight                                   */
/* ------------------------------------------------------------------ */
function openCameraZoom(id, options = {}) {
  const cam = state.cameras.find((c) => c.id === id);
  if (!cam) return;
  const box = $('#cam-lightbox');
  const img = $('#cam-lightbox-img');
  const caption = $('#cam-lightbox-caption');
  const alertEl = $('#cam-lightbox-alert');
  if (!box || !img) return;
  const auto = !!options.auto;
  state.zoomCamId = cam.id;
  box.dataset.auto = auto ? '1' : '0';
  box.dataset.openedAt = String(Date.now());
  box.classList.toggle('detection', auto);
  if (alertEl) {
    alertEl.hidden = !options.alert;
    alertEl.textContent = options.alert
      ? `⚡ ${options.alert.label || options.alert.rule} · ${options.alert.cam_name || cam.name}`
      : '';
  }
  img.src = `/api/cameras/${cam.id}/stream?t=${Date.now()}`;
  if (caption) {
    const group = cam.group_name || groupName(cam.group_id);
    const stateText = auto ? 'AUTO DETECTION' : (cam.status === 'online' ? 'Jonli efir' : 'Offline');
    caption.textContent = `${cam.name || 'Kamera'} · ${group} · ${cam.model_name || cam.model_id || ''} · ${stateText}`;
  }
  box.hidden = false;
}

function closeCameraZoom() {
  const box = $('#cam-lightbox');
  const img = $('#cam-lightbox-img');
  const alertEl = $('#cam-lightbox-alert');
  if (img) img.src = '';
  if (alertEl) alertEl.hidden = true;
  if (box) {
    box.hidden = true;
    box.classList.remove('detection');
    box.dataset.auto = '0';
  }
  state.zoomCamId = null;
}

// Yangi detection kelganda stream kattalashib (spotlight) ko'rsatilsin.
// 1) foydalanuvchi qo'lda kamera ochmagan bo'lsa yoki
// 2) kattalashgan kamera endi detection bermasa (yoki 15 soniyadan oshsa) — avtomatik.
function handleDetectionZoom(alerts) {
  const active = (alerts || []).filter(
    (alert) => alert && alert.cam_id && !alert.pending && isDetectionAlertRule(alert.rule),
  );
  const box = $('#cam-lightbox');
  const isAutoOpen = !!(box && !box.hidden && box.dataset.auto === '1');
  if (!active.length) {
    state.autoZoomKey = null;
    if (isAutoOpen) closeCameraZoom();
    return;
  }
  if (document.visibilityState === 'hidden') return;
  const top = active[0];
  if (state.autoZoomKey === top.id) return;

  if (isAutoOpen) {
    const currentAlerting = state.zoomCamId && active.some((alert) => alert.cam_id === state.zoomCamId);
    const openAge = Date.now() - Number(box.dataset.openedAt || 0);
    if (currentAlerting && openAge < 15000) return;
  } else if (box && !box.hidden) {
    // Foydalanuvchi hozir qo'lda kamerani ochgan bo'lsa, darhol bostirib kirmaymiz.
    if (Date.now() - Number(box.dataset.openedAt || 0) < 4000) return;
  }
  state.autoZoomKey = top.id;
  openCameraZoom(top.cam_id, { auto: true, alert: top });
  toast(`⚡ ${top.label || top.rule}: ${top.cam_name || top.cam_id}`, 'error');
}

function openEventVideo(id) {
  const event = state.events.find((e) => e.id === id);
  if (!event) return;
  if (!event.video && !event.video_pending) {
    toast('Ushbu hodisa uchun video mavjud emas', 'info');
    return;
  }
  const box = $('#event-lightbox');
  const video = $('#event-lightbox-video');
  const caption = $('#event-lightbox-caption');
  if (!box || !video) return;
  video.src = `/api/events/${event.id}/video?t=${Date.now()}`;
  if (caption) {
    caption.textContent = `${event.label || event.type} · ${event.cam_name || 'Kamera'} · ${fmtDateTime(event.timestamp)}`;
  }
  box.hidden = false;
  video.play().catch(() => {});
}

function closeEventVideo() {
  const box = $('#event-lightbox');
  const video = $('#event-lightbox-video');
  if (video) {
    try {
      video.pause();
      video.removeAttribute('src');
      video.load();
    } catch (e) {}
  }
  if (box) box.hidden = true;
}

function releaseMedia(root) {
  if (!root) return;
  $$('img', root).forEach((img) => {
    const src = img.getAttribute('src') || '';
    if (!img.dataset.stream && !/\/api\/cameras\/[^/]+\/(stream|snapshot)/.test(src)) return;
    img.onload = null;
    img.onerror = null;
    try { img.src = TRANSPARENT_GIF; } catch (error) { /* ignore */ }
    img.removeAttribute('src');
  });
  $$('iframe', root).forEach((frame) => {
    try { frame.src = 'about:blank'; } catch (error) { /* ignore */ }
  });
  $$('video', root).forEach((video) => {
    try {
      video.pause();
      video.removeAttribute('src');
      video.load();
    } catch (error) { /* ignore */ }
  });
}

function liveCameraIdsFor(cameras) {
  const alertCounts = new Map();
  (state.activeAlerts || []).forEach((alert) => {
    if (!alert.cam_id || alert.pending) return;
    if (!isDetectionAlertRule(alert.rule)) return;
    alertCounts.set(alert.cam_id, (alertCounts.get(alert.cam_id) || 0) + 1);
  });
  const ordered = [...(cameras || [])].sort((a, b) => {
    const byAlert = (alertCounts.get(b.id) || 0) - (alertCounts.get(a.id) || 0);
    if (byAlert) return byAlert;
    return (b.status === 'online' ? 1 : 0) - (a.status === 'online' ? 1 : 0);
  });
  const limit = LIVE_STREAM_LIMIT + (alertCounts.size ? LIVE_ALERT_EXTRA : 0);
  return new Set(ordered.slice(0, limit).map((cam) => cam.id));
}

function ensureSnapshotTicker() {
  if (state.timers.thumbs) return;
  state.timers.thumbs = setInterval(refreshSnapshotImages, 1500);
}

function refreshSnapshotImages() {
  if (document.visibilityState === 'hidden') return;
  if (state.view !== 'dashboard' && state.view !== 'cameras') return;
  syncLiveStreamSwitch();
  $$('#view-root img[data-stream][data-live="0"]').forEach((img) => {
    const camId = img.dataset.stream;
    if (!camId) return;
    img.src = `/api/cameras/${camId}/snapshot?t=${Date.now()}`;
  });
}

function bindLiveStreams() {
  if (document.visibilityState === 'hidden') return;
  $$('#view-root [data-stream]').forEach((img) => {
    const camId = img.dataset.stream;
    if (!camId) return;
    const live = img.dataset.live === '1';
    const streamUrl = live
      ? `/api/cameras/${camId}/stream`
      : `/api/cameras/${camId}/snapshot`;
    if (!img.dataset.boundStream) {
      img.dataset.boundStream = '1';
      img.onerror = () => {
        setTimeout(() => {
          if (state.view === 'dashboard' || state.view === 'cameras') {
            const currentLive = img.dataset.live === '1';
            const base = currentLive
              ? `/api/cameras/${camId}/stream`
              : `/api/cameras/${camId}/snapshot`;
            img.src = `${base}?t=${Date.now()}`;
          }
        }, 1800);
      };
    }
    if (!live) {
      img.src = `${streamUrl}?t=${Date.now()}`;
    } else if (!img.src || !img.src.includes(`/api/cameras/${camId}/stream`)) {
      img.src = `${streamUrl}?t=${Date.now()}`;
    }
  });
  ensureSnapshotTicker();
}

function refreshLiveStreams() {
  bindLiveStreams();
}

// Detection paydo bo'lganda kamera kartochkalari snapshotdan jonli oqimga o'tishi
// (yoki aksincha) uchun data-live atributlarini yangilaydi.
function syncLiveStreamSwitch() {
  if (state.view !== 'dashboard' && state.view !== 'cameras') return;
  const liveIds = liveCameraIdsFor(state.cameras || []);
  $$('#view-root [data-stream]').forEach((img) => {
    const camId = img.dataset.stream;
    if (!camId) return;
    const live = liveIds.has(camId) && (state.cameras.find((c) => c.id === camId)?.status === 'online');
    const next = live ? '1' : '0';
    if (img.dataset.live === next) return;
    img.dataset.live = next;
    img.dataset.boundStream = '1';
    img.src = live
      ? `/api/cameras/${camId}/stream?t=${Date.now()}`
      : `/api/cameras/${camId}/snapshot?t=${Date.now()}`;
  });
}

function handleViewClick(event) {
  const action = event.target.closest('[data-action]');
  if (!action) return;
  const id = action.dataset.id;
  const type = action.dataset.action;

  if (type === 'toggle-pwd') {
    const wrap = action.closest('.pwd-input-wrap') || action.closest('.cam-info-pwd-wrap');
    const input = wrap?.querySelector('input');
    const span = wrap?.querySelector('.cam-pwd-val');
    if (input) {
      input.type = input.type === 'password' ? 'text' : 'password';
      action.textContent = input.type === 'password' ? '👁️' : '🙈';
    } else if (span) {
      const isMasked = span.dataset.masked === '1';
      span.textContent = isMasked ? (span.dataset.real || '(bo\'sh)') : '••••••••';
      span.dataset.masked = isMasked ? '0' : '1';
      action.textContent = isMasked ? '🙈' : '👁️';
    }
    return;
  }
  if (type === 'copy-stream') {
    const card = action.closest('[data-camera]');
    const input = card?.querySelector('.cam-stream-input');
    const val = action.dataset.url || (input ? input.value : '');
    if (val) {
      navigator.clipboard?.writeText(val).then(() => {
        toast('Stream URL nusxalandi', 'success');
      }).catch(() => {
        toast('Nusxalab bo\'lmadi', 'error');
      });
    }
    return;
  }
  if (type === 'copy-pwd') {
    const val = action.dataset.pwd || '';
    if (val) {
      navigator.clipboard?.writeText(val).then(() => {
        toast('Parol nusxalandi', 'success');
      }).catch(() => {
        toast('Nusxalab bo\'lmadi', 'error');
      });
    }
    return;
  }

  const tasks = {
    'cam-delete': () => deleteCamera(id),
    'cam-reconnect': () => reconnectCamera(id),
    'cam-save': () => saveCamera(id),
    'model-delete': () => deleteModel(id),
    'save-model-audio': () => saveModelAudio(id),
    'save-model-webhooks': () => saveModelWebhooks(id),
    'add-model-webhook': () => addModelWebhook(id),
    'remove-model-webhook': () => action.closest('[data-webhook-row]')?.remove(),
    'audio-delete': () => deleteAudio(id),
    'user-delete': () => deleteUser(id),
    'save-settings': () => saveSettings(),
    'cam-zoom': () => openCameraZoom(id),
    'event-play': () => openEventVideo(id),
    'open-group': () => openGroup(id || state.groups[0]?.id),
    'group-save': () => saveGroup(id),
    'group-delete': () => deleteGroup(id),
    'dash-search-reset': () => resetDashboardSearch(),
    'event-reset': () => resetEventFilters(),
  };
  const task = tasks[type];
  if (task) Promise.resolve(task()).catch((error) => toast(error.message, 'error'));
}

function handleViewChange(event) {
  const target = event.target;
  if (target.classList.contains('cam-model-select')) {
    const card = target.closest('[data-camera]');
    const model = state.models.find((item) => item.id === target.value);
    const holder = card && card.querySelector('[data-classes]');
    if (holder && model) holder.innerHTML = classChips(model, model.default_classes);
  }
  if (target.matches('.class-chip input')) {
    const chip = target.closest('.class-chip');
    if (chip) chip.classList.toggle('on', target.checked);
  }
  if (target.id === 'add-model') {
    const model = state.models.find((item) => item.id === target.value);
    const holder = $('#add-classes');
    if (holder && model) holder.innerHTML = classChips(model, model.default_classes);
  }
  if (target.id === 'dash-status-filter') {
    state.cameraSearch.status = target.value;
    renderDashboardCameraGrid();
  }
  if (target.id === 'dash-model-filter') {
    state.cameraSearch.model = target.value;
    renderDashboardCameraGrid();
  }
  if (target.id === 'event-rule') {
    state.eventFilters.rule = target.value;
    runEventsSearch();
  }
  if (target.id === 'event-camera') {
    state.eventFilters.cam_id = target.value;
    runEventsSearch();
  }
  if (target.id === 'event-video-only') {
    state.eventFilters.hasVideo = target.checked;
    runEventsSearch();
  }
  if (target.id === 'event-from') {
    state.eventFilters.from = target.value;
    scheduleEventsSearch();
  }
  if (target.id === 'event-to') {
    state.eventFilters.to = target.value;
    scheduleEventsSearch();
  }
}

function handleViewInput(event) {
  const target = event.target;
  if (target.id === 'dash-search') {
    state.cameraSearch.q = target.value;
    renderDashboardCameraGrid();
  }
  if (target.id === 'event-search') {
    state.eventFilters.q = target.value;
    scheduleEventsSearch();
  }
  if (target.id === 'event-from' || target.id === 'event-to') {
    state.eventFilters[target.id === 'event-from' ? 'from' : 'to'] = target.value;
    scheduleEventsSearch();
  }
  if (target.matches('.cam-conf')) {
    const value = target.closest('.conf-line')?.querySelector('.conf-value');
    if (value) value.textContent = `${Math.round(Number(target.value))}%`;
  }
  if (target.id === 'add-conf') {
    const value = $('#add-conf-value');
    if (value) value.textContent = `${Math.round(Number(target.value))}%`;
  }
  if (target.matches('[data-cam-sync]')) {
    const card = target.closest('[data-camera]');
    if (card) {
      const ip = card.querySelector('.cam-ip-input')?.value.trim() || '';
      const user = card.querySelector('.cam-username-input')?.value.trim() || 'admin';
      const pwd = card.querySelector('.cam-password-input')?.value || '';
      const ch = card.querySelector('.cam-channel-input')?.value.trim() || '101';
      const port = card.querySelector('.cam-port-input')?.value.trim() || '554';
      const streamInput = card.querySelector('.cam-stream-input');
      if (streamInput && ip) {
        streamInput.value = `rtsp://${encodeURIComponent(user)}:${encodeURIComponent(pwd)}@${ip}:${port}/Streaming/Channels/${ch}`;
      }
    }
  }
  if (target.matches('[data-cam-stream]')) {
    const card = target.closest('[data-camera]');
    if (card) {
      try {
        const urlStr = target.value.trim();
        if (urlStr.startsWith('rtsp://') || urlStr.startsWith('http://') || urlStr.startsWith('https://')) {
          const match = urlStr.match(/^[a-zA-Z]+:\/\/(?:([^:@\s]+)(?::([^@\s]*))?@)?([^:\/\s]+)(?::(\d+))?(\/[^\s]*)?$/);
          if (match) {
            const user = match[1] ? decodeURIComponent(match[1]) : '';
            const pwd = match[2] ? decodeURIComponent(match[2]) : '';
            const host = match[3] || '';
            const port = match[4] || '554';
            const path = match[5] || '';
            const chMatch = path.match(/(\d+)$/);
            const ch = chMatch ? chMatch[1] : '';

            const ipInput = card.querySelector('.cam-ip-input');
            const userInput = card.querySelector('.cam-username-input');
            const pwdInput = card.querySelector('.cam-password-input');
            const portInput = card.querySelector('.cam-port-input');
            const chInput = card.querySelector('.cam-channel-input');

            if (ipInput && host) ipInput.value = host;
            if (userInput && user) userInput.value = user;
            if (pwdInput && pwd !== undefined) pwdInput.value = pwd;
            if (portInput && port) portInput.value = port;
            if (chInput && ch) chInput.value = ch;
          }
        }
      } catch (e) {}
    }
  }
}

async function handleViewSubmit(event) {
  event.preventDefault();
  const form = event.target;
  try {
    if (form.id === 'add-camera-form') await submitCamera(form);
    if (form.id === 'upload-model-form') await submitModel(form);
    if (form.id === 'upload-audio-form' || form.id === 'upload-audio-model-form') await submitAudio(form);
    if (form.id === 'add-user-form') await submitUser(form);
    if (form.id === 'password-form') await submitPassword(form);
    if (form.id === 'group-create-form') await submitGroup(form);
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* ------------------------------------------------------------------ */
/* Navigation                                                          */
/* ------------------------------------------------------------------ */
async function route() {
  let view = (window.location.hash || '#dashboard').replace('#', '');
  if (!VIEW_META[view]) view = 'dashboard';
  if (!isAdmin() && ADMIN_VIEWS.has(view)) {
    view = 'dashboard';
    window.location.hash = 'dashboard';
    return;
  }
  const seq = ++state.routeSeq;
  state.view = view;
  clearTimers();
  // Sahifalar almashganda ochiq lightbox oqimlari ham yopiladi.
  closeCameraZoom();
  closeEventVideo();
  // Eski sahifadagi MJPEG/iframe ulanishlarini darhol bo'shatamiz. Aks holda
  // brauzer 6 ta ulanish limiti tufayli yangi API so'rovlari navbatda qoladi.
  releaseMedia($('#view-root'));
  $$('.nav-item').forEach((item) => item.classList.toggle('active', item.dataset.view === view));
  const [title, subtitle] = VIEW_META[view];
  $('#page-title').textContent = title;
  $('#page-subtitle').textContent = subtitle;
  $('#view-root').innerHTML = '<div class="loading"><div class="spinner"></div><span>Yuklanmoqda...</span></div>';

  try {
    if (view === 'dashboard') await showDashboard(seq);
    if (view === 'cameras') await showCameras(seq);
    if (view === 'resources') await showResources(seq);
    if (view === 'models') await showModels(seq);
    if (view === 'settings') await showSettings(seq);
    if (view === 'users') await showUsers(seq);
    if (view === 'api') showApi(seq);
    if (view === 'events') await showEvents(seq);
  } catch (error) {
    if (seq !== state.routeSeq) return;
    toast(error.message, 'error');
    $('#view-root').innerHTML = `<div class="empty"><span class="emoji">⚠️</span><h4>Bo'lim yuklanmadi</h4><p>${escapeHtml(error.message)}</p></div>`;
  }
}

function clearTimers() {
  Object.values(state.timers).forEach((timer) => clearInterval(timer));
  state.timers = {};
}

function setView(html) {
  const root = $('#view-root');
  if (!root) return;
  // Har bir qayta renderda eski stream ulanishlarini yopamiz.
  releaseMedia(root);
  root.innerHTML = html;
}

/* ------------------------------------------------------------------ */
/* Data loaders                                                        */
/* ------------------------------------------------------------------ */
async function loadCameras() {
  const data = await api('/api/cameras');
  state.cameras = data.cameras || [];
  state.cameraSummary = data.summary || { total: state.cameras.length, online: 0 };
  updateTopbar();
  if (state.groups.length) renderSidebarGroups();
  return data;
}

async function loadGroups() {
  const data = await api('/api/groups');
  state.groups = data.groups || [];
  ensureActiveGroup();
  renderSidebarGroups();
  return data;
}

async function loadModels() {
  const data = await api('/api/models');
  state.models = data.models || [];
  return data;
}

async function loadAudio() {
  if (!isAdmin()) return;
  const data = await api('/api/audio');
  state.audio = data.audio || [];
}

async function loadSettings() {
  if (!isAdmin()) return;
  const data = await api('/api/settings');
  state.settings = data.rules || {};
  if (data.models) state.models = data.models;
}

async function loadUsers() {
  if (!isAdmin()) return;
  const data = await api('/api/users');
  state.users = data.users || [];
}

async function loadEvents(limit = 30, applyFilters = false) {
  const query = applyFilters ? eventFilterParams(limit) : `limit=${limit}`;
  const data = await api(`/api/events?${query}`);
  state.events = data.events || [];
  state.eventsTotal = Number(data.total ?? state.events.length);
  return state.events;
}

function eventFilterParams(limit = 200) {
  const filters = state.eventFilters;
  const params = new URLSearchParams();
  params.set('limit', String(limit));
  if (filters.q.trim()) params.set('q', filters.q.trim());
  if (filters.rule) params.set('event_type', filters.rule);
  if (filters.cam_id) params.set('cam_id', filters.cam_id);
  if (filters.from) {
    const start = new Date(`${filters.from}T00:00:00`).getTime();
    if (Number.isFinite(start)) params.set('start', String(start / 1000));
  }
  if (filters.to) {
    const end = new Date(`${filters.to}T00:00:00`).getTime();
    if (Number.isFinite(end)) params.set('end', String((end + 86400000) / 1000));
  }
  if (filters.hasVideo) params.set('has_video', 'true');
  return params.toString();
}

function updateTopbar() {
  const total = state.cameraSummary.total ?? state.cameras.length;
  const online = state.cameraSummary.online ?? state.cameras.filter((cam) => cam.status === 'online').length;
  $('#online-text').textContent = `${online} / ${total} kamera online`;
  $('#live-dot').classList.toggle('off', online === 0);
}

/* ------------------------------------------------------------------ */
/* Dashboard                                                           */
/* ------------------------------------------------------------------ */
async function showDashboard(seq = state.routeSeq) {
  await Promise.all([loadGroups(), loadCameras(), loadEvents(20)]);
  if (seq !== state.routeSeq) return;
  ensureActiveGroup();
  renderSidebarGroups();
  renderDashboard();
  state.timers.dashboard = setInterval(refreshDashboard, 2600);
}

function cameraSig(cameras) {
  return (cameras || [])
    .map((cam) => [cam.id, cam.name, cam.group_id || '', cam.model_id, cam.conf, cam.tiling, cam.imgsz, (cam.classes || []).join(','), cam.stream_url || cam.source, cam.ip, cam.username, cam.password, cam.channel].join('|'))
    .join(';');
}

function dashboardSig() {
  const groups = (state.groups || [])
    .map((group) => `${group.id}:${group.name}:${group.parent_id || ''}`)
    .join(',');
  return `${state.activeGroupId || ''}|${groups}|${cameraSig(state.cameras)}`;
}

function dashboardFilterActive() {
  const filters = state.cameraSearch;
  return !!(filters.q.trim() || filters.status || filters.model);
}

function dashboardFilteredCameras(cameras) {
  const filters = state.cameraSearch;
  const query = filters.q.trim().toLowerCase();
  return (cameras || []).filter((cam) => {
    if (filters.status && cam.status !== filters.status) return false;
    if (filters.model && cam.model_id !== filters.model) return false;
    if (!query) return true;
    const haystack = [
      cam.name,
      cam.group_name,
      groupName(cam.group_id),
      cam.host,
      cam.ip,
      cam.model_name,
      cam.model_id,
      cam.status,
      cam.stream_url,
      cam.source,
    ].filter(Boolean).join(' ').toLowerCase();
    return haystack.includes(query);
  });
}

function dashboardSearchHtml(count, total) {
  const filters = state.cameraSearch;
  const models = state.models || [];
  const statusOptions = [
    ['', 'Barcha holatlar'],
    ['online', 'Online'],
    ['connecting', 'Ulanmoqda'],
    ['offline', 'Offline'],
    ['error', 'Xatolik'],
  ];
  return `
    <section class="card dash-search">
      <div class="dash-search-row">
        <input class="input dash-search-input" id="dash-search" value="${escapeHtml(filters.q)}" placeholder="Kamera nomi, IP, guruh, model yoki holat bo'yicha qidirish...">
        <select class="input" id="dash-status-filter" title="Holat bo'yicha filtr">
          ${statusOptions.map(([value, label]) => `<option value="${value}" ${filters.status === value ? 'selected' : ''}>${label}</option>`).join('')}
        </select>
        <select class="input" id="dash-model-filter" title="Model bo'yicha filtr">
          <option value="">Barcha modellar</option>
          ${models.map((model) => `<option value="${escapeHtml(model.id)}" ${filters.model === model.id ? 'selected' : ''}>${escapeHtml(model.name)}</option>`).join('')}
        </select>
        <button class="btn btn-sm" type="button" data-action="dash-search-reset">Tozalash</button>
      </div>
      <div class="dash-search-meta">
        <span id="dash-search-count">${dashboardFilterActive() ? `${count} ta kamera topildi` : `${total} ta kamera`}</span>
        <span class="hint">Nom, IP, guruh, model yoki holat bo'yicha ixtiyoriy filtrdan foydalaning.</span>
      </div>
    </section>`;
}

function updateDashboardSearchCount(filtered, total) {
  const counter = $('#dash-search-count');
  if (!counter) return;
  counter.textContent = dashboardFilterActive()
    ? `${filtered.length} ta kamera topildi (${total} tadan)`
    : `${total} ta kamera`;
}

function renderDashboardCameraGrid() {
  const group = groupById(state.activeGroupId);
  const base = (dashboardFilterActive() || !group) ? (state.cameras || []) : camerasForGroup(group.id);
  const filtered = dashboardFilteredCameras(base);
  const grid = $('#dash-cameras');
  if (grid) {
    releaseMedia(grid);
    grid.innerHTML = dashboardCamerasHtml(filtered, dashboardFilterActive());
    bindLiveStreams();
  }
  updateDashboardSearchCount(filtered, base.length);
}

function resetDashboardSearch() {
  state.cameraSearch = { q: '', status: '', model: '' };
  renderDashboard();
}

function renderDashboard() {
  const cameras = state.cameras || [];
  const online = cameras.filter((cam) => cam.status === 'online').length;
  const group = ensureActiveGroup();
  const visible = (dashboardFilterActive() || !group) ? cameras : camerasForGroup(group.id);
  const filtered = dashboardFilteredCameras(visible);
  const onlineVisible = visible.filter((cam) => cam.status === 'online').length;
  const listHint = group
    ? `${visible.length} ta kamera · ${onlineVisible} online`
    : "Guruh tanlanmagani uchun barcha kameralar ko'rsatilmoqda";
  state.dashboardSig = dashboardSig();
  updateTopbar();

  setView(`
    ${dashboardSearchHtml(filtered.length, visible.length)}
    <div class="grid grid-2">
      ${statCard('🎥', 'Kameralar', `${cameras.length}`, `Online: ${online}`, 'orange')}
      ${statCard('📡', 'Online oqim', `${online}`, online ? 'Barcha oqimlar ishlayapti' : 'Kamera ulanmagan', 'green')}
    </div>
    <div class="section-head" style="margin-top:16px">
      <div>
        <h3>${group ? escapeHtml(group.name) : 'Barcha kameralar'}</h3>
        <p>${listHint} · kattalashtirish uchun kamerani bosing</p>
      </div>
      <div class="row">
        ${isAdmin() ? '<a class="btn btn-sm" href="#settings">Guruhlar sozlamasi</a>' : ''}
        <a class="btn btn-sm" href="#cameras">Kameralar</a>
      </div>
    </div>
    <div class="camera-grid" id="dash-cameras">${dashboardCamerasHtml(filtered, dashboardFilterActive())}</div>
  `);
  bindLiveStreams();
  openPendingCameraZoom();
}

function statCard(icon, label, value, foot, color) {
  return `
    <div class="card stat-card">
      <div class="stat-icon ${color}">${icon}</div>
      <div class="stat-body">
        <span class="stat-value">${escapeHtml(value)}</span>
        <span class="stat-label">${escapeHtml(label)}</span>
        <span class="stat-foot">${escapeHtml(foot)}</span>
      </div>
    </div>`;
}

function dashboardCamerasHtml(cameras = state.cameras, searching = false) {
  if (!cameras.length) {
    const message = searching
      ? "Qidiruv shartlariga mos kamera topilmadi. Filtrlarni o'zgartirib qayta urinib ko'ring."
      : state.groups.length
        ? 'Bu guruhga kamera biriktirilmagan. Kameralar bo\'limida kamera qo\'shing yoki guruhni o\'zgartiring.'
        : 'Kameralar bo\'limida IP, login va parol orqali kamera qo\'shing.';
    return `<div class="empty" style="grid-column:1/-1"><span class="emoji">📷</span><h4>Kamera yo'q</h4><p>${message}</p></div>`;
  }
  const liveIds = liveCameraIdsFor(cameras);
  return cameras.map((cam) => {
    const counts = normalizeCounts(cam.counts);
    const detected = (state.activeAlerts || []).some((alert) => alert.cam_id === cam.id && !alert.pending && isDetectionAlertRule(alert.rule));
    return `
      <div class="camera-card card ${detected ? 'detected' : ''}" data-camera="${cam.id}">
        <div class="camera-media" data-action="cam-zoom" data-id="${cam.id}" title="Kattalashtirish">
          <span class="cam-zoom-hint">🔍 Kattalashtirish</span>
          <img data-stream="${cam.id}" data-live="${liveIds.has(cam.id) ? '1' : '0'}" alt="${escapeHtml(cam.name)}">
          <div class="cam-overlay">
            <div>
              <div class="cam-name">${escapeHtml(cam.name)}</div>
              <div class="cam-sub">${escapeHtml(cam.group_name || groupName(cam.group_id))} · ${escapeHtml(cam.model_name || cam.model_id)} · ${escapeHtml(cam.host || '')}</div>
            </div>
            <div class="cam-chips">
              <span class="cam-chip">${escapeHtml(statusLabel(cam.status))}</span>
              <span class="cam-chip" data-dash-fps="${cam.id}">${cam.fps || 0} FPS</span>
            </div>
          </div>
        </div>
        <div class="camera-body">
          <div class="cam-meta">
            <span class="pill-status ${statusClass(cam.status)}" data-dash-status="${cam.id}"><span class="dot"></span>${escapeHtml(statusLabel(cam.status))}</span>
            <div class="row" style="gap:5px" data-dash-counts="${cam.id}">${countBadges(counts)}</div>
          </div>
          <div class="cam-stats">
            <span><b>${cam.infer_ms || 0}</b> ms inference</span>
            <span><b>${cam.conf ? Math.round(cam.conf * 100) : 0}%</b> ishonch</span>
            <span><b>${(cam.classes || []).length}</b> class faol</span>
          </div>
        </div>
      </div>`;
  }).join('');
}

async function refreshDashboard() {
  if (state.view !== 'dashboard') return;
  try {
    const [camData, groupData, eventData] = await Promise.all([
      api('/api/cameras'),
      api('/api/groups'),
      api('/api/events?limit=20'),
    ]);
    if (state.view !== 'dashboard') return;
    state.cameras = camData.cameras || [];
    state.cameraSummary = camData.summary || state.cameraSummary;
    state.groups = groupData.groups || state.groups;
    state.events = eventData.events || [];
    ensureActiveGroup();
    updateTopbar();
    updateSidebarCameraStates();
    updateSidebarAlertStates();
    if (dashboardSig() !== state.dashboardSig) {
      renderDashboard();
      return;
    }
    renderDashboardDynamic();
    refreshLiveStreams();
    syncLiveStreamSwitch();
  } catch (error) {
    /* poll xatolarini jim o'tkazamiz */
  }
}

function renderDashboardDynamic() {
  const group = groupById(state.activeGroupId);
  const visible = group ? camerasForGroup(group.id) : state.cameras;
  const cards = $$('#view-root .stat-card .stat-value');
  if (cards[0]) cards[0].textContent = String(state.cameras.length);
  if (cards[1]) cards[1].textContent = String(state.cameras.filter((cam) => cam.status === 'online').length);
  state.cameras.forEach((cam) => {
    const status = document.querySelector(`[data-dash-status="${cam.id}"]`);
    if (status) {
      status.className = `pill-status ${statusClass(cam.status)}`;
      status.innerHTML = `<span class="dot"></span>${escapeHtml(statusLabel(cam.status))}`;
    }
    const counts = document.querySelector(`[data-dash-counts="${cam.id}"]`);
    if (counts) counts.innerHTML = countBadges(normalizeCounts(cam.counts));
    const fps = document.querySelector(`[data-dash-fps="${cam.id}"]`);
    if (fps) fps.textContent = `${cam.fps || 0} FPS`;
  });
  visible.forEach((cam) => {
    const card = document.querySelector(`#dash-cameras [data-camera="${cam.id}"]`);
    if (!card) return;
    const detected = (state.activeAlerts || []).some((alert) => alert.cam_id === cam.id && !alert.pending && isDetectionAlertRule(alert.rule));
    card.classList.toggle('detected', detected);
  });
}

function eventIpFor(event) {
  if (event.cam_ip) return event.cam_ip;
  const cam = state.cameras.find((item) => item.id === event.cam_id);
  return cam?.host || '';
}

function eventVideoCell(event, compact) {
  if (!event.video) {
    const inner = event.video_pending
      ? '<span class="badge yellow">📹 Yozilmoqda...</span>'
      : '<span class="muted small">Video yo\'q</span>';
    return `<td class="mono small">${inner}</td>`;
  }
  const videoSrc = `/api/events/${event.id}/video`;
  const videoStyle = compact
    ? 'width:100%;height:64px;object-fit:cover;border:1px solid var(--border);border-radius:6px;background:#0d1320'
    : 'width:100%;height:180px;object-fit:cover;border:1px solid var(--border);border-radius:8px;background:#0d1320';
  return `
    <td class="mono small">
      <video class="event-video" controls playsinline preload="metadata" src="${videoSrc}" style="${videoStyle}"></video>
    </td>`;
}

function eventsTableHtml(events, compact = false) {
  if (!events || !events.length) {
    return `<div class="empty"><span class="emoji">📭</span><h4>Hodisalar yo'q</h4><p>Alert tasdiqlanganda bu yerda ko'rinadi.</p></div>`;
  }
  return `
    <div class="table-wrap">
      <table>
        <thead><tr><th>Sana / vaqt</th><th>Kamera</th><th>Kamera IP</th><th>Tur</th><th>Ishonch</th>${compact ? '' : '<th>Video</th>'}</tr></thead>
        <tbody>
          ${events.map((event) => `
            <tr>
              <td class="mono small">${fmtDateTime(event.timestamp)}</td>
              <td>${escapeHtml(event.cam_name || '—')}</td>
              <td class="mono small">${escapeHtml(eventIpFor(event) || '—')}</td>
              <td><span class="badge ${event.type === 'fire' || event.type === 'no_helmet' ? 'red' : event.type === 'smoke' ? 'yellow' : 'blue'}">${escapeHtml(event.label || event.type)}</span></td>
              <td class="mono small">${Math.round((event.conf || 0) * 100)}%</td>
              ${eventVideoCell(event, compact)}
            </tr>`).join('')}
        </tbody>
      </table>
    </div>`;
}

/* ------------------------------------------------------------------ */
/* Events page                                                         */
/* ------------------------------------------------------------------ */
function eventsSig(events) {
  return (events || [])
    .map((event) => [event.id, event.video || '', event.video_pending ? 1 : 0, event.timestamp].join('|'))
    .join(';');
}

function eventsVideoBusy() {
  const lightbox = $('#event-lightbox');
  if (lightbox && !lightbox.hidden) return true;
  return $$('#view-root video').some((video) => !video.ended && (video.currentTime > 0 || !video.paused));
}

function eventRuleLabel(key) {
  if (RULE_INFO[key]?.title) return RULE_INFO[key].title;
  const seen = (state.events || []).find((event) => event.type === key && event.label);
  return seen?.label || classLabel(key);
}

function eventRuleOptions(selected) {
  const keys = Object.keys(RULE_INFO);
  (state.events || []).forEach((event) => {
    const type = event.type || '';
    if (type && !keys.includes(type)) keys.push(type);
  });
  if (selected && !keys.includes(selected)) keys.push(selected);
  return keys.map((value) => `<option value="${escapeHtml(value)}" ${value === selected ? 'selected' : ''}>${escapeHtml(eventRuleLabel(value))}</option>`).join('');
}

function eventCameraOptions(selected) {
  return (state.cameras || []).map((cam) => `<option value="${escapeHtml(cam.id)}" ${cam.id === selected ? 'selected' : ''}>${escapeHtml(cam.name || cam.host || cam.id)}</option>`).join('');
}

function eventsFilterHtml() {
  const filters = state.eventFilters;
  return `
    <section class="card events-filters-card">
      <div class="events-filters">
        <div class="events-filter-field grow">
          <label>Qidiruv</label>
          <input class="input" id="event-search" value="${escapeHtml(filters.q)}" placeholder="Kamera, IP, tur yoki sana (masalan 2026-11-13)...">
        </div>
        <div class="events-filter-field">
          <label>Kalendar: dan</label>
          <input class="input" id="event-from" type="date" value="${escapeHtml(filters.from)}">
        </div>
        <div class="events-filter-field">
          <label>Kalendar: gacha</label>
          <input class="input" id="event-to" type="date" value="${escapeHtml(filters.to)}">
        </div>
        <div class="events-filter-field">
          <label>Tur</label>
          <select class="input" id="event-rule">
            <option value="">Barcha turlar</option>
            ${eventRuleOptions(filters.rule)}
          </select>
        </div>
        <div class="events-filter-field">
          <label>Kamera</label>
          <select class="input" id="event-camera">
            <option value="">Barcha kameralar</option>
            ${eventCameraOptions(filters.cam_id)}
          </select>
        </div>
        <div class="events-filter-field events-check">
          <label class="inline"><input type="checkbox" id="event-video-only" ${filters.hasVideo ? 'checked' : ''}> Faqat videoli</label>
        </div>
        <button class="btn btn-sm" type="button" data-action="event-reset">Tozalash</button>
      </div>
      <div class="events-filter-meta">
        <span id="events-count">${state.events.length} ta hodisa</span>
        <span class="hint">Kalendar, tur, kamera yoki matn bo'yicha qidiring. Videolar 10 kundan keyin avtomatik o'chiriladi.</span>
      </div>
    </section>`;
}

function updateEventsCount() {
  const counter = $('#events-count');
  if (!counter) return;
  const shown = state.events.length;
  const total = Number(state.eventsTotal || shown);
  counter.textContent = total > shown ? `${shown} ta ko'rsatilmoqda · jami ${total} ta` : `${shown} ta hodisa`;
  const badge = $('#events-badge');
  if (badge) badge.textContent = `${total} ta`;
}

function renderEventsList() {
  const holder = $('#events-list');
  if (holder) holder.innerHTML = eventsTableHtml(state.events, false);
  updateEventsCount();
}

function runEventsSearch() {
  state.eventQuerySeq += 1;
  refreshEventsFiltered();
}

function scheduleEventsSearch() {
  state.eventQuerySeq += 1;
  clearTimeout(state.eventSearchTimer);
  state.eventSearchTimer = setTimeout(refreshEventsFiltered, 280);
}

async function refreshEventsFiltered() {
  const seq = state.eventQuerySeq;
  let data;
  try {
    data = await api(`/api/events?${eventFilterParams(200)}`);
  } catch (error) {
    return;
  }
  if (seq !== state.eventQuerySeq || state.view !== 'events') return;
  state.events = data.events || [];
  state.eventsTotal = Number(data.total ?? state.events.length);
  state.eventsSig = eventsSig(state.events);
  renderEventsList();
}

function resetEventFilters() {
  state.eventFilters = { q: '', rule: '', cam_id: '', from: '', to: '', hasVideo: false };
  state.eventQuerySeq += 1;
  renderEventsPage();
  refreshEventsFiltered();
}

async function showEvents(seq = state.routeSeq) {
  await loadEvents(200, true);
  if (seq !== state.routeSeq) return;
  state.eventsSig = eventsSig(state.events);
  renderEventsPage();
  state.timers.events = setInterval(refreshEventsPoll, 3000);
}

async function refreshEventsPoll() {
  if (state.view !== 'events' || eventsVideoBusy()) return;
  const seq = state.eventQuerySeq;
  let data;
  try {
    data = await api(`/api/events?${eventFilterParams(200)}`);
  } catch (error) {
    return;
  }
  if (seq !== state.eventQuerySeq) return;
  const events = data.events || [];
  state.eventsTotal = Number(data.total ?? events.length);
  const sig = eventsSig(events);
  if (sig !== state.eventsSig) {
    state.events = events;
    state.eventsSig = sig;
    renderEventsList();
  } else {
    updateEventsCount();
  }
}

function renderEventsPage() {
  setView(`
    <div class="section-head">
      <div>
        <h3>Hodisalar
          <span class="badge" id="events-badge">${state.eventsTotal || state.events.length} ta</span>
        </h3>
        <p>7-soniyali alert video va hodisalar tarixi</p>
      </div>
      <button class="btn btn-sm" id="refresh-events">Yangilash</button>
    </div>
    ${eventsFilterHtml()}
    <div class="events-list" id="events-list">${eventsTableHtml(state.events, false)}</div>
  `);
  updateEventsCount();
  $('#refresh-events')?.addEventListener('click', () => runEventsSearch());
}

/* ------------------------------------------------------------------ */
/* Cameras page                                                        */
/* ------------------------------------------------------------------ */
async function showCameras(seq = state.routeSeq) {
  await Promise.all([loadGroups(), loadCameras()]);
  if (seq !== state.routeSeq) return;
  renderCamerasPage();
  state.timers.cameras = setInterval(refreshCameraStats, 2000);
}

function renderCamerasPage() {
  state.cameraSig = cameraSig(state.cameras);
  const admin = isAdmin();
  setView(`
    ${admin ? addCameraCard() : `<div class="card" style="margin-bottom:16px"><div class="row"><span class="badge blue">Kuzatuvchi rejimi</span><span class="muted small">Siz faqat kameralarni ko'rishingiz mumkin. O'zgartirish uchun superadmin bilan bog'laning.</span></div></div>`}
    <div class="section-head">
      <div><h3>Kamera oqimlari</h3><p>${state.cameras.length} ta kamera · ${state.cameraSummary.online || 0} online · live MJPEG</p></div>
      <button class="btn btn-sm" id="refresh-cams">Yangilash</button>
    </div>
    <div class="camera-grid" id="camera-grid">${cameraCardsHtml(admin)}</div>
  `);
  bindLiveStreams();
  $('#refresh-cams')?.addEventListener('click', async () => {
    await loadCameras();
    renderCamerasPage();
  });
}

function addCameraCard() {
  const firstModel = state.models[0];
  return `
    <section class="card" style="margin-bottom:16px">
      <div class="card-title">
        <div><h4>Hikvision kamera qo'shish</h4><p>Faqat IP, login va parol kerak — RTSP manzil avtomatik yasaladi</p></div>
        <span class="badge orange">Hikvision</span>
      </div>
      <form id="add-camera-form" class="form-grid">
        <div class="field"><label>Nomi (ixtiyoriy)</label><input class="input" name="name" placeholder="Masalan: Ombor kirish"></div>
        <div class="field"><label>IP manzil</label><input class="input" name="ip" placeholder="192.168.1.64" required></div>
        <div class="field"><label>Login</label><input class="input" name="username" placeholder="admin" value="admin" required></div>
        <div class="field"><label>Parol</label><input class="input" name="password" type="password" placeholder="Kamera paroli" required></div>
        <div class="field"><label>Kanal</label><input class="input" name="channel" value="101" placeholder="101"><span class="hint">101 — 1-kanal asosiy oqim, 102 — sub-stream</span></div>
        <div class="field"><label>Model</label><select class="input" id="add-model" name="model_id">
          ${state.models.map((model) => `<option value="${escapeHtml(model.id)}" ${model.id === firstModel?.id ? 'selected' : ''}>${escapeHtml(model.name)}</option>`).join('')}
        </select></div>
        <div class="field span-2"><label>Guruh</label><select class="input" name="group_id" required>${groupOptions(state.activeGroupId)}</select><span class="hint">Kamera shu guruh ostida ko'rinadi.</span></div>
        <div class="field span-2">
          <label>Detection classlari</label>
          <div class="class-chips" id="add-classes">${firstModel ? classChips(firstModel, firstModel.default_classes) : ''}</div>
          <span class="hint">Model faqat tanlangan classlarni aniqlaydi.</span>
        </div>
        <div class="field span-2">
          <label>Ishonch chegarasi (confidence threshold)</label>
          <div class="conf-line"><input type="range" id="add-conf" name="conf" min="5" max="95" value="25"><span class="conf-value" id="add-conf-value">25%</span></div>
          <span class="hint">Past qiymat ko'proq aniqlaydi, yuqori qiymat noto'g'ri signalni kamaytiradi.</span>
        </div>
        <div class="field span-2">
          <label>Uzoq obyekt rejimi (kichik obyektlar)</label>
          <div class="ctrl-row" style="gap:8px">
            <select class="input" id="add-tiling" name="tiling">${tilingOptions(0)}</select>
            <select class="input" id="add-imgsz" name="imgsz">${imgszOptions(640)}</select>
          </div>
          <span class="hint">Kadr 2×2 yoki 3×3 bo'laklarga bo'linib tahlil qilinadi — uzoqdagi kichik obyektlar ham topiladi. GPU yuklanishi ortadi.</span>
        </div>
        <div class="span-2 row">
          <button class="btn btn-primary" type="submit">Kamerani qo'shish</button>
          <span class="muted small">Qo'shilgach oqim avtomatik ochiladi va detection darhol boshlanadi.</span>
        </div>
      </form>
    </section>`;
}

function cameraCardsHtml(admin) {
  if (!state.cameras.length) {
    return `<div class="empty" style="grid-column:1/-1"><span class="emoji">📷</span><h4>Kamera yo'q</h4><p>${admin ? 'Yuqoridagi forma orqali Hikvision kamera qo\'shing.' : 'Superadmin kamera qo\'shmagan.'}</p></div>`;
  }
  const liveIds = liveCameraIdsFor(state.cameras);
  return state.cameras.map((cam) => cameraCard(cam, admin, liveIds.has(cam.id))).join('');
}

function cameraCard(cam, admin, isLive = false) {
  const model = state.models.find((item) => item.id === cam.model_id);
  const counts = normalizeCounts(cam.counts);
  const streamUrl = cam.stream_url || cam.source_raw || cam.source || '';
  const detectionStreamUrl = cam.detection_stream_url || `/api/cameras/${cam.id}/stream`;
  const detectionStreamFull = detectionStreamUrl.startsWith('http')
    ? detectionStreamUrl
    : `${window.location.origin}${detectionStreamUrl}`;
  const camIp = cam.ip || cam.host || '';
  const camUser = cam.username || 'admin';
  const camPwd = cam.password || '';
  const camChannel = cam.channel || '101';
  const camPort = cam.port || 554;

  const infoPanel = `
    <div class="cam-info-panel">
      <div class="cam-info-grid">
        <div class="cam-info-item">
          <span class="cam-info-lbl">IP manzil</span>
          <span class="cam-info-val"><b>${escapeHtml(camIp || '—')}</b><span class="muted small">:${camPort}</span></span>
        </div>
        <div class="cam-info-item">
          <span class="cam-info-lbl">Login</span>
          <span class="cam-info-val"><code>${escapeHtml(camUser)}</code></span>
        </div>
        <div class="cam-info-item">
          <span class="cam-info-lbl">Parol</span>
          <span class="cam-info-val cam-info-pwd-wrap">
            <code class="cam-pwd-val" data-masked="1" data-real="${escapeHtml(camPwd)}">••••••••</code>
            <button type="button" class="mini-icon-btn" data-action="toggle-pwd" title="Parolni ko'rsatish/yashirish">👁️</button>
            <button type="button" class="mini-icon-btn" data-action="copy-pwd" data-pwd="${escapeHtml(camPwd)}" title="Parolni nusxalash">📋</button>
          </span>
        </div>
        <div class="cam-info-item">
          <span class="cam-info-lbl">Kanal</span>
          <span class="cam-info-val"><span class="badge blue">${escapeHtml(camChannel)}</span></span>
        </div>
      </div>
      <div class="cam-stream-row">
        <span class="cam-info-lbl">Detection stream URL:</span>
        <code class="cam-stream-code" title="${escapeHtml(detectionStreamFull)}">${escapeHtml(detectionStreamFull)}</code>
        <button type="button" class="copy-url-btn" data-action="copy-stream" data-url="${escapeHtml(detectionStreamFull)}" title="Detection stream URL nusxalash">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
        </button>
      </div>
    </div>`;

  const controls = admin ? `
    <div class="cam-controls" data-cam-controls="${cam.id}">
      <div class="ctrl-row">
        <div><label>Nomi</label><input class="input cam-name-input" value="${escapeHtml(cam.name)}" placeholder="Kamera nomi"></div>
        <div><label>Model</label><select class="input cam-model-select">${modelOptions(cam.model_id)}</select></div>
      </div>
      <div>
        <label>Guruh</label>
        <select class="input cam-group-select">${groupOptions(cam.group_id, !state.groups.length)}</select>
        <span class="hint">Kamera qaysi guruh sahifasida ko'rinishini belgilaydi.</span>
      </div>
      <div class="ctrl-row">
        <div><label>IP manzil</label><input class="input cam-ip-input" data-cam-sync="${cam.id}" value="${escapeHtml(camIp)}" placeholder="192.168.1.64"></div>
        <div><label>Login</label><input class="input cam-username-input" data-cam-sync="${cam.id}" value="${escapeHtml(camUser)}" placeholder="admin"></div>
      </div>
      <div class="ctrl-row">
        <div>
          <label>Parol</label>
          <div class="pwd-input-wrap">
            <input class="input cam-password-input" type="password" data-cam-sync="${cam.id}" value="${escapeHtml(camPwd)}" placeholder="Kamera paroli">
            <button type="button" class="icon-toggle-pwd" data-action="toggle-pwd" title="Ko'rsatish/yashirish">👁️</button>
          </div>
        </div>
        <div class="ctrl-row" style="gap:6px">
          <div><label>Kanal</label><input class="input cam-channel-input" data-cam-sync="${cam.id}" value="${escapeHtml(camChannel)}" placeholder="101"></div>
          <div><label>Port</label><input class="input cam-port-input" data-cam-sync="${cam.id}" type="number" value="${camPort}" placeholder="554"></div>
        </div>
      </div>
      <div>
        <label>Stream URL (RTSP)</label>
        <div class="stream-url-edit-wrap">
          <input class="input cam-stream-input" data-cam-stream="${cam.id}" value="${escapeHtml(streamUrl)}" placeholder="rtsp://admin:parol@ip:554/Streaming/Channels/101">
          <button class="btn btn-sm" type="button" data-action="copy-stream" title="Nusxalash">📋 Nusxa</button>
        </div>
        <span class="hint">IP, login yoki parol o'zgarsa stream URL avtomatik yangilanadi; yoki to'g'ridan-to'g'ri yangi RTSP manzil kiriting.</span>
      </div>
      <div>
        <label>Detection stream URL (MJPEG)</label>
        <div class="stream-url-edit-wrap">
          <input class="input" readonly value="${escapeHtml(detectionStreamFull)}" title="${escapeHtml(detectionStreamFull)}">
          <button class="btn btn-sm" type="button" data-action="copy-stream" data-url="${escapeHtml(detectionStreamFull)}" title="Detection stream URL nusxalash">📋 Nusxa</button>
        </div>
        <span class="hint">AI detection overlay bilan MJPEG oqim — brauzer, VLC yoki tashqi tizimdan ochish mumkin.</span>
      </div>
      <div>
        <label>Detection classlari</label>
        <div class="class-chips" data-classes>${classChips(model, cam.classes)}</div>
      </div>
      <div>
        <label>Ishonch chegarasi</label>
        <div class="conf-line"><input class="cam-conf" type="range" min="5" max="95" value="${Math.round((cam.conf || 0.25) * 100)}"><span class="conf-value">${Math.round((cam.conf || 0.25) * 100)}%</span></div>
      </div>
      <div>
        <label>Uzoq obyekt rejimi</label>
        <div class="ctrl-row" style="gap:8px">
          <select class="input cam-tiling">${tilingOptions(cam.tiling)}</select>
          <select class="input cam-imgsz">${imgszOptions(cam.imgsz)}</select>
        </div>
        <span class="hint">2×2 / 3×3 — kadr bo'laklab tahlil qilinadi, uzoqdagi kichik obyektlar ham aniqlanadi. GPU yuklanishi ortadi.</span>
      </div>
      <div class="row">
        <button class="btn btn-primary btn-sm" data-action="cam-save" data-id="${cam.id}">Saqlash</button>
        <button class="btn btn-sm" data-action="cam-reconnect" data-id="${cam.id}">Qayta ulash</button>
        <button class="btn btn-danger btn-sm" data-action="cam-delete" data-id="${cam.id}">O'chirish</button>
      </div>
    </div>` : '';

  return `
    <div class="camera-card card" data-camera="${cam.id}">
      <div class="camera-media" data-action="cam-zoom" data-id="${cam.id}" title="Kattalashtirish">
        <img data-stream="${cam.id}" data-live="${isLive ? '1' : '0'}" alt="${escapeHtml(cam.name)}">
        <div class="cam-overlay">
          <div>
            <div class="cam-name">${escapeHtml(cam.name)}</div>
            <div class="cam-sub">${escapeHtml(cam.group_name || groupName(cam.group_id))} · ${escapeHtml(cam.model_name || cam.model_id)} · ${escapeHtml(camIp || '')}</div>
          </div>
          <div class="cam-chips">
            <span class="cam-chip" data-chip-fps>${cam.fps || 0} FPS</span>
            <span class="cam-chip" data-chip-ms>${cam.infer_ms || 0} ms</span>
          </div>
        </div>
      </div>
      <div class="camera-body">
        <div class="cam-meta">
          <span class="pill-status ${statusClass(cam.status)}" data-cam-status="${cam.id}"><span class="dot"></span>${escapeHtml(statusLabel(cam.status))}</span>
          <div class="row" style="gap:5px" data-counts="${cam.id}">${countBadges(counts)}</div>
        </div>
        <div class="cam-stats">
          <span>FPS <b data-stat="fps-${cam.id}">${cam.fps || 0}</b></span>
          <span>Inference <b data-stat="ms-${cam.id}">${cam.infer_ms || 0}</b> ms</span>
          <span>Ishonch <b data-stat="conf-${cam.id}">${Math.round((cam.conf || 0) * 100)}%</b></span>
          <span>Uzoq rejim <b>${cam.tiling ? `${cam.tiling}×${cam.tiling}` : 'off'}</b></span>
          <span>Imgsz <b>${cam.imgsz || 640}</b></span>
          <span>O'lcham <b>${cam.frame_width || 0}×${cam.frame_height || 0}</b></span>
        </div>
        <div class="det-list" data-dets="${cam.id}">${detPills(cam.detections)}</div>
        ${infoPanel}
        ${controls}
      </div>
    </div>`;
}

function modelOptions(selected) {
  return state.models.map((model) => `<option value="${escapeHtml(model.id)}" ${model.id === selected ? 'selected' : ''}>${escapeHtml(model.name)}</option>`).join('');
}

function tilingOptions(selected) {
  const value = Number(selected || 0);
  const items = [
    [0, "O'chirilgan (oddiy)"],
    [2, '2×2 — uzoq obyektlar'],
    [3, '3×3 — juda uzoq / kichik'],
  ];
  return items.map(([val, label]) => `<option value="${val}" ${val === value ? 'selected' : ''}>${label}</option>`).join('');
}

function imgszOptions(selected) {
  const value = Number(selected || 640);
  return [640, 960, 1280].map((val) => `<option value="${val}" ${val === value ? 'selected' : ''}>${val} px</option>`).join('');
}

function classChips(model, selected) {
  if (!model) return '';
  const chosen = new Set((selected || []).map(norm));
  return (model.classes || []).map((cls) => {
    const on = chosen.has(norm(cls));
    return `<label class="class-chip ${on ? 'on' : ''}"><input type="checkbox" value="${escapeHtml(cls)}" ${on ? 'checked' : ''}><span>${escapeHtml(classLabel(cls))}</span></label>`;
  }).join('');
}

function normalizeCounts(counts) {
  const result = { fire: 0, smoke: 0, person: 0, noHelmet: 0, helmet: 0, total: 0 };
  Object.entries(counts || {}).forEach(([key, value]) => {
    const name = norm(key);
    const amount = Number(value) || 0;
    result.total += amount;
    if (['fire', 'olov', 'flame'].includes(name)) result.fire += amount;
    if (['smoke', 'tutun', 'duman'].includes(name)) result.smoke += amount;
    if (['person', 'odam', 'people', 'human'].includes(name)) result.person += amount;
    if (['kaskasiz', 'no_helmet', 'nohelmet', 'helmet_off', 'no_hardhat'].includes(name)) result.noHelmet += amount;
    if (['kaska', 'helmet', 'hardhat'].includes(name)) result.helmet += amount;
  });
  return result;
}

function countBadges(counts) {
  const items = [];
  if (counts.fire) items.push(`<span class="badge red">🔥 ${counts.fire}</span>`);
  if (counts.smoke) items.push(`<span class="badge yellow">💨 ${counts.smoke}</span>`);
  if (counts.noHelmet) items.push(`<span class="badge red">🪖 ${counts.noHelmet}</span>`);
  if (counts.person) items.push(`<span class="badge blue">👤 ${counts.person}</span>`);
  if (counts.helmet) items.push(`<span class="badge green">⛑ ${counts.helmet}</span>`);
  return items.join('') || '<span class="badge">Aniqlangan obyekt yo\'q</span>';
}

function detPills(detections) {
  if (!detections || !detections.length) return '<span class="muted small">Detection kutulmoqda...</span>';
  return detections.slice(0, 10).map((det) => {
    const key = norm(det.class);
    return `<span class="det-pill ${escapeHtml(key)}">${escapeHtml(det.label || classLabel(det.class))} ${Math.round((det.conf || 0) * 100)}%</span>`;
  }).join('');
}

async function submitCamera(form) {
  const data = new FormData(form);
  const classes = $$('#add-classes input:checked').map((input) => input.value);
  if (!classes.length) throw new Error('Kamida bitta detection class tanlang');
  const payload = {
    name: String(data.get('name') || '').trim(),
    ip: String(data.get('ip') || '').trim(),
    username: String(data.get('username') || '').trim(),
    password: String(data.get('password') || ''),
    channel: String(data.get('channel') || '101').trim() || '101',
    model_id: String(data.get('model_id') || ''),
    classes,
    conf: Math.max(0.01, Math.min(0.99, Number(data.get('conf') || 25) / 100)),
    tiling: Number(data.get('tiling') || 0),
    imgsz: Number(data.get('imgsz') || 640),
    group_id: String(data.get('group_id') || ''),
  };
  const button = form.querySelector('button[type="submit"]');
  if (button) { button.disabled = true; button.textContent = 'Qo\'shilmoqda...'; }
  try {
    await api('/api/cameras', { method: 'POST', body: payload });
    toast('Kamera qo\'shildi, oqim ochilmoqda', 'success');
    await loadCameras();
    renderCamerasPage();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Kamerani qo\'shish'; }
  }
}

async function saveCamera(id) {
  const card = $(`[data-camera="${id}"]`);
  if (!card) return;
  const name = card.querySelector('.cam-name-input')?.value.trim() || '';
  const ip = card.querySelector('.cam-ip-input')?.value.trim() || '';
  const username = card.querySelector('.cam-username-input')?.value.trim() || '';
  const password = card.querySelector('.cam-password-input')?.value || '';
  const channel = card.querySelector('.cam-channel-input')?.value.trim() || '101';
  const port = parseInt(card.querySelector('.cam-port-input')?.value || '554', 10) || 554;
  const source = card.querySelector('.cam-stream-input')?.value.trim() || '';
  const modelId = card.querySelector('.cam-model-select')?.value;
  const classes = $$('.class-chip input:checked', card).map((input) => input.value);
  const conf = Number(card.querySelector('.cam-conf')?.value || 25) / 100;
  const tiling = Number(card.querySelector('.cam-tiling')?.value || 0);
  const imgsz = Number(card.querySelector('.cam-imgsz')?.value || 640);
  const groupId = card.querySelector('.cam-group-select')?.value || '';
  if (!classes.length) throw new Error('Kamida bitta detection class tanlang');

  const btn = card.querySelector('[data-action="cam-save"]');
  if (btn) { btn.disabled = true; btn.textContent = 'Saqlanmoqda...'; }
  try {
    await api(`/api/cameras/${id}`, {
      method: 'PATCH',
      body: { name, ip, username, password, channel, port, source, conf, model_id: modelId, classes, tiling, imgsz, group_id: groupId },
    });
    toast('Kamera sozlamalari saqlandi', 'success');
    await loadCameras();
    renderCamerasPage();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Saqlash'; }
  }
}

async function reconnectCamera(id) {
  await api(`/api/cameras/${id}/reconnect`, { method: 'POST' });
  toast('Kamera qayta ulanmoqda', 'success');
  setTimeout(async () => {
    await loadCameras();
    if (state.view === 'cameras') renderCamerasPage();
  }, 1800);
}

async function deleteCamera(id) {
  const cam = state.cameras.find((item) => item.id === id);
  if (!confirm(`"${cam?.name || id}" kamerasi o'chirilsinmi?`)) return;
  await api(`/api/cameras/${id}`, { method: 'DELETE' });
  toast('Kamera o\'chirildi', 'success');
  await loadCameras();
  renderCamerasPage();
}

async function refreshCameraStats() {
  if (state.view !== 'cameras') return;
  try {
    const data = await api('/api/cameras');
    const cameras = data.cameras || [];
    state.cameras = cameras;
    state.cameraSummary = data.summary || state.cameraSummary;
    updateTopbar();
    const sig = cameraSig(cameras);
    const editing = document.activeElement && document.activeElement.closest('[data-camera]');
    if (sig !== state.cameraSig && !editing) {
      renderCamerasPage();
      return;
    }
    cameras.forEach((cam) => {
      const statusEl = $(`[data-cam-status="${cam.id}"]`);
      if (statusEl) {
        statusEl.className = `pill-status ${statusClass(cam.status)}`;
        statusEl.innerHTML = `<span class="dot"></span>${escapeHtml(statusLabel(cam.status))}`;
      }
      const card = $(`[data-camera="${cam.id}"]`);
      if (!card) return;
      const fpsEl = card.querySelector('[data-stat^="fps-"]');
      const msEl = card.querySelector('[data-stat^="ms-"]');
      const confEl = card.querySelector('[data-stat^="conf-"]');
      if (fpsEl) fpsEl.textContent = cam.fps || 0;
      if (msEl) msEl.textContent = cam.infer_ms || 0;
      if (confEl) confEl.textContent = `${Math.round((cam.conf || 0) * 100)}%`;
      const chipFps = card.querySelector('[data-chip-fps]');
      const chipMs = card.querySelector('[data-chip-ms]');
      if (chipFps) chipFps.textContent = `${cam.fps || 0} FPS`;
      if (chipMs) chipMs.textContent = `${cam.infer_ms || 0} ms`;
      const counts = card.querySelector('[data-counts]');
      if (counts) counts.innerHTML = countBadges(normalizeCounts(cam.counts));
      const dets = card.querySelector('[data-dets]');
      if (dets) dets.innerHTML = detPills(cam.detections);

      // Faqat jonli oqimdagi rasm uzilib qolsa qayta ulaymiz. Snapshot
      // rasmlarini global ticker yangilab turadi.
      const img = card.querySelector('.camera-media img[data-stream]');
      if (img && img.dataset.live === '1' && cam.status === 'online' && img.naturalWidth === 0) {
        const lastRefresh = Number(img.dataset.lastRefresh || 0);
        if (Date.now() - lastRefresh > 6000) {
          img.dataset.lastRefresh = Date.now();
          img.src = `/api/cameras/${cam.id}/stream?t=${Date.now()}`;
        }
      }
    });
    updateSidebarCameraStates();
  } catch (error) {
    /* jim */
  }
}

/* ------------------------------------------------------------------ */
/* Models page                                                         */
/* ------------------------------------------------------------------ */
async function showModels(seq = state.routeSeq) {
  await Promise.all([loadModels(), loadAudio(), loadSettings()]);
  if (seq !== state.routeSeq) return;
  renderModelsPage();
}

function renderModelsPage() {
  setView(`
    <div class="grid grid-3">
      <section class="card" style="grid-column: span 2">
        <div class="card-title"><div><h4>YOLO modellari</h4><p>Har bir kamerada model va uning detection classlari alohida tanlanadi</p></div><span class="badge violet">${state.models.length} model</span></div>
        <div class="grid grid-2">${state.models.map(modelCard).join('')}</div>
      </section>
      <div style="display:flex;flex-direction:column;gap:16px">
        <section class="card">
          <div class="card-title"><div><h4>Yangi model yuklash</h4><p>.pt yoki .onnx YOLO modeli</p></div>🧠</div>
          <form id="upload-model-form" class="grid" style="gap:12px">
            <div class="field"><label>Model nomi</label><input class="input" name="name" placeholder="Masalan: Kaska nazorati v2"></div>
            <div class="field"><label>Model fayli (.pt)</label><input class="input file-input" type="file" name="file" accept=".pt,.onnx" required></div>
            <div class="field"><label>Izoh</label><input class="input" name="description" placeholder="Qisqa tavsif"></div>
            <button class="btn btn-primary" type="submit">Modelni yuklash</button>
            <span class="hint">Yuklangandan so'ng model classlari avtomatik aniqlanadi va kameralarga biriktirilishi mumkin bo'ladi.</span>
          </form>
        </section>

        <section class="card">
          <div class="card-title"><div><h4>Ovozli signal yuklash</h4><p>MP3, WAV yoki AAC audio</p></div>🔊</div>
          <form id="upload-audio-model-form" class="grid" style="gap:12px">
            <div class="field"><label>Signal nomi</label><input class="input" name="name" placeholder="Masalan: Diqqat olov yoki kaskasiz"></div>
            <div class="field"><label>Audio fayl</label><input class="input file-input" type="file" name="file" accept="audio/*" required></div>
            <button class="btn btn-primary" type="submit">Audio yuklash</button>
            <span class="hint">Yuklangan audio signallar chapdagi modellarga va sozlamalarga darhol biriktiriladi.</span>
          </form>
        </section>
      </div>
    </div>
  `);
}

function modelCard(model) {
  const normClasses = (model.classes || []).map(norm);
  const hasFire = normClasses.some((c) => ['fire', 'olov', 'flame', 'smoke', 'tutun'].includes(c));
  const hasHelmet = normClasses.some((c) => ['kaskasiz', 'no_helmet', 'nohelmet', 'kaska', 'helmet'].includes(c));
  const hasPerson = normClasses.some((c) => ['person', 'odam', 'people'].includes(c));

  const rules = state.settings || {};
  let audioSelectors = '';

  if (hasFire) {
    const fireAudio = (rules.fire?.audio_ids || {})[model.id] || rules.fire?.audio_id || '';
    const smokeAudio = (rules.smoke?.audio_ids || {})[model.id] || rules.smoke?.audio_id || '';
    audioSelectors += `
      <div class="model-audio-line">
        <label>🔥 Olov signali (uzluksiz 3 sekund):</label>
        <select class="input input-sm" data-model-rule="fire" data-model-id="${escapeHtml(model.id)}">${audioOptions(fireAudio)}</select>
      </div>
      <div class="model-audio-line">
        <label>💨 Tutun signali (uzluksiz 3 sekund):</label>
        <select class="input input-sm" data-model-rule="smoke" data-model-id="${escapeHtml(model.id)}">${audioOptions(smokeAudio)}</select>
      </div>`;
  }
  if (hasHelmet) {
    const helmetAudio = (rules.no_helmet?.audio_ids || {})[model.id] || rules.no_helmet?.audio_id || '';
    audioSelectors += `
      <div class="model-audio-line">
        <label>🪖 Kaskasiz holat signali:</label>
        <select class="input input-sm" data-model-rule="no_helmet" data-model-id="${escapeHtml(model.id)}">${audioOptions(helmetAudio)}</select>
      </div>`;
  }
  if (hasPerson) {
    const personAudio = (rules.person_count?.audio_ids || {})[model.id] || rules.person_count?.audio_id || '';
    audioSelectors += `
      <div class="model-audio-line">
        <label>👥 Odam soni (>5) signali:</label>
        <select class="input input-sm" data-model-rule="person_count" data-model-id="${escapeHtml(model.id)}">${audioOptions(personAudio)}</select>
      </div>`;
  }

  return `
    <div class="card tight model-card" data-model-card="${escapeHtml(model.id)}">
      <div class="model-head">
        <div class="model-icon">🧠</div>
        <div style="flex:1;min-width:0">
          <h4>${escapeHtml(model.name)} ${model.builtin ? '<span class="badge orange">Built-in</span>' : '<span class="badge blue">Yuklangan</span>'}</h4>
          <p>${escapeHtml(model.description || 'YOLO detection modeli')}</p>
        </div>
      </div>
      <div>
        <div class="hint" style="margin-bottom:5px">Detection imkoniyatlari (classlar):</div>
        <div class="model-classes">
          ${(model.classes || []).map((cls) => `<span class="model-class ${(model.default_classes || []).map(norm).includes(norm(cls)) ? 'default' : ''}">${escapeHtml(classLabel(cls))}</span>`).join('')}
        </div>
      </div>
      ${audioSelectors ? `
      <div class="model-audio-section">
        <div class="hint" style="margin-bottom:4px;font-weight:600;color:#f0f4fc">Ushbu model uchun ovozli signallar:</div>
        ${audioSelectors}
        <button class="btn btn-sm btn-primary" style="margin-top:6px" data-action="save-model-audio" data-id="${escapeHtml(model.id)}">Ovozli signalni saqlash</button>
      </div>` : ''}
      ${webhookSection(model)}
      <div class="row" style="margin-top:10px">
        <span class="badge ${model.exists ? 'green' : 'red'}">${model.exists ? 'Fayl mavjud' : 'Fayl topilmadi'}</span>
        <span class="badge ${model.loaded ? 'green' : ''}">${model.loaded ? 'Xotirada' : 'Lazy load'}</span>
        <span class="spacer"></span>
        ${!model.builtin ? `<button class="btn btn-danger btn-sm" data-action="model-delete" data-id="${model.id}">O'chirish</button>` : ''}
      </div>
    </div>`;
}

const WEBHOOK_RULE_OPTIONS = [
  ['fire', 'Olov'],
  ['smoke', 'Tutun'],
  ['no_helmet', 'Kaskasiz'],
  ['person_count', 'Odam soni'],
];

function defaultWebhookRules(model) {
  const rules = modelAlertRules(model);
  const fireRules = rules.filter((key) => key === 'fire' || key === 'smoke');
  if (fireRules.length) return fireRules;
  if (rules.includes('person_count')) return ['person_count'];
  if (rules.includes('no_helmet')) return ['no_helmet'];
  return rules.slice(0, 4);
}

function webhookSection(model) {
  const hooks = model.webhooks || [];
  return `
    <div class="model-audio-section model-webhook-section">
      <div class="hint" style="font-weight:600;color:#f0f4fc">Tashqi tizim integratsiyasi: hodisa tasdiqlangach 7-soniyali klip URL bilan xabar yuboriladi</div>
      <div class="webhook-list" data-webhook-list>
        ${hooks.map((hook) => webhookRow(hook, model)).join('')}
      </div>
      <div class="row">
        <button class="btn btn-sm" data-action="add-model-webhook" data-id="${escapeHtml(model.id)}">+ Webhook qo'shish</button>
        <button class="btn btn-sm btn-primary" data-action="save-model-webhooks" data-id="${escapeHtml(model.id)}">Webhooklarni saqlash</button>
      </div>
      <span class="hint">Payload: {"url": "&lt;7-soniyali klip&gt;", "message": "&lt;kamera IP&gt;", "cameraId": "&lt;jonli oqim&gt;", "status": "olov" / "olomon"}. Olov/tutunda status "olov", odam to'planishida "olomon" yuboriladi.</span>
    </div>`;
}

function webhookRow(hook = {}, model = null) {
  const modelRules = model
    ? modelAlertRules(model)
    : WEBHOOK_RULE_OPTIONS.map(([key]) => key);
  const ruleChoices = modelRules.length
    ? modelRules.map((key) => [key, ruleTitle(key)])
    : WEBHOOK_RULE_OPTIONS;
  const savedRules = Array.isArray(hook.rules) ? hook.rules.filter(Boolean) : [];
  const defaults = model ? defaultWebhookRules(model) : ruleChoices.map(([key]) => key);
  const activeRules = savedRules.length ? savedRules : defaults;
  const fields = hook.fields && Object.keys(hook.fields).length ? JSON.stringify(hook.fields) : '';
  const headers = hook.headers && Object.keys(hook.headers).length ? JSON.stringify(hook.headers) : '{}';
  const method = String(hook.method || 'POST').toUpperCase();
  const options = ['POST', 'PUT', 'PATCH', 'GET']
    .map((item) => `<option value="${item}" ${item === method ? 'selected' : ''}>${item}</option>`)
    .join('');
  const status = hook.status ?? 1;
  const statusFire = hook.status_fire || 'olov';
  const statusCrowd = hook.status_crowd || 'olomon';
  const cooldown = Number.isFinite(Number(hook.cooldown)) ? Number(hook.cooldown) : 30;
  const timeout = Number.isFinite(Number(hook.timeout)) ? Number(hook.timeout) : 5;
  const hasFireRules = ruleChoices.some(([key]) => key === 'fire' || key === 'smoke');
  const hasCrowdRules = ruleChoices.some(([key]) => key === 'person_count');
  return `
    <div class="webhook-row" data-webhook-row data-webhook-id="${escapeHtml(hook.id || '')}" data-webhook-headers="${escapeHtml(headers)}">
      <div class="webhook-row-head">
        <input class="input input-sm" data-webhook-name placeholder="Tizim nomi" value="${escapeHtml(hook.name || '')}">
        <label class="switch" title="Webhook yoqilgan">
          <input type="checkbox" data-webhook-enabled ${hook.enabled === false ? '' : 'checked'}>
          <span></span>
        </label>
        <button class="btn btn-danger btn-sm" data-action="remove-model-webhook" title="O'chirish">×</button>
      </div>
      <div class="webhook-url-line">
        <select class="input input-sm" data-webhook-method>${options}</select>
        <input class="input input-sm" data-webhook-url placeholder="http://192.168.1.20:8000/api/events" value="${escapeHtml(hook.url || '')}">
      </div>
      <div class="webhook-grid">
        <label class="webhook-field wide">
          <span>Server bazaviy URL (klip/stream uchun)</span>
          <input class="input input-sm" data-webhook-base-url placeholder="http://192.168.1.10:8001" value="${escapeHtml(hook.base_url || '')}">
        </label>
        ${hasFireRules ? `
        <label class="webhook-field">
          <span>Olov/tutun status qiymati</span>
          <input class="input input-sm" data-webhook-status-fire value="${escapeHtml(statusFire)}">
        </label>` : ''}
        ${hasCrowdRules ? `
        <label class="webhook-field">
          <span>Olomon status qiymati</span>
          <input class="input input-sm" data-webhook-status-crowd value="${escapeHtml(statusCrowd)}">
        </label>` : ''}
        <label class="webhook-field">
          <span>Boshqa hodisa status qiymati</span>
          <input class="input input-sm" data-webhook-status value="${escapeHtml(String(status))}">
        </label>
        <label class="webhook-field">
          <span>Cooldown (sek)</span>
          <input class="input input-sm" type="number" min="0" step="1" data-webhook-cooldown value="${escapeHtml(cooldown)}">
        </label>
        <label class="webhook-field">
          <span>Timeout (sek)</span>
          <input class="input input-sm" type="number" min="0.5" step="0.5" data-webhook-timeout value="${escapeHtml(timeout)}">
        </label>
        <label class="webhook-field wide">
          <span>Message (ixtiyoriy: {ip}, {name}, {cam_id}, {rule}, {count})</span>
          <input class="input input-sm" data-webhook-message placeholder="Bo'sh bo'lsa kamera IP yoki nomi" value="${escapeHtml(hook.message || '')}">
        </label>
        <div class="webhook-rules wide">
          <span>Qaysi hodisalarda yuborilsin:</span>
          ${ruleChoices.map(([key, label]) => `<label class="webhook-rule"><input type="checkbox" data-webhook-rule value="${key}" ${activeRules.includes(key) ? 'checked' : ''}><span>${label}</span></label>`).join('')}
        </div>
        <label class="webhook-check"><input type="checkbox" data-webhook-verify-ssl ${hook.verify_ssl ? 'checked' : ''}><span>SSL tekshirish</span></label>
      </div>
      <textarea class="input input-sm webhook-fields" data-webhook-fields rows="2" placeholder='{"key":"value"}'>${escapeHtml(fields)}</textarea>
    </div>`;
}

function addModelWebhook(modelId) {
  const card = $(`[data-model-card="${modelId}"]`);
  const list = card && card.querySelector('[data-webhook-list]');
  if (!list) return;
  const model = state.models.find((item) => item.id === modelId) || null;
  list.insertAdjacentHTML('beforeend', webhookRow({}, model));
}

async function saveModelWebhooks(modelId) {
  const card = $(`[data-model-card="${modelId}"]`);
  if (!card) return;
  const webhooks = [];
  const toNumber = (input, fallback) => {
    const value = Number(input?.value);
    return Number.isFinite(value) ? value : fallback;
  };
  for (const row of $$('[data-webhook-row]', card)) {
    const name = row.querySelector('[data-webhook-name]')?.value.trim() || '';
    const url = row.querySelector('[data-webhook-url]')?.value.trim() || '';
    const method = row.querySelector('[data-webhook-method]')?.value || 'POST';
    const enabled = row.querySelector('[data-webhook-enabled]')?.checked ?? true;
    const baseUrl = row.querySelector('[data-webhook-base-url]')?.value.trim() || '';
    const message = row.querySelector('[data-webhook-message]')?.value.trim() || '';
    const rules = $$('[data-webhook-rule]:checked', row).map((input) => input.value);
    const fieldsText = row.querySelector('[data-webhook-fields]')?.value.trim() || '';
    let fields = {};
    if (fieldsText) {
      try {
        fields = JSON.parse(fieldsText);
      } catch (error) {
        throw new Error(`Webhook fields JSON noto'g'ri: ${name || url || 'yangi webhook'}`);
      }
      if (!fields || Array.isArray(fields) || typeof fields !== 'object') {
        throw new Error('Webhook fields JSON obyekt bo\'lishi kerak');
      }
    }
    if (!url) {
      if (name || baseUrl || message || fieldsText) throw new Error('Webhook URL kiritilmagan');
      continue;
    }
    if (!rules.length) throw new Error(`Kamida bitta hodisa tanlang: ${name || url}`);
    let headers = {};
    try {
      headers = JSON.parse(row.dataset.webhookHeaders || '{}') || {};
    } catch (error) {
      headers = {};
    }
    webhooks.push({
      id: row.dataset.webhookId || undefined,
      name,
      url,
      method,
      enabled,
      base_url: baseUrl,
      message,
      status: toNumber(row.querySelector('[data-webhook-status]'), 1),
      status_fire: row.querySelector('[data-webhook-status-fire]')?.value.trim() || 'olov',
      status_crowd: row.querySelector('[data-webhook-status-crowd]')?.value.trim() || 'olomon',
      cooldown: toNumber(row.querySelector('[data-webhook-cooldown]'), 30),
      timeout: toNumber(row.querySelector('[data-webhook-timeout]'), 5),
      verify_ssl: row.querySelector('[data-webhook-verify-ssl]')?.checked ?? false,
      rules,
      fields,
      headers,
    });
  }
  const button = card.querySelector('[data-action="save-model-webhooks"]');
  if (button) { button.disabled = true; button.textContent = 'Saqlanmoqda...'; }
  try {
    await api(`/api/models/${modelId}`, { method: 'PATCH', body: { webhooks } });
    toast('Webhooklar saqlandi', 'success');
    await loadModels();
    renderModelsPage();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Webhooklarni saqlash'; }
  }
}

async function saveModelAudio(modelId) {
  const card = $(`[data-model-card="${modelId}"]`);
  if (!card) return;
  const selects = $$('[data-model-rule]', card);
  if (!state.settings) await loadSettings();
  const rules = state.settings || {};
  selects.forEach((select) => {
    const ruleKey = select.dataset.modelRule;
    if (!rules[ruleKey]) rules[ruleKey] = { enabled: true, sustain: 3.0, audio_ids: {} };
    if (!rules[ruleKey].audio_ids) rules[ruleKey].audio_ids = {};
    if (select.value) {
      rules[ruleKey].audio_ids[modelId] = select.value;
    } else {
      delete rules[ruleKey].audio_ids[modelId];
    }
  });
  const button = card.querySelector('[data-action="save-model-audio"]');
  if (button) { button.disabled = true; button.textContent = 'Saqlanmoqda...'; }
  try {
    await api('/api/settings', { method: 'PUT', body: { rules } });
    toast('Model ovozli signallari saqlandi', 'success');
    await loadSettings();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Ovozli signalni saqlash'; }
  }
}

async function submitModel(form) {
  const data = new FormData(form);
  if (!data.get('file') || !data.get('file').name) throw new Error('Model faylini tanlang');
  const button = form.querySelector('button[type="submit"]');
  if (button) { button.disabled = true; button.textContent = 'Yuklanmoqda...'; }
  try {
    await api('/api/models', { method: 'POST', body: data });
    toast('Model yuklandi va classlari o\'qildi', 'success');
    await loadModels();
    renderModelsPage();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Modelni yuklash'; }
  }
}

async function deleteModel(id) {
  if (!confirm('Bu model o\'chirilsinmi?')) return;
  await api(`/api/models/${id}`, { method: 'DELETE' });
  toast('Model o\'chirildi', 'success');
  await loadModels();
  renderModelsPage();
}

/* ------------------------------------------------------------------ */
/* Resources page                                                      */
/* ------------------------------------------------------------------ */
async function showResources(seq = state.routeSeq) {
  renderResourcesPage();
  await refreshResources();
  if (seq !== state.routeSeq) return;
  state.timers.resources = setInterval(refreshResources, 1000);
}

function renderResourcesPage() {
  setView(`
    <div class="metric-grid">
      ${ringCard('cpu', 'CPU yuklamasi', 'var(--accent)', 'Jarayon va barcha threadlar')}
      ${ringCard('gpu', 'GPU yuklamasi', 'var(--blue)', 'NVIDIA realtime utilization')}
      ${ringCard('ram', 'RAM yuklamasi', 'var(--green)', 'Tizim xotirasi')}
      <div class="card">
        <div class="card-title"><div><h4>Kamera yuklamasi</h4><p>Detection oqimlari</p></div>📹</div>
        <div class="info-grid">
          <div class="info-item"><span>Kameralar</span><b id="res-cams">—</b></div>
          <div class="info-item"><span>Online</span><b id="res-online">—</b></div>
          <div class="info-item"><span>Inference FPS</span><b id="res-infer-fps">—</b></div>
          <div class="info-item"><span>O'rtacha infer</span><b id="res-infer-ms">—</b></div>
        </div>
      </div>
    </div>

    <div class="grid grid-2" style="margin-top:16px">
      <div class="card">
        <div class="card-title"><div><h4>CPU tarixi</h4><p>So'nggi 60 sekund</p></div><span class="badge orange" id="res-cpu-badge">0%</span></div>
        <div class="spark" id="spark-cpu"></div>
        <div style="margin-top:14px"><div class="hint" style="margin-bottom:6px">Yadrolar bo'yicha</div><div class="spark" id="spark-cores" style="height:26px"></div></div>
      </div>
      <div class="card">
        <div class="card-title"><div><h4>GPU ma'lumotlari</h4><p id="gpu-name">—</p></div><span class="badge blue" id="res-gpu-badge">0%</span></div>
        <div class="info-grid">
          <div class="info-item"><span>Xotira</span><b id="res-gpu-mem">—</b></div>
          <div class="info-item"><span>Harorat</span><b id="res-gpu-temp">—</b></div>
          <div class="info-item"><span>Quvvat</span><b id="res-gpu-power">—</b></div>
          <div class="info-item"><span>Model</span><b id="res-gpu-device">—</b></div>
        </div>
        <div class="spark blue" id="spark-gpu" style="margin-top:14px"></div>
      </div>
    </div>

    <div class="grid grid-3" style="margin-top:16px">
      <div class="card">
        <div class="card-title"><div><h4>RAM</h4><p>Tizim xotirasi</p></div>🧠</div>
        <div class="info-grid">
          <div class="info-item"><span>Ishlatilgan</span><b id="res-ram-used">—</b></div>
          <div class="info-item"><span>Jami</span><b id="res-ram-total">—</b></div>
          <div class="info-item"><span>Swap</span><b id="res-swap">—</b></div>
          <div class="info-item"><span>Disk</span><b id="res-disk">—</b></div>
        </div>
        <div class="spark green" id="spark-ram" style="margin-top:14px"></div>
      </div>
      <div class="card">
        <div class="card-title"><div><h4>Server jarayoni</h4><p>RAQA process</p></div>⚙️</div>
        <div class="info-grid">
          <div class="info-item"><span>PID</span><b id="res-pid">—</b></div>
          <div class="info-item"><span>CPU</span><b id="res-proc-cpu">—</b></div>
          <div class="info-item"><span>RAM</span><b id="res-proc-ram">—</b></div>
          <div class="info-item"><span>Threads</span><b id="res-threads">—</b></div>
        </div>
      </div>
      <div class="card">
        <div class="card-title"><div><h4>Yuklama izohi</h4><p>Resurslar real vaqtda</p></div>📊</div>
        <div class="hint" style="line-height:1.7">
          Kamera qo'shilganda capture va inference threadlari ishga tushadi.
          GPU utilization, CPU va RAM qiymatlari shu yerda darhol o'zgaradi.
          Bir nechta kamera qo'shib, yuklamaning oshishini kuzatishingiz mumkin.
        </div>
        <div class="row" style="margin-top:12px"><span class="badge green">1s yangilanish</span><span class="badge blue">Realtime</span></div>
      </div>
    </div>
  `);
}

function ringCard(id, label, color, sub) {
  return `
    <div class="card ring-card">
      <div class="ring" id="ring-${id}" style="--value:0;--ring-color:${color}"><b><span id="val-${id}">0</span><small>%</small></b></div>
      <div>
        <div class="ring-label">${label}</div>
        <div class="ring-sub">${sub}</div>
        <div class="ring-sub" id="ring-${id}-sub">—</div>
      </div>
    </div>`;
}

async function refreshResources() {
  if (state.view !== 'resources') return;
  try {
    const data = await api('/api/resources');
    setRing('cpu', data.cpu?.percent || 0);
    setRing('gpu', data.gpu?.available ? (data.gpu.utilization || 0) : 0);
    setRing('ram', data.ram?.percent || 0);
    const cpuSub = $('#ring-cpu-sub');
    if (cpuSub) cpuSub.textContent = `${data.cpu?.count || 0} yadro · load ${data.cpu?.load_1 ?? '—'}`;
    const gpuSub = $('#ring-gpu-sub');
    if (gpuSub) gpuSub.textContent = data.gpu?.available ? (data.gpu.name || 'GPU') : 'GPU topilmadi';
    const ramSub = $('#ring-ram-sub');
    if (ramSub) ramSub.textContent = `${formatMb(data.ram?.used_mb)} / ${formatMb(data.ram?.total_mb)}`;

    $('#res-cams').textContent = data.cameras?.total ?? 0;
    $('#res-online').textContent = data.cameras?.online ?? 0;
    $('#res-infer-fps').textContent = data.cameras?.infer_fps ?? 0;
    $('#res-infer-ms').textContent = `${data.cameras?.avg_infer_ms ?? 0} ms`;
    $('#res-cpu-badge').textContent = `${Math.round(data.cpu?.percent || 0)}%`;
    $('#res-gpu-badge').textContent = `${Math.round(data.gpu?.utilization || 0)}%`;
    $('#gpu-name').textContent = data.gpu?.available ? (data.gpu.name || 'GPU') : 'NVIDIA GPU topilmadi';

    $('#res-gpu-mem').textContent = data.gpu?.available
      ? `${formatMb(data.gpu.memory_used_mb)} / ${formatMb(data.gpu.memory_total_mb)}`
      : '—';
    $('#res-gpu-temp').textContent = data.gpu?.temperature != null ? `${data.gpu.temperature}°C` : '—';
    $('#res-gpu-power').textContent = data.gpu?.power_w != null ? `${data.gpu.power_w} W` : '—';
    $('#res-gpu-device').textContent = data.gpu?.available ? 'CUDA' : '—';

    $('#res-ram-used').textContent = formatMb(data.ram?.used_mb);
    $('#res-ram-total').textContent = formatMb(data.ram?.total_mb);
    $('#res-swap').textContent = `${formatMb(data.swap?.used_mb)} / ${formatMb(data.swap?.total_mb)}`;
    $('#res-disk').textContent = `${data.disk?.percent ?? 0}%`;

    $('#res-pid').textContent = data.process?.pid ?? '—';
    $('#res-proc-cpu').textContent = `${data.process?.cpu_percent ?? 0}%`;
    $('#res-proc-ram').textContent = formatMb(data.process?.ram_mb);
    $('#res-threads').textContent = data.process?.threads ?? '—';

    drawSpark('spark-cpu', data.history?.cpu || []);
    drawSpark('spark-gpu', data.history?.gpu || []);
    drawSpark('spark-ram', data.history?.ram || []);
    drawSpark('spark-cores', data.cpu?.cores || [], 100, false);
  } catch (error) {
    /* jim */
  }
}

function setRing(id, value) {
  const ring = $(`#ring-${id}`);
  const label = $(`#val-${id}`);
  const safe = Math.max(0, Math.min(100, Number(value) || 0));
  if (ring) ring.style.setProperty('--value', safe.toFixed(1));
  if (label) label.textContent = String(Math.round(safe));
}

function drawSpark(id, values, max = 100, limit = true) {
  const el = document.getElementById(id);
  if (!el) return;
  const data = (values || []).slice(limit ? -30 : 0);
  if (!data.length) {
    el.innerHTML = '<i style="height:4%"></i>';
    return;
  }
  el.innerHTML = data.map((value) => {
    const height = Math.max(4, Math.min(100, (Number(value) / max) * 100));
    return `<i style="height:${height}%" title="${Math.round(value)}%"></i>`;
  }).join('');
}

function formatMb(value) {
  const number = Number(value) || 0;
  if (number >= 1024) return `${(number / 1024).toFixed(1)} GB`;
  return `${Math.round(number)} MB`;
}

/* ------------------------------------------------------------------ */
/* Settings page                                                       */
/* ------------------------------------------------------------------ */
async function showSettings(seq = state.routeSeq) {
  await Promise.all([loadAudio(), loadSettings(), loadModels(), loadGroups(), loadCameras()]);
  if (seq !== state.routeSeq) return;
  renderSettingsPage();
}

function renderSettingsPage() {
  setView(`
    <section class="card" style="margin-bottom:20px">
      <div class="card-title">
        <div><h4>Kamera guruhlari</h4><p>Ota guruh → guruh → kameralar ierarxiyasi</p></div>
        <span class="badge blue">${state.groups.length} ta guruh</span>
      </div>
      ${groupsSettingsHtml()}
    </section>
    <div class="section-head">
      <div><h3>Alert qoidalari</h3><p>Davomiylik, chegara va har bir model uchun ovozli signal</p></div>
      <button class="btn btn-primary" data-action="save-settings">Sozlamalarni saqlash</button>
    </div>
    <div class="grid grid-2">${Object.entries(state.settings || {}).map(([key, rule]) => ruleCard(key, rule)).join('')}</div>

    <div style="margin-top:20px">
      <section class="card">
        <div class="card-title"><div><h4>Audio signallar</h4><p>MP3, WAV, OGG, M4A, AAC yoki WEBM</p></div><span class="badge green">${state.audio.length} ta</span></div>
        <form id="upload-audio-form" class="upload-row" style="margin-bottom:14px">
          <input class="input file-input" type="file" name="file" accept="audio/*" required style="flex:1;min-width:200px">
          <input class="input" name="name" placeholder="Signal nomi" style="max-width:180px">
          <button class="btn btn-primary" type="submit">Yuklash</button>
        </form>
        <div id="audio-list">${audioListHtml()}</div>
      </section>
    </div>
  `);
}

function groupsSettingsHtml() {
  const rows = flattenGroups().map(({ group, depth }) => {
    const cameras = (state.cameras || []).filter((cam) => (cam.group_id || '') === group.id);
    return `
      <div class="group-settings-row" data-group-row="${group.id}" style="--depth:${depth}">
        <input class="input group-name-input" value="${escapeHtml(group.name)}" placeholder="Guruh nomi">
        <select class="input group-parent-select">${parentGroupOptions(group.parent_id, group.id)}</select>
        <span class="badge">${cameras.length} kamera</span>
        <button type="button" class="btn btn-sm btn-primary" data-action="group-save" data-id="${group.id}">Saqlash</button>
        <button type="button" class="btn btn-sm btn-danger" data-action="group-delete" data-id="${group.id}">O'chirish</button>
      </div>`;
  }).join('');
  return `
    <form id="group-create-form" class="upload-row" style="margin-bottom:14px">
      <input class="input" name="name" placeholder="Yangi guruh nomi" required style="max-width:260px">
      <select class="input" name="parent_id" style="max-width:260px">${parentGroupOptions(null)}</select>
      <button class="btn btn-primary" type="submit">Guruh qo'shish</button>
      <span class="hint">Ota guruh tanlansa, yangi guruh uning ichida ko'rinadi.</span>
    </form>
    <div class="group-settings-list">
      ${rows || `<div class="empty" style="padding:22px"><span class="emoji">🗂</span><h4>Guruhlar yo'q</h4><p>Birinchi guruhni yuqoridagi forma orqali yarating.</p></div>`}
    </div>`;
}

async function submitGroup(form) {
  const data = new FormData(form);
  const name = String(data.get('name') || '').trim();
  const parentId = String(data.get('parent_id') || '') || null;
  if (!name) throw new Error('Guruh nomini kiriting');
  await api('/api/groups', { method: 'POST', body: { name, parent_id: parentId } });
  toast('Guruh yaratildi', 'success');
  form.reset();
  await Promise.all([loadGroups(), loadCameras()]);
  renderSettingsPage();
}

async function saveGroup(id) {
  const row = $(`[data-group-row="${id}"]`);
  if (!row) return;
  const name = row.querySelector('.group-name-input')?.value.trim() || '';
  const parentId = row.querySelector('.group-parent-select')?.value || null;
  const button = row.querySelector('[data-action="group-save"]');
  if (button) { button.disabled = true; button.textContent = 'Saqlanmoqda...'; }
  try {
    await api(`/api/groups/${id}`, { method: 'PATCH', body: { name, parent_id: parentId } });
    toast('Guruh saqlandi', 'success');
    await Promise.all([loadGroups(), loadCameras()]);
    renderSettingsPage();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Saqlash'; }
  }
}

async function deleteGroup(id) {
  const group = groupById(id);
  if (!confirm(`"${group?.name || id}" guruhi o'chirilsinmi? Undagi kameralar ota guruhga o'tkaziladi.`)) return;
  await api(`/api/groups/${id}`, { method: 'DELETE' });
  toast('Guruh o\'chirildi', 'success');
  await Promise.all([loadGroups(), loadCameras()]);
  ensureActiveGroup();
  renderSidebarGroups();
  renderSettingsPage();
}

async function showUsers(seq = state.routeSeq) {
  await loadUsers();
  if (seq !== state.routeSeq) return;
  renderUsersPage();
}

function renderUsersPage() {
  setView(`
    <div class="section-head">
      <div><h3>Foydalanuvchilar</h3><p>Superadmin va kuzatuvchi rollari, hisoblar boshqaruvi</p></div>
      <span class="badge blue">${state.users.length} ta</span>
    </div>
    <div class="grid grid-2">
      <section class="card">
        <div class="card-title"><div><h4>Foydalanuvchilar ro'yxati</h4><p>Tizimga kirish huquqiga ega hisoblar</p></div></div>
        <div id="users-wrap">${usersTableHtml()}</div>
      </section>

      <section class="card">
        <div class="card-title"><div><h4>Yangi foydalanuvchi</h4><p>Login, parol va rolni belgilang</p></div></div>
        <form id="add-user-form" class="form-grid">
          <div class="field"><label>Login</label><input class="input" name="username" placeholder="login" required></div>
          <div class="field"><label>Ism</label><input class="input" name="name" placeholder="Ism familiya"></div>
          <div class="field"><label>Parol</label><input class="input" type="password" name="password" placeholder="Kamida 4 belgi" required></div>
          <div class="field"><label>Rol</label><select class="input" name="role"><option value="viewer">Kuzatuvchi</option><option value="superadmin">Superadmin</option></select></div>
          <div class="span-2"><button class="btn btn-primary" type="submit">Foydalanuvchi qo'shish</button></div>
        </form>
        <form id="password-form" class="form-grid" style="margin-top:18px;border-top:1px solid var(--border-soft);padding-top:16px">
          <div class="span-2"><div class="hint"><b style="color:#c8d5e7">O'z parolingizni o'zgartirish</b></div></div>
          <div class="field"><label>Joriy parol</label><input class="input" type="password" name="current_password" required></div>
          <div class="field"><label>Yangi parol</label><input class="input" type="password" name="new_password" required></div>
          <div class="span-2"><button class="btn" type="submit">Parolni yangilash</button></div>
        </form>
      </section>
    </div>
  `);
}

function ruleCard(key, rule) {
  const info = RULE_INFO[key] || { icon: '⚠️', title: rule.label || key, desc: '' };
  const selectedAudio = rule.audio_id || '';
  const ruleModels = modelsForRule(key);
  const modelAudioGrid = ruleModels.length
    ? `<div class="model-audio-grid">
        ${ruleModels.map((model) => `
          <div class="model-audio-row">
            <span title="${escapeHtml(model.name)}">${escapeHtml(model.name)}</span>
            <select data-model-audio="${escapeHtml(model.id)}">${audioOptions((rule.audio_ids || {})[model.id] || '')}</select>
          </div>`).join('')}
      </div>`
    : '<span class="muted small">Ushbu qoidani aniqlaydigan model yo\'q</span>';
  return `
    <section class="card rule-card" data-rule="${key}">
      <div class="rule-head">
        <div class="rule-icon">${info.icon}</div>
        <div style="flex:1;min-width:0">
          <h4>${escapeHtml(info.title)}</h4>
          <p>${escapeHtml(info.desc)}</p>
        </div>
        <label class="switch" title="Qoidani yoqish">
          <input type="checkbox" data-rule-enabled ${rule.enabled ? 'checked' : ''}>
          <span></span>
        </label>
      </div>
      <div class="rule-fields">
        <div class="field"><label>Davomiylik (sek)</label><input class="input" type="number" min="0" max="60" step="0.5" data-rule-sustain value="${rule.sustain ?? 3}"></div>
        <div class="field"><label>Standart audio</label><select class="input" data-rule-audio>${audioOptions(selectedAudio)}</select></div>
      </div>
      ${key === 'person_count' ? `<div class="field"><label>Odam soni chegarasi</label><input class="input" type="number" min="1" max="500" data-rule-threshold value="${rule.threshold ?? 5}"><span class="hint">Odamlar soni shu qiymatdan ko'p bo'lsa signal beriladi.</span></div>` : ''}
      <div>
        <div class="hint" style="margin-bottom:6px">Model bo'yicha audio (ixtiyoriy)</div>
        ${modelAudioGrid}
      </div>
    </section>`;
}

function audioOptions(selected) {
  return `<option value="">— Ovoz yo'q (standart beep) —</option>` + state.audio.map((item) => `
    <option value="${escapeHtml(item.id)}" ${item.id === selected ? 'selected' : ''}>${escapeHtml(item.name)}</option>`).join('');
}

function audioListHtml() {
  if (!state.audio.length) {
    return `<div class="empty" style="padding:24px"><span class="emoji">🔇</span><h4>Audio yuklanmagan</h4><p>Signal faylini yuklang va qoidalarga biriktiring.</p></div>`;
  }
  return state.audio.map((item) => `
    <div class="audio-item" style="margin-bottom:8px">
      <div class="audio-icon">🔊</div>
      <div class="audio-meta"><b>${escapeHtml(item.name)}</b><span>${fmtSize(item.size)} · ${fmtDateTime(item.created_at)}</span></div>
      <audio controls preload="none" src="${item.url}"></audio>
      <button class="btn btn-danger btn-sm" data-action="audio-delete" data-id="${item.id}">O'chirish</button>
    </div>`).join('');
}

function usersTableHtml() {
  return `
    <div class="table-wrap">
      <table>
        <thead><tr><th>Login</th><th>Ism</th><th>Rol</th><th></th></tr></thead>
        <tbody>
          ${state.users.map((user) => `
            <tr>
              <td class="mono">${escapeHtml(user.username)}</td>
              <td>${escapeHtml(user.name || '—')}</td>
              <td><span class="badge ${user.role === 'superadmin' ? 'orange' : 'blue'}">${roleLabel(user.role)}</span></td>
              <td>${user.username === state.user.username ? '<span class="muted small">Siz</span>' : `<button class="btn btn-danger btn-sm" data-action="user-delete" data-id="${escapeHtml(user.username)}">O'chirish</button>`}</td>
            </tr>`).join('')}
        </tbody>
      </table>
    </div>`;
}

async function saveSettings() {
  const rules = {};
  $$('[data-rule]').forEach((card) => {
    const key = card.dataset.rule;
    const enabled = card.querySelector('[data-rule-enabled]')?.checked ?? true;
    const sustain = Number(card.querySelector('[data-rule-sustain]')?.value ?? 3);
    const audioId = card.querySelector('[data-rule-audio]')?.value || null;
    const thresholdEl = card.querySelector('[data-rule-threshold]');
    const audioIds = {};
    $$('[data-model-audio]', card).forEach((select) => {
      if (select.value) audioIds[select.dataset.modelAudio] = select.value;
    });
    const item = { enabled, sustain, audio_id: audioId, audio_ids: audioIds };
    if (thresholdEl) item.threshold = Number(thresholdEl.value || 5);
    rules[key] = item;
  });
  const button = $('[data-action="save-settings"]');
  if (button) { button.disabled = true; button.textContent = 'Saqlanmoqda...'; }
  try {
    await api('/api/settings', { method: 'PUT', body: { rules } });
    toast('Alert sozlamalari saqlandi', 'success');
    await loadSettings();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Sozlamalarni saqlash'; }
  }
}

async function submitAudio(form) {
  const data = new FormData(form);
  if (!data.get('file') || !data.get('file').name) throw new Error('Audio faylni tanlang');
  const button = form.querySelector('button[type="submit"]');
  if (button) { button.disabled = true; button.textContent = 'Yuklanmoqda...'; }
  try {
    await api('/api/audio', { method: 'POST', body: data });
    toast('Audio signal yuklandi', 'success');
    form.reset();
    await loadAudio();
    const list = $('#audio-list');
    if (list) list.innerHTML = audioListHtml();
    refreshAudioSelects();
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Yuklash'; }
  }
}

function refreshAudioSelects() {
  $$('[data-rule-audio]').forEach((select) => {
    const value = select.value;
    select.innerHTML = audioOptions(value);
  });
  $$('[data-model-audio]').forEach((select) => {
    const value = select.value;
    select.innerHTML = audioOptions(value);
  });
}

async function deleteAudio(id) {
  if (!confirm('Audio signal o\'chirilsinmi?')) return;
  await api(`/api/audio/${id}`, { method: 'DELETE' });
  toast('Audio o\'chirildi', 'success');
  await loadAudio();
  const list = $('#audio-list');
  if (list) list.innerHTML = audioListHtml();
  refreshAudioSelects();
}

async function submitUser(form) {
  const data = new FormData(form);
  await api('/api/users', {
    method: 'POST',
    body: {
      username: String(data.get('username') || '').trim(),
      name: String(data.get('name') || '').trim(),
      password: String(data.get('password') || ''),
      role: String(data.get('role') || 'viewer'),
    },
  });
  toast('Foydalanuvchi qo\'shildi', 'success');
  form.reset();
  await loadUsers();
  const wrap = $('#users-wrap');
  if (wrap) wrap.innerHTML = usersTableHtml();
}

async function deleteUser(username) {
  if (!confirm(`"${username}" foydalanuvchisi o'chirilsinmi?`)) return;
  await api(`/api/users/${encodeURIComponent(username)}`, { method: 'DELETE' });
  toast('Foydalanuvchi o\'chirildi', 'success');
  await loadUsers();
  const wrap = $('#users-wrap');
  if (wrap) wrap.innerHTML = usersTableHtml();
}

async function submitPassword(form) {
  const data = new FormData(form);
  await api('/api/auth/password', {
    method: 'POST',
    body: {
      current_password: String(data.get('current_password') || ''),
      new_password: String(data.get('new_password') || ''),
    },
  });
  toast('Parol yangilandi', 'success');
  form.reset();
}

/* ------------------------------------------------------------------ */
/* API / Swagger                                                       */
/* ------------------------------------------------------------------ */
function showApi(seq = state.routeSeq) {
  if (seq !== state.routeSeq) return;
  setView(`
    <div class="section-head">
      <div><h3>Swagger API</h3><p>Barcha detection, kamera, model, audio, sozlama va resurs endpointlari</p></div>
      <a class="btn btn-sm" href="/docs" target="_blank" rel="noopener">Yangi oynada ochish</a>
    </div>
    <iframe class="docs-frame" src="/docs" title="RAQA Swagger"></iframe>
  `);
}

/* ------------------------------------------------------------------ */
/* Alerts + audio                                                      */
/* ------------------------------------------------------------------ */
function startAlertPolling() {
  pollAlerts();
  if (state.alertTimer) clearInterval(state.alertTimer);
  state.alertTimer = setInterval(pollAlerts, 1000);
}

async function pollAlerts() {
  try {
    const data = await api('/api/alerts/active');
    state.activeAlerts = data.alerts || [];
    renderAlertStrip();
    updateNavBadge();
    manageAlertAudio();
    updateSidebarAlertStates();
    handleDetectionZoom(state.activeAlerts);
    if (state.view === 'dashboard' || state.view === 'cameras') {
      updateDetectionHighlights();
    }
  } catch (error) {
    /* jim */
  }
}

function updateDetectionHighlights() {
  $$('#view-root [data-camera]').forEach((card) => {
    const id = card.dataset.camera;
    const detected = (state.activeAlerts || []).some((alert) => alert.cam_id === id && !alert.pending && isDetectionAlertRule(alert.rule));
    card.classList.toggle('detected', detected);
  });
  // sidebar (guruh ierarxiyasi + kameralar) ham realtime qizil miltillaydi
  updateSidebarAlertStates();
}

function renderAlertStrip() {
  const strip = $('#alert-strip');
  const items = $('#alert-items');
  if (!strip || !items) return;
  if (!state.activeAlerts.length) {
    strip.classList.remove('show');
    items.innerHTML = '';
    return;
  }
  strip.classList.add('show');
  items.innerHTML = state.activeAlerts.map((alert) => `
    <span class="alert-chip ${escapeHtml(alert.rule)}${alert.pending ? ' pending' : ''}">${RULE_INFO[alert.rule]?.icon || '⚠️'} ${escapeHtml(alert.label)} · ${escapeHtml(alert.cam_name)} · ${Math.round(alert.duration)}s</span>`).join('');
  const hint = $('#alert-hint');
  if (hint) hint.textContent = state.sound ? 'Ovoz yoqilgan' : 'Ovozni yoqish uchun 🔊 tugmasini bosing';
}

function updateNavBadge() {
  const badge = $('#nav-cam-badge');
  if (!badge) return;
  const count = state.activeAlerts.length;
  badge.textContent = String(count);
  badge.classList.toggle('show', count > 0);
}

function initSound() {
  state.audioEl = new Audio();
  state.audioEl.loop = true;
  state.audioEl.preload = 'auto';
  state.audioEl.volume = 0.9;
  state.sound = localStorage.getItem('raqa_sound') === '1';
  updateSoundButton();
  if (state.sound) ensureAudioContext().catch(() => {});
}

function updateSoundButton() {
  const button = $('#sound-btn');
  if (!button) return;
  button.classList.toggle('sound-on', state.sound);
  button.title = state.sound ? 'Ovozli signal yoqilgan (o\'chirish)' : 'Ovozli signalni yoqish';
  const wave = $('#sound-wave');
  const wave2 = $('#sound-wave-2');
  if (wave) wave.setAttribute('opacity', state.sound ? '1' : '.25');
  if (wave2) wave2.setAttribute('opacity', state.sound ? '1' : '.15');
}

async function ensureAudioContext() {
  if (!state.audioCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    state.audioCtx = new Ctx();
  }
  if (state.audioCtx.state === 'suspended') {
    try { await state.audioCtx.resume(); } catch (error) { /* ignore */ }
  }
  return state.audioCtx;
}

function unlockAudio() {
  if (state.unlocked) return;
  state.unlocked = true;
  if (state.sound) {
    ensureAudioContext().then(() => manageAlertAudio()).catch(() => {});
  }
}

function toggleSound() {
  state.sound = !state.sound;
  localStorage.setItem('raqa_sound', state.sound ? '1' : '0');
  updateSoundButton();
  if (state.sound) {
    ensureAudioContext().then(() => {
      beep(880, 0.08);
      manageAlertAudio();
    }).catch(() => {});
    toast('Ovozli signal yoqildi', 'success');
  } else {
    stopAlertAudio();
    stopBeep();
    toast('Ovozli signal o\'chirildi');
  }
  renderAlertStrip();
}

function stopAlertAudio() {
  if (!state.audioEl) return;
  try {
    state.audioEl.pause();
    state.audioEl.removeAttribute('src');
    state.audioEl.load();
  } catch (error) { /* ignore */ }
  state.audioKey = null;
}

function stopBeep() {
  if (state.beepTimer) {
    clearInterval(state.beepTimer);
    state.beepTimer = null;
  }
}

function startBeep() {
  if (state.beepTimer) return;
  if (!state.sound) return;
  ensureAudioContext().then(() => {
    beep(880, 0.14);
    state.beepTimer = setInterval(() => beep(880, 0.14), 1200);
  }).catch(() => {});
}

function beep(frequency = 880, duration = 0.12) {
  if (!state.audioCtx) return;
  const ctx = state.audioCtx;
  if (ctx.state === 'suspended') return;
  const oscillator = ctx.createOscillator();
  const gain = ctx.createGain();
  oscillator.type = 'square';
  oscillator.frequency.value = frequency;
  gain.gain.setValueAtTime(0.0001, ctx.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.05, ctx.currentTime + 0.01);
  gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + duration);
  oscillator.connect(gain).connect(ctx.destination);
  oscillator.start();
  oscillator.stop(ctx.currentTime + duration + 0.02);
}

function manageAlertAudio() {
  if (!state.audioEl) return;
  const top = state.activeAlerts[0];
  if (!state.sound || !top) {
    stopAlertAudio();
    stopBeep();
    return;
  }
  if (top.audio && top.audio.url) {
    stopBeep();
    const key = `${top.id}|${top.audio.url}`;
    if (state.audioKey !== key) {
      state.audioKey = key;
      state.audioEl.src = top.audio.url;
      state.audioEl.loop = true;
      try { state.audioEl.load(); } catch (error) { /* ignore */ }
    }
    if (state.audioEl.paused) {
      state.audioEl.play().catch(() => {
        const hint = $('#alert-hint');
        if (hint) hint.textContent = 'Brauzer ovozni blokladi — 🔊 tugmasini bosing';
      });
    }
  } else {
    stopAlertAudio();
    startBeep();
  }
}
