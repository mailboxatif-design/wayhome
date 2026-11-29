// ---------- basics ----------
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const tm = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '');
const ago = (s) => (s == null ? '' : s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`);
const km = (m) => (m == null ? '—' : m >= 1000 ? (m / 1000).toFixed(1) + ' km' : Math.round(m) + ' m');
const mins = (s) => (s < 90 ? '1 min' : s < 3600 ? Math.round(s / 60) + ' min' : Math.floor(s / 3600) + ' h ' + Math.round((s % 3600) / 60) + ' min');
const KIND_ICON = { home: '🏠', school: '🏫', other: '📍' };
const KIND_COLOR = { home: '#16a34a', school: '#2563eb', other: '#7c3aed' };

let TOKEN = null;
try { TOKEN = localStorage.getItem('wh_token'); } catch {}

async function api(method, url, body) {
  const r = await fetch(url, {
    method, headers: { 'Content-Type': 'application/json', ...(TOKEN ? { Authorization: 'Bearer ' + TOKEN } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 && TOKEN && !url.startsWith('/api/auth')) { logout(); throw new Error(j.detail || 'Please log in again'); }
  if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : 'Please check what you entered');
  return j;
}
function toast(msg, err) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 3500);
}
function modal(html) { $('#modal').innerHTML = html; $('#shade').hidden = false; return $('#modal'); }
function closeModal() { $('#shade').hidden = true; $('#modal').innerHTML = ''; }
$('#shade').addEventListener('mousedown', (e) => { if (e.target.id === 'shade') closeModal(); });

// ---------- auth ----------
let authMode = 'login';
$$('.tabs button').forEach((b) => (b.onclick = () => {
  authMode = b.dataset.mode;
  $$('.tabs button').forEach((x) => x.classList.toggle('on', x === b));
  $('#famRow').hidden = authMode !== 'register';
  $('#authBtn').textContent = authMode === 'register' ? 'Create account' : 'Log in';
  $('#aPass').autocomplete = authMode === 'register' ? 'new-password' : 'current-password';
  $('#authErr').textContent = '';
}));
$('#authForm').onsubmit = async (e) => {
  e.preventDefault();
  $('#authErr').textContent = '';
  $('#authBtn').disabled = true;
  try {
    const body = { email: $('#aEmail').value, password: $('#aPass').value };
    if (authMode === 'register') {
      body.family_name = $('#aFamily').value.trim() || 'My Family';
      if (body.password.length < 6) throw new Error('Password must be at least 6 characters');
    }
    const r = await api('POST', '/api/auth/' + authMode, body);
    TOKEN = r.token; try { localStorage.setItem('wh_token', TOKEN); } catch {}
    start();
  } catch (err) { $('#authErr').textContent = err.message; }
  $('#authBtn').disabled = false;
};
function logout() {
  TOKEN = null; try { localStorage.removeItem('wh_token'); } catch {}
  clearInterval(S.timer); clearInterval(S.chatTimer);
  $('#app').hidden = true; $('#auth').hidden = false;
}
$('#logoutBtn').onclick = logout;

// ---------- state ----------
const S = { data: null, sel: null, timer: null, chatTimer: null, msgs: [], fitted: false, trail: null, placing: null, lastSos: '' };

// ---------- map ----------
let map, layers;
function initMap() {
  if (map) return;
  map = L.map('map', { zoomControl: true }).setView([30.3753, 69.3451], 5);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19, attribution: '© OpenStreetMap contributors',
  }).addTo(map);
  layers = { places: L.layerGroup().addTo(map), kids: L.layerGroup().addTo(map), trail: L.layerGroup().addTo(map) };
  map.on('click', (e) => { if (S.placing) placeAt(e.latlng); });
}
function kidIcon(k) {
  const off = ['offline', 'nodata'].includes(k.state);
  return L.divIcon({ className: '', iconSize: [34, 34], iconAnchor: [17, 17],
    html: `<div class="kidpin ${off ? 'off' : ''}" style="background:${esc(k.color)}">${esc(k.name[0] || '?')}</div>` });
}
function placeIcon(p) {
  return L.divIcon({ className: '', iconSize: [34, 34], iconAnchor: [17, 17],
    html: `<div class="placepin" style="background:${KIND_COLOR[p.kind]}">${KIND_ICON[p.kind]}</div>` });
}
function drawMap() {
  const d = S.data;
  layers.places.clearLayers(); layers.kids.clearLayers();
  for (const p of d.places) {
    L.circle([p.lat, p.lon], { radius: p.radius, color: KIND_COLOR[p.kind], weight: 2, dashArray: '6 4', fillOpacity: 0.1 }).addTo(layers.places);
    L.marker([p.lat, p.lon], { icon: placeIcon(p), zIndexOffset: -100 }).bindTooltip(esc(p.name)).addTo(layers.places);
  }
  const pts = [];
  for (const k of d.children) {
    if (k.lat == null || !k.approved) continue;
    pts.push([k.lat, k.lon]);
    const m = L.marker([k.lat, k.lon], { icon: kidIcon(k), zIndexOffset: k.id === S.sel ? 1000 : 500 }).addTo(layers.kids);
    const line = k.trip ? `${k.trip.to} in ~${mins(k.trip.eta_s)} (${tm(k.trip.arrival)})` : stateText(k);
    m.bindTooltip(`<b>${esc(k.name)}</b><br>${esc(line)}`, { direction: 'top', offset: [0, -16], permanent: k.id === S.sel && !!k.trip });
    m.on('click', () => select(k.id));
    if (k.trip && k.id === S.sel) {
      L.polyline([[k.lat, k.lon], [k.trip.dest_lat, k.trip.dest_lon]], { color: k.color, weight: 4, dashArray: '2 10', lineCap: 'round' }).addTo(layers.kids);
    }
  }
  if (!S.fitted) {
    const all = pts.concat(d.places.map((p) => [p.lat, p.lon]));
    if (all.length === 1) map.setView(all[0], 15);
    else if (all.length > 1) map.fitBounds(all, { padding: [50, 50], maxZoom: 16 });
    else if (navigator.geolocation) navigator.geolocation.getCurrentPosition((pos) => map.setView([pos.coords.latitude, pos.coords.longitude], 14), () => {});
    S.fitted = true;
  }
}
async function drawTrail() {
  layers.trail.clearLayers();
  if (!S.sel) return;
  const k = S.data.children.find((c) => c.id === S.sel);
  if (!k || !k.approved) return;
  try {
    S.trail = await api('GET', `/api/children/${S.sel}/trail?hours=12`);
    const pts = S.trail.points.map((p) => [p[0], p[1]]);
    if (pts.length > 1) L.polyline(pts, { color: k.color, weight: 5, opacity: 0.85 }).addTo(layers.trail);
    renderDetail();
  } catch {}
}

// ---------- rendering ----------
function stateText(k) {
  switch (k.state) {
    case 'transit': return k.trip ? `🚶 On the way to ${k.trip.to}` : '🚶 Out and about';
    case 'home': return `🏠 At ${k.place}`;
    case 'school': return `🏫 At ${k.place}`;
    case 'place': return `📍 At ${k.place}`;
    case 'offline': return `⚠ No signal for ${ago(k.seconds_ago).replace(' ago', '')}`;
    case 'pending': return '⏳ Waiting for your approval';
    default: return '… No location yet';
  }
}
function renderKids() {
  const d = S.data;
  const approved = d.children.filter((k) => k.approved);
  const pending = d.children.filter((k) => !k.approved);
  $('#kidCount').textContent = String(approved.length);
  $('#kidCount').title = `${approved.length} connected`;
  let h = pending.map((k) => `<div class="pending"><b>📱 ${esc(k.name)}</b> wants to join your family.
    <div class="row"><button class="btn green sm" data-approve="${k.id}">✔ Approve</button><button class="btn sm" data-reject="${k.id}">✕ Reject</button></div></div>`).join('');
  const from = distPlace();
  h += approved.map((k) => {
    const off = ['offline', 'nodata'].includes(k.state);
    const m = from && k.dist ? k.dist[String(from.id)] : null;
    const fixAge = k.last_fix ? Math.max(0, Math.round((Date.now() - new Date(k.last_fix)) / 1000)) : null;
    const distLine = m == null ? '' : `<div class="dist">📏 ${yards(m)} ${m <= from.radius ? `<small>(at ${esc(from.name)})</small>` : `<small>from ${esc(from.name)}</small>`}
      ${fixAge != null ? `<small class="${fixAge < 120 ? 'fresh' : ''}"> · location ${ago(fixAge)}</small>` : ''}</div>`;
    const meta = [k.trip ? `${km(k.trip.remaining_m)} left` : k.since ? `since ${tm(k.since)}` : '',
      k.battery != null ? `🔋 ${k.battery}%` : '', ago(k.seconds_ago)].filter(Boolean).join(' · ');
    return `<div class="kid ${k.id === S.sel ? 'on' : ''}" data-kid="${k.id}">
      <div class="av" style="background:${esc(k.color)}">${esc(k.name[0])}<span class="b ${off ? 'off' : ''}"></span></div>
      <div><div class="nm">${esc(k.name)} ${k.unread ? `<span class="unread">${k.unread}</span>` : ''}</div>
      <div class="st s-${k.state}">${esc(stateText(k))}${k.trip ? ` · ETA ${mins(k.trip.eta_s)}` : ''}</div>
      ${distLine}<div class="meta">${esc(meta)}</div></div></div>`;
  }).join('');
  if (!d.children.length) {
    h = `<div class="empty">No children yet.<br><br>${d.places.length ? '' : '<b>Step 1:</b> add your Home in <b>Places</b>.<br>'}<b>${d.places.length ? 'Next' : 'Step 2'}:</b> tap <b>Add a child</b> to pair their phone.</div>`;
  }
  $('#kids').innerHTML = h;
}
// ---------- distance + refresh ----------
function yards(m) {
  const y = m * 1.0936;
  const yTxt = y < 1000 ? Math.round(y / 10) * 10 : Math.round(y / 50) * 50;
  return `≈ ${yTxt.toLocaleString()} yards` + (m >= 1000 ? ` (${(m / 1000).toFixed(1)} km)` : '');
}
function distPlace() {
  const ps = S.data ? S.data.places : [];
  if (!ps.length) return null;
  let id = null;
  try { id = +localStorage.getItem('wh_dist_from'); } catch {}
  return ps.find((p) => p.id === id) || ps.find((p) => p.kind === 'school') || ps.find((p) => p.kind === 'home') || ps[0];
}
function renderDistBar() {
  const ps = S.data.places, cur = distPlace();
  $('#distBar').hidden = !ps.length;
  const sel = $('#distFrom');
  const html = ps.map((p) => `<option value="${p.id}" ${cur && p.id === cur.id ? 'selected' : ''}>${KIND_ICON[p.kind]} ${esc(p.name)}</option>`).join('');
  if (sel.innerHTML !== html) sel.innerHTML = html;
  const until = S.data.locating_until ? new Date(S.data.locating_until) : null;
  const left = until ? Math.round((until - Date.now()) / 1000) : 0;
  $('#locating').hidden = left <= 0;
  if (left > 0) $('#locating').innerHTML = `📡 <b>Asking all phones for their location…</b><br>Phones answer at their next check-in (within about 2 min). Updates every 5 s.`;
  $('#refreshBtn').disabled = left > 150;
}
$('#distFrom').onchange = (e) => { try { localStorage.setItem('wh_dist_from', e.target.value); } catch {} renderKids(); };
$('#refreshBtn').onclick = async () => {
  try {
    $('#refreshBtn').disabled = true;
    await api('POST', '/api/locate-all');
    await refresh();
    toast('Asked all phones for a fresh location');
  } catch (e) { toast(e.message, true); $('#refreshBtn').disabled = false; }
};

$('#kids').addEventListener('click', async (e) => {
  const a = e.target.closest('[data-approve]'), r = e.target.closest('[data-reject]'), k = e.target.closest('[data-kid]');
  try {
    if (a) { await api('POST', `/api/children/${a.dataset.approve}/approve`); toast('Approved. Their location will appear shortly.'); S.sel = +a.dataset.approve; return refresh(); }
    if (r) { if (!confirm('Reject this phone?')) return; await api('DELETE', `/api/children/${r.dataset.reject}`); return refresh(); }
    if (k) select(+k.dataset.kid);
  } catch (err) { toast(err.message, true); }
});

function select(id) {
  if (S.sel !== id) { S.sel = id; S.msgs = []; }
  renderKids(); renderDetail(); drawMap(); drawTrail(); loadChat();
  const k = S.data.children.find((c) => c.id === id);
  if (k && k.lat != null) map.panTo([k.lat, k.lon]);
}

function renderDetail() {
  const box = $('#detail');
  const d = S.data;
  const k = d.children.find((c) => c.id === S.sel && c.approved);
  const alerts = d.alerts.filter((a) => a.level !== 'sos');
  const alertHtml = alerts.map((a) => `<div class="alert">⚠ ${esc(a.text)}</div>`).join('');
  if (!k) {
    box.innerHTML = `<h2>👋 Welcome, ${esc(d.family.name)}</h2>
      <div class="steps"><b>Getting started</b><ol>
        <li>${d.places.some((p) => p.kind === 'home') ? '✅' : '⬜'} Add your <b>Home</b> (and School) in <b>📍 Places</b>.</li>
        <li>${d.children.length ? '✅' : '⬜'} Install the WayHome app on your child's phone and enter your <b>family code</b>.</li>
        <li>⬜ Approve the phone here. Done!</li></ol></div>
      <div class="code" style="font-size:28px">${esc(d.family.code)}</div><p class="muted center">Your family code</p>
      ${alertHtml}
      ${d.children.some((c) => c.approved) ? '<p class="muted center" style="margin-top:14px">Select a child on the left to see details and chat.</p>' : ''}`;
    return;
  }
  let body = '';
  if (k.trip) {
    const t = k.trip;
    body = `<div class="eta">
      <div style="font-size:12.5px;opacity:.9">Predicted arrival at ${KIND_ICON[t.to_kind] || '📍'} ${esc(t.to)}</div>
      <div class="big">${tm(t.arrival)} <span style="font-size:16px;font-weight:500">· in ${mins(t.eta_s)}</span></div>
      ${t.progress != null ? `<div class="prog"><i style="width:${Math.round(t.progress * 100)}%"></i></div>` : ''}
      <div class="row"><div><b>${km(t.remaining_m)}</b>left</div>${t.done_m != null && t.done_m > 0 ? `<div><b>${km(t.done_m)}</b>done</div>` : ''}
      <div><b>${t.speed_kmh} km/h</b>${t.mode}</div>${t.started_at ? `<div><b>${tm(t.started_at)}</b>left ${esc(t.from || '')}</div>` : ''}</div>
      <div class="conf">Based on ${esc(t.basis)}${t.typical_min ? ` (usually ${t.typical_min[0] === t.typical_min[1] ? t.typical_min[0] : t.typical_min[0] + '–' + t.typical_min[1]} min)` : ''}. Distance is estimated from a straight line.</div></div>`;
  } else {
    body = `<div class="stbox"><div class="big s-${k.state}">${esc(stateText(k))}</div>
      <div class="muted" style="margin-top:4px">${k.since ? 'Since ' + tm(k.since) + ' · ' : ''}${k.last_fix ? 'Last location ' + tm(k.last_fix) : 'Waiting for the first location from the phone…'}</div></div>`;
  }
  const ev = (S.trail && S.trail.events) || [];
  const tl = ev.slice(-6).map((e) => `<div><b>${tm(e.at)}</b>${e.kind === 'arrive' ? '✅ Arrived at' : '➡ Left'} ${esc(e.place)}</div>`).join('');
  const draft = $('#msgIn') ? $('#msgIn').value : '';
  const typing = document.activeElement && document.activeElement.id === 'msgIn';
  box.innerHTML = `
    <div class="dhead"><div class="av" style="background:${esc(k.color)};width:46px;height:46px;font-size:18px">${esc(k.name[0])}</div>
      <div><h2 style="margin:0">${esc(k.name)}</h2><div class="muted">${k.battery != null ? '🔋 ' + k.battery + '% · ' : ''}${k.acc != null ? 'GPS ±' + Math.round(k.acc) + ' m · ' : ''}${ago(k.seconds_ago)}</div></div>
      <span class="badge b-${k.state}">${{ transit: 'In transit', home: 'At home', school: 'At school', place: 'At ' + esc(k.place), offline: 'Offline', nodata: 'No data' }[k.state] || ''}</span></div>
    ${body}
    ${tl ? `<div class="tl">${tl}</div>` : ''}
    ${alertHtml}
    <div class="chat">
      <h2 style="margin-bottom:8px">💬 Chat with ${esc(k.name)}
        <button class="btn sm" id="kidMenu" style="margin-left:auto">⚙</button></h2>
      <div class="msgs" id="msgs"></div>
      <div class="quick">${['Come straight home', 'Where are you?', 'Call me', "Wait, I'll pick you up"].map((q) => `<button>${q}</button>`).join('')}</div>
      <form class="sendrow" id="sendForm"><input id="msgIn" placeholder="Type a message…" maxlength="500" autocomplete="off"><button class="btn blue">Send</button></form>
    </div>`;
  renderMsgs();
  if (draft) $('#msgIn').value = draft;
  if (typing) $('#msgIn').focus();
  $('#sendForm').onsubmit = (e) => { e.preventDefault(); sendMsg($('#msgIn').value); };
  $$('.quick button', box).forEach((b) => (b.onclick = () => sendMsg(b.textContent)));
  $('#kidMenu').onclick = () => kidSettings(k);
}

// ---------- chat ----------
async function loadChat() {
  clearInterval(S.chatTimer);
  if (!S.sel) return;
  const fetchIt = async () => {
    try {
      const k = S.data.children.find((c) => c.id === S.sel);
      if (!k || !k.approved) return;
      const msgs = await api('GET', `/api/messages?child_id=${S.sel}`);
      if (JSON.stringify(msgs) !== JSON.stringify(S.msgs)) { S.msgs = msgs; renderMsgs(); }
    } catch {}
  };
  await fetchIt();
  S.chatTimer = setInterval(fetchIt, 5000);
}
function renderMsgs() {
  const el = $('#msgs');
  if (!el) return;
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  el.innerHTML = S.msgs.map((m) => `<div class="m ${m.sender === 'parent' ? 'me' : 'kidm'} ${m.kind === 'sos' ? 'sos' : ''}">${m.broadcast ? '📣 ' : ''}${m.kind === 'sos' ? '🆘 ' : m.kind === 'quick' ? '🔔 ' : ''}${esc(m.text)}<small>${tm(m.at)}${m.broadcast ? ' · to all' : ''}</small></div>`).join('')
    || '<div class="muted center">No messages yet. Say hi!</div>';
  if (atBottom || !el._init) { el.scrollTop = el.scrollHeight; el._init = true; }
}
async function sendMsg(text) {
  text = (text || '').trim();
  if (!text || !S.sel) return;
  try {
    await api('POST', '/api/messages', { child_id: S.sel, text });
    if ($('#msgIn')) $('#msgIn').value = '';
    loadChat();
  } catch (e) { toast(e.message, true); }
}
$('#broadcastBtn').onclick = () => {
  const m = modal(`<h2>📣 Message all children</h2><p class="muted">Every child's phone gets this message.</p>
    <textarea id="bText" rows="3" maxlength="500" placeholder="e.g. Dinner at 7, be home by 6:30!"></textarea>
    <div class="foot"><button class="btn" data-x>Cancel</button><button class="btn blue" data-ok>Send to all</button></div>`);
  $('#bText').focus();
  $('[data-x]', m).onclick = closeModal;
  $('[data-ok]', m).onclick = async () => {
    const text = $('#bText').value.trim(); if (!text) return;
    try { await api('POST', '/api/messages', { child_id: null, text }); closeModal(); toast('Sent to all children'); loadChat(); } catch (e) { toast(e.message, true); }
  };
};

// ---------- family code / add child ----------
function showCode() {
  const m = modal(`<h2>➕ Add a child's phone</h2>
    <ol class="steps"><li>On your child's Android phone, open Chrome and go to:<br>
      <b style="font-size:18px">${esc(location.host)}/app</b><br>
      <span class="muted">It downloads WayHome.apk. Tap it → allow "Install unknown apps" → Install.</span></li>
    <li>Open it and enter this <b>family code</b> and the child's name:</li></ol>
    <div class="code">${esc(S.data.family.code)}</div>
    <ol class="steps" start="3"><li>Allow location <b>"All the time"</b> when the app asks.</li><li>The phone appears on the left. Tap <b>Approve</b>.</li></ol>
    <div class="foot"><button class="btn" id="newCode">🔄 New code</button><button class="btn blue" data-x>Done</button></div>
    <p class="center" style="margin-top:14px"><a href="#" id="delAcct" class="muted">Delete my family account…</a></p>`);
  $('[data-x]', m).onclick = closeModal;
  $('#delAcct').onclick = async (e) => {
    e.preventDefault();
    const pw = prompt('This permanently deletes your account, all children, places, messages and location history.\n\nType your password to confirm:');
    if (!pw) return;
    try { await api('POST', '/api/account/delete', { password: pw }); closeModal(); logout(); toast('Account deleted'); }
    catch (err) { toast(err.message, true); }
  };
  $('#newCode').onclick = async () => {
    if (!confirm('Make a new code? The old code will stop working (already-paired phones keep working).')) return;
    const r = await api('POST', '/api/family/new-code'); S.data.family.code = r.code; showCode();
  };
}
$('#addKidBtn').onclick = showCode;
$('#codeBtn').onclick = showCode;

function kidSettings(k) {
  const m = modal(`<h2>⚙ ${esc(k.name)}</h2><label>Name</label><input id="kName" value="${esc(k.name)}" maxlength="60">
    <div class="foot" style="justify-content:space-between"><button class="btn red" id="kDel">Remove phone</button>
    <span><button class="btn" data-x>Cancel</button> <button class="btn blue" data-ok>Save</button></span></div>`);
  $('[data-x]', m).onclick = closeModal;
  $('[data-ok]', m).onclick = async () => { try { await api('PUT', `/api/children/${k.id}`, { name: $('#kName').value }); closeModal(); refresh(); } catch (e) { toast(e.message, true); } };
  $('#kDel').onclick = async () => {
    if (!confirm(`Remove ${k.name}'s phone? It will stop sharing location and must pair again.`)) return;
    await api('DELETE', `/api/children/${k.id}`); closeModal(); S.sel = null; refresh();
  };
}

// ---------- places ----------
function showPlaces() {
  const ps = S.data.places;
  const m = modal(`<h2>📍 Places</h2><p class="muted">The app knows when a child arrives at or leaves these places, and predicts arrival times to them.</p>
    <div class="plist">${ps.map((p) => `<div class="pl">${KIND_ICON[p.kind]} <b>${esc(p.name)}</b> <span class="muted">${p.radius} m</span>
      <span class="act"><button class="btn sm" data-edit="${p.id}">✎</button><button class="btn sm" data-del="${p.id}">🗑</button></span></div>`).join('') || '<div class="muted" style="padding:10px 0">No places yet.</div>'}</div>
    <div class="foot" style="justify-content:space-between"><button class="btn" id="hereBtn">📡 Use my current location</button>
      <button class="btn blue" id="addPlace">➕ Add place on map</button></div>`);
  $('#addPlace').onclick = () => { closeModal(); startPlacing(); };
  $('#hereBtn').onclick = () => {
    if (!navigator.geolocation) return toast('This browser cannot share location', true);
    navigator.geolocation.getCurrentPosition((pos) => { closeModal(); placeForm({ lat: pos.coords.latitude, lon: pos.coords.longitude }); },
      () => toast('Could not get your location. Click on the map instead.', true), { enableHighAccuracy: true, timeout: 10000 });
  };
  $$('[data-edit]', m).forEach((b) => (b.onclick = () => { closeModal(); placeForm(ps.find((p) => p.id === +b.dataset.edit)); }));
  $$('[data-del]', m).forEach((b) => (b.onclick = async () => {
    const p = ps.find((x) => x.id === +b.dataset.del);
    if (!confirm(`Delete "${p.name}"?`)) return;
    await api('DELETE', `/api/places/${p.id}`); await refresh(); showPlaces();
  }));
}
$('#placesBtn').onclick = showPlaces;
function startPlacing() {
  S.placing = true;
  $('#mapHint').textContent = '👆 Click on the map where the place is (zoom in first) · Esc to cancel';
  $('#mapHint').hidden = false;
  map.getContainer().style.cursor = 'crosshair';
}
function stopPlacing() { S.placing = null; $('#mapHint').hidden = true; map.getContainer().style.cursor = ''; }
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { stopPlacing(); closeModal(); } });
function placeAt(latlng) { stopPlacing(); placeForm({ lat: latlng.lat, lon: latlng.lng }); }
function placeForm(p) {
  const hasHome = S.data.places.some((x) => x.kind === 'home' && x.id !== p.id);
  const kind = p.kind || (hasHome ? 'school' : 'home');
  const m = modal(`<h2>${p.id ? '✎ Edit place' : '📍 New place'}</h2>
    <label>Name</label><input id="pName" value="${esc(p.name || (kind === 'home' ? 'Home' : kind === 'school' ? 'School' : ''))}" maxlength="60">
    <label>Type</label><select id="pKind"><option value="home">🏠 Home</option><option value="school">🏫 School</option><option value="other">📍 Other (tuition, mosque, friend…)</option></select>
    <label>Zone size: <span id="rVal">${p.radius || 150}</span> m</label><input id="pRad" type="range" min="50" max="600" step="10" value="${p.radius || 150}" style="height:auto">
    <p class="muted" style="margin-top:6px">Location: ${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}</p>
    <div class="foot"><button class="btn" data-x>Cancel</button><button class="btn blue" data-ok>Save place</button></div>`);
  $('#pKind').value = kind;
  $('#pRad').oninput = (e) => ($('#rVal').textContent = e.target.value);
  $('[data-x]', m).onclick = closeModal;
  $('[data-ok]', m).onclick = async () => {
    const body = { name: $('#pName').value.trim() || 'Place', kind: $('#pKind').value, lat: p.lat, lon: p.lon, radius: +$('#pRad').value };
    try {
      if (p.id) await api('PUT', `/api/places/${p.id}`, body); else await api('POST', '/api/places', body);
      closeModal(); toast('Place saved'); S.fitted = false; refresh();
    } catch (e) { toast(e.message, true); }
  };
}

// ---------- SOS ----------
function renderSos() {
  const sos = S.data.alerts.filter((a) => a.level === 'sos');
  const bar = $('#sosBar');
  bar.hidden = !sos.length;
  bar.innerHTML = sos.map((a) => `<div class="row">${esc(a.text)} · ${tm(a.at)}
    <button class="btn sm" data-show="${a.child_id}" data-lat="${a.lat ?? ''}" data-lon="${a.lon ?? ''}">📍 Show</button>
    <button class="btn sm" data-ack="${a.message_id}">✅ I've got it</button></div>`).join('');
  const key = sos.map((a) => a.message_id).join(',');
  if (key && key !== S.lastSos) {
    try { new Audio('data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=').play(); } catch {}
    document.title = '🆘 SOS · WayHome';
  } else if (!key) document.title = 'WayHome';
  S.lastSos = key;
}
$('#sosBar').addEventListener('click', async (e) => {
  const s = e.target.closest('[data-show]'), a = e.target.closest('[data-ack]');
  if (s) { select(+s.dataset.show); if (s.dataset.lat) map.setView([+s.dataset.lat, +s.dataset.lon], 17); }
  if (a) { await api('POST', `/api/messages/${a.dataset.ack}/ack`); toast('The child has been told help is coming'); refresh(); }
});

// ---------- loop ----------
async function refresh() {
  try {
    S.data = await api('GET', '/api/overview');
    $('#famName').textContent = S.data.family.name;
    $('#livePill').innerHTML = '<span class="live"></span>Live · ' + new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' });
    if (S.sel && !S.data.children.some((c) => c.id === S.sel)) S.sel = null;
    if (!S.sel) { const first = S.data.children.find((c) => c.approved); if (first) { S.sel = first.id; loadChat(); drawTrail(); } }
    renderDistBar(); renderKids(); renderDetail(); drawMap(); renderSos();
  } catch (e) {
    $('#livePill').innerHTML = '<span class="live bad"></span>Reconnecting…';
  }
}
let trailTick = 0;
async function start() {
  $('#auth').hidden = true; $('#app').hidden = false;
  initMap(); setTimeout(() => map.invalidateSize(), 50);
  S.fitted = false;
  await refresh();
  clearInterval(S.timer);
  // every 5 s while phones are being asked for location (Refresh), otherwise every 10 s
  S.timer = setInterval(() => {
    trailTick++;
    const fast = S.data && S.data.locating_until && new Date(S.data.locating_until) > Date.now();
    if (fast || trailTick % 2 === 0) refresh();
    if (trailTick % 12 === 0) drawTrail();
  }, 5000);
}
if (TOKEN) start(); else $('#auth').hidden = false;
