'use strict';
{
/* ================= helpers ================= */
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; };
const MON = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const dparts = s => { const [y,m,d] = (s||'').split('-').map(Number); return {y,m,d}; };
const fmtD = s => { const d = dparts(s); return d.m ? `${d.d} ${MON[d.m-1]} ${d.y}` : ''; };
const fmtLen = ms => ms ? `${Math.floor(ms/60000)}:${String(Math.round(ms/1000) % 60).padStart(2,'0')}` : '';
const hashStr = s => { let h = 0; for (const c of s) h = (h*31 + c.charCodeAt(0)) >>> 0; return h; };
const GROUPS = ['Albums','EPs','Singles','Other'];
const groupOf = k => ({Album:'Albums', EP:'EPs', Single:'Singles'})[k] || 'Other';
const CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12.5l5 5L20 6.5"/></svg>';
const PLUS = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
const HEART = on => `<svg viewBox="0 0 24 24" fill="${on?'currentColor':'none'}" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round" aria-hidden="true"><path d="M12 20s-7.5-4.6-9.3-9.2C1.5 7.6 3.6 4.5 6.9 4.5c2 0 3.6 1.1 5.1 3 1.5-1.9 3.1-3 5.1-3 3.3 0 5.4 3.1 4.2 6.3C19.5 15.4 12 20 12 20z"/></svg>`;

/* ================= API (our server, which talks to Deezer) ================= */
let ME = null;  // {user, csrf, google, mail} from /api/me
async function api(path, body, method = 'POST') {
  const opts = body === undefined ? {} : {method, headers:{'Content-Type':'application/json', 'X-CSRF-Token':ME?.csrf || ''}, body:JSON.stringify(body)};
  let r;
  try { r = await fetch('/api/' + path, {credentials:'same-origin', ...opts}); } catch { throw new Error("Can't reach the Sleeve server. Is it still running?"); }
  const j = await r.json().catch(() => ({error: 'Unexpected response from the server'}));
  if (r.status === 401 && ME?.user && !path.startsWith('auth/')) { ME.user = null; location.hash = 'signin/expired'; }
  if (!r.ok) throw Object.assign(new Error(j.error || 'Something went wrong'), {status:r.status, body:j});
  return j;
}
const memo = {};
const cached = (key, fn) => memo[key] || (memo[key] = fn().catch(e => { delete memo[key]; throw e; }));
const getArtist = id => cached('a:' + id, () => api('artist/' + id));
const getRelease = id => cached('r:' + id, () => api('release/' + id));
const search = (q, t) => cached(`s:${t}:${q.toLowerCase()}`, () => api(`search?type=${t}&q=${encodeURIComponent(q)}`));

/* ================= state, saved to data/state.json by the server ================= */
const blank = () => ({v:3, name:'', bio:'', log:{}, tr:{}, meta:{}, artists:{}, songs:{}, fav:{a:[], r:[], s:[]}, rot:{a:[], s:[]}, lists:[], reviews:[], count:'core'});
/* Reviews used to be one per release (log[id].t). Now each release can have many, each with its own date. */
function upgrade(d) {
  const st = {...blank(), ...d};
  if (!Array.isArray(st.reviews)) st.reviews = [];
  for (const [id, e] of Object.entries(st.log)) {
    if (e.t && e.t.trim()) st.reviews.push({k: 'v' + (e.at || Date.now()).toString(36) + id, id, t: e.t, r: e.r || 0, d: e.d || today(), at: e.at || Date.now()});
    delete e.t;
  }
  return st;
}
const reviewsOf = id => S.reviews.filter(v => v.id === id).sort((a, b) => b.at - a.at);
const DRAFTS = {};  // unsaved review text, per release, kept while you browse
const clock = ms => new Date(ms).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
const longDate = (d, ms) => { const p = dparts(d); return p.m ? `${p.d} ${MON[p.m-1]} ${p.y}${ms ? ' · ' + clock(ms) : ''}` : ''; };
let S = blank(), saveTimer, undoSnap = null, toastTimer, flt = 'All', lastHash = null, navTok = 0;
function persist() {
  clearTimeout(saveTimer);
  if (!ME?.user) return;
  saveTimer = setTimeout(() => api('state', S, 'PUT').catch(e => toast(e.status === 401 ? 'You were signed out. Sign in again to keep saving.' : "Couldn't save: " + e.message, false)), 250);
}
function toast(msg, undo = true) {
  $('tmsg').textContent = msg; $('undo').hidden = !undo; $('toast').classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').classList.remove('on'), 4500);
}
function commit(msg, fn) {
  undoSnap = JSON.stringify(S); fn(); persist(); render(true);
  if (msg) toast(msg);
}
$('undo').addEventListener('click', () => { if (undoSnap) { S = JSON.parse(undoSnap); undoSnap = null; persist(); render(true); } $('toast').classList.remove('on'); });

/* What we know about releases we've seen this session (from artist and release pages). */
const KNOWN = {};
const info = id => KNOWN[id] || S.meta[id];
function remember(id) {
  const k = KNOWN[id]; if (!k) return;
  S.meta[id] = {t:k.t, y:k.y, k:k.k, g:k.g || groupOf(k.k), an:k.an, aid:k.aid, c:k.c || S.meta[id]?.c || '', n: k.tracks ? k.tracks.length : S.meta[id]?.n};
}
function snapArtist(a) {
  a.releases.forEach(r => { KNOWN[r.id] = {...KNOWN[r.id], ...r, an:a.name, aid:a.id}; if (S.log[r.id] || S.fav.r.includes(r.id)) remember(r.id); });
  const ids = Object.fromEntries(GROUPS.map(g => [g, a.releases.filter(r => r.g === g).map(r => r.id)]));
  const prev = S.artists[a.id];
  S.artists[a.id] = {name:a.name, genre:prev?.genre || '', pic:a.pic, ids};
  if (JSON.stringify(prev) !== JSON.stringify(S.artists[a.id])) persist();
}

/* ================= completion ================= */
const isOn = id => !!S.log[id]?.l;
const counted = () => S.count === 'all' ? GROUPS : ['Albums','EPs'];
const idsOf = aid => { const a = S.artists[aid]; return a ? counted().flatMap(g => a.ids[g] || []) : []; };
const done = aid => idsOf(aid).filter(isOn).length;
const pct = aid => { const n = idsOf(aid).length; return n ? Math.round(done(aid) / n * 100) : 0; };
/* Progress: one block per release while they fit; big catalogues wrap into a grid of squares
   on the artist page, and become a smooth bar in compact lists. */
const BLOCKS_MAX = 24, GRID_MAX = 200;
const seg = (aid, big) => {
  const ids = idsOf(aid), n = ids.length, label = `${done(aid)} of ${n} logged`;
  const blocks = cls => `<div class="seg${cls}" role="img" aria-label="${label}">${ids.map(id => `<i class="${isOn(id)?'on':''}" title="${esc(info(id)?.t)}"></i>`).join('')}</div>`;
  if (n <= BLOCKS_MAX) return blocks(big ? ' big' : '');
  if (big && n <= GRID_MAX) return blocks(' grid');
  return `<div class="segbar${big?' big':''}" role="img" aria-label="${label}"><b style="width:${pct(aid)}%"></b></div>`;
};
const logKey = e => (e.d || '') + String(e.at || 0).padStart(14, '0');
const stamp = id => S.log[id]?.l ? (S.log[id].at || 0) : Date.now();
const allTracks = id => [...new Set((KNOWN[id]?.tracks || []).map(t => t.rid))];
const heardOf = id => isOn(id) ? allTracks(id) : (S.tr[id] || []);

function setLogged(id, on) {
  remember(id);
  if (on) S.log[id] = {...(S.log[id] || {r:0}), l:1, at:Date.now(), d:today()};
  else { if (S.log[id]) S.log[id].l = 0; delete S.tr[id]; if (S.log[id] && !S.log[id].r) delete S.log[id]; }
}
function toggleTrack(id, rid) {
  const all = allTracks(id), set = new Set(heardOf(id));
  set.has(rid) ? set.delete(rid) : set.add(rid);
  S.tr[id] = [...set]; remember(id);
  if (all.length && set.size >= all.length) { S.log[id] = {...(S.log[id] || {r:0}), l:1, at:stamp(id), d:S.log[id]?.l ? S.log[id].d : today()}; return `Every track heard: ${info(id).t} logged`; }
  if (isOn(id)) S.log[id].l = 0;
  return '';
}
function rate(id, v) {
  remember(id);
  if (!v) { if (S.log[id]) S.log[id].r = 0; return; }
  S.log[id] = {...(S.log[id] || {}), r:v, l:1, at:stamp(id), d:S.log[id]?.l ? S.log[id].d : today()};
}

/* ================= little components ================= */
const PAL = [['#f6d743','#e0457b'],['#cfe3ef','#1d3b57'],['#111111','#ff7a1a'],['#e7efe0','#3d6b35'],['#ffffff','#d0021b'],['#14142b','#e8e8f5'],['#ffd6cc','#8a2f1d'],['#e9d8f0','#5c3a73']];
function placeholder(id) {
  const h = hashStr(id || 'x'), [a,b] = PAL[h % PAL.length], p = (h >> 5) % 4; let s = '';
  if (p === 0) s = `<circle cx="50" cy="50" r="31" fill="${b}"/><circle cx="50" cy="50" r="5" fill="${a}"/>`;
  if (p === 1) for (let i = 0; i < 10; i += 2) s += `<rect y="${i*10+5}" width="100" height="10" fill="${b}"/>`;
  if (p === 2) for (let i = 6; i > 0; i--) s += `<circle cx="50" cy="104" r="${i*16}" fill="${i%2?b:a}"/>`;
  if (p === 3) s = `<rect x="20" y="20" width="60" height="60" fill="none" stroke="${b}" stroke-width="7"/><rect x="38" y="38" width="24" height="24" fill="${b}"/>`;
  return `<svg class="cv" viewBox="0 0 100 100" aria-hidden="true"><rect width="100" height="100" fill="${a}"/>${s}</svg>`;
}
/* Artwork fades in as it arrives; anything already seen shows straight away on re-render. */
const LOADED = new Set();
document.addEventListener('load', e => { const t = e.target; if (t.tagName === 'IMG') { t.classList.add('ld'); LOADED.add(t.getAttribute('src')); } }, true);
const urlOf = id => KNOWN[id]?.c || S.meta[id]?.c || Object.values(S.songs).find(s => s.rg === id)?.c || '';
const cover = (id, title, size = 250) => { let u = urlOf(id); if (!u) return placeholder(id); if (size > 250) u = u.replace('/250x250-', '/1000x1000-');
  return `<img class="cv${LOADED.has(u) ? ' ld' : ''}" src="${esc(u)}" alt="${esc(title)} cover" loading="lazy" decoding="async" data-id="${esc(id)}">`; };
const avatar = (pic, name) => pic ? `<img class="av${LOADED.has(pic) ? ' ld' : ''}" src="${esc(pic)}" alt="" loading="lazy">` : initial(name);
const fmtFans = new Intl.NumberFormat('en-GB', {notation:'compact', maximumFractionDigits:1});
const fans = n => fmtFans.format(n).toUpperCase() + ' fans';
/* Remember covers from search results so they can be drawn anywhere. */
function seen(rows, type) {
  if (type === 'album') rows.forEach(r => { KNOWN[r.id] = {...r, ...KNOWN[r.id], c:r.c}; });
  if (type === 'song') rows.forEach(r => { KNOWN[r.rg] = {t:r.rgt, an:r.an, aid:r.aid, ...KNOWN[r.rg], c:r.c}; });
}
// No art in the Cover Art Archive: swap in a generated placeholder.
document.addEventListener('error', e => { const t = e.target; if (t.tagName === 'IMG' && t.classList.contains('cv')) t.outerHTML = placeholder(t.dataset.id); }, true);
const initial = (name, cls = 'av') => `<span class="${cls}" aria-hidden="true">${esc((name || '?').replace(/^the\s+/i, '')[0] || '?')}</span>`;
const stars = (r, id) => `<span class="stars" role="slider" tabindex="0" aria-label="Your rating" aria-valuemin="0" aria-valuemax="10" aria-valuenow="${r}" aria-valuetext="${r/2} stars" data-stars="${id}"><span class="bg">★★★★★</span><span class="fg" style="width:${r*10}%">★★★★★</span></span>`;
const mini = r => r ? `<span class="mini" aria-label="${r/2} stars"><span class="bg">★★★★★</span><span class="fg" style="width:${r*10}%">★★★★★</span></span>` : '';
const isFav = (k, v) => S.fav[k].includes(v);
const heart = (k, v, label) => { const on = isFav(k, v); return `<button class="tick heart${on?' on':''}" data-act="fav" data-k="${k}" data-v="${esc(v)}" aria-pressed="${on}" aria-label="${on?'Remove favourite':'Favourite'}: ${esc(label)}">${HEART(on)}</button>`; };
const loadingView = label => `<div class="wrap loading"><i></i><span>${esc(label)}</span></div>`;
/* Back: returns to wherever you came from inside Sleeve, or to a sensible parent page if you arrived directly. */
/* Each history entry remembers how many Sleeve pages deep it is, so Back knows whether there's somewhere to go back to. */
function trackDepth() {
  if (typeof history.state?.n === 'number') inAppHistory = history.state.n;
  else { inAppHistory = location.hash && lastHash !== null ? inAppHistory + 1 : 0; history.replaceState({n:inAppHistory}, ''); }
}
let inAppHistory = 0;
const backBar = fallback => `<div class="wrap backbar"><button class="back" type="button" data-act="back" data-fb="${esc(fallback)}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>Back</button></div>`;
const errorView = msg => `<div class="wrap"><div class="err"><b>Couldn't load this.</b> ${esc(msg)} <button class="btn" data-act="retry" style="margin-left:8px">Try again</button></div></div>`;

/* Show a loading message if data takes more than a moment. */
async function need(p, label, tok) {
  const t = setTimeout(() => { if (tok === navTok) $('app').innerHTML = loadingView(label); }, 150);
  const t2 = setTimeout(() => { if (tok === navTok) $('app').innerHTML = loadingView(label + ' This is taking longer than usual.'); }, 8000);
  try { return await p; } finally { clearTimeout(t); clearTimeout(t2); }
}

/* ================= 30-second previews (from Deezer) ================= */
const player = new Audio(); player.preload = 'none'; player.volume = 0.8;
let playing = null, loadingPreview = false;  // the track id being previewed
const PLAY_I = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z" fill="currentColor"/></svg>';
const PAUSE_I = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 5h3.5v14H7zM13.5 5H17v14h-3.5z" fill="currentColor"/></svg>';
const isPlaying = rid => playing === rid && !player.paused;
const playLabel = (rid, t) => `${isPlaying(rid) ? 'Pause' : 'Play'} preview of ${t}`;
const playBtn = (rid, t) => `<button class="pbtn${playing === rid ? ' on' : ''}" data-act="play" data-rid="${esc(rid)}" data-t="${esc(t)}" type="button" aria-label="${esc(playLabel(rid, t))}" title="30-second preview">${isPlaying(rid) ? PAUSE_I : PLAY_I}</button>`;
const bigPlayBtn = (rid, t) => `<button class="btn${playing === rid ? ' on' : ''}" data-act="play" data-big="1" data-rid="${esc(rid)}" data-t="${esc(t)}" type="button">${isPlaying(rid) ? PAUSE_I + ' Pause' : PLAY_I + ' Preview'}</button>`;
function syncPlay() {
  document.querySelectorAll('[data-act=play]').forEach(b => {
    const rid = b.dataset.rid, on = isPlaying(rid);
    b.classList.toggle('on', rid === playing);
    b.classList.toggle('busy', rid === playing && loadingPreview);
    b.innerHTML = b.dataset.big ? (on ? PAUSE_I + ' Pause' : PLAY_I + ' Preview') : (on ? PAUSE_I : PLAY_I);
    if (!b.dataset.big) b.setAttribute('aria-label', playLabel(rid, b.dataset.t));
    if (rid !== playing) b.style.removeProperty('--p');
  });
}
function stopPreview() {
  if (!playing) return;
  playing = null; loadingPreview = false; player.pause(); player.removeAttribute('src'); player.load(); syncPlay();
}
async function togglePlay(rid, title) {
  if (playing === rid && player.src) { player.paused ? player.play().catch(() => {}) : player.pause(); return; }
  stopPreview();
  playing = rid; loadingPreview = true; syncPlay();
  try {
    const {url} = await api('preview/' + rid);
    if (playing !== rid) return;  // they pressed something else meanwhile
    if (!url) { stopPreview(); return toast(`There's no preview for ${title}`, false); }
    player.src = url; await player.play();
  } catch (e) {
    if (playing === rid) { stopPreview(); toast("Couldn't play that preview. Try again in a moment.", false); }
  } finally { if (playing === rid) { loadingPreview = false; syncPlay(); } }
}
player.addEventListener('play', syncPlay);
player.addEventListener('pause', syncPlay);
player.addEventListener('ended', () => { playing = null; syncPlay(); });
player.addEventListener('timeupdate', () => {
  if (!playing || !player.duration) return;
  const p = (player.currentTime / player.duration).toFixed(3);
  document.querySelectorAll(`[data-act=play][data-rid="${CSS.escape(playing)}"]`).forEach(b => b.style.setProperty('--p', p));
});

/* ================= views ================= */
function vHome() {
  const logged = Object.entries(S.log).filter(([id, e]) => e.l && S.meta[id]);
  const tracks = logged.reduce((n, [id]) => n + (S.meta[id].n || 0), 0) + Object.entries(S.tr).filter(([id]) => !isOn(id)).reduce((n, [, t]) => n + t.length, 0);
  const reviews = S.reviews.length;
  const recent = logged.sort((a, b) => logKey(b[1]).localeCompare(logKey(a[1]))).slice(0, 6).map(([id]) => id);
  const arts = Object.keys(S.artists).filter(aid => done(aid) || S.fav.a.includes(aid)).sort((a, b) => pct(b) - pct(a));
  return `<section class="band"><div class="wrap hero">
    <div>
      <h1>Your listening</h1>
      <p class="lede">Log the albums, EPs and singles you've heard. Every artist fills up as you work through their catalogue.</p>
      <div class="stats">
        <div><b>${logged.length}</b><span>releases logged</span></div>
        <div><b>${tracks}</b><span>tracks heard</span></div>
        <div><b>${reviews}</b><span>reviews</span></div>
        <div><b>${S.lists.length}</b><span>lists</span></div>
      </div>
    </div>
    ${recent.length ? `<div class="mosaic" aria-label="Your most recent logs, newest first">${recent.map((id, i) => { const m = S.meta[id]; return i
      ? `<a href="#release/${id}">${cover(id, m.t)}<small>${esc(m.t)}</small></a>`
      : `<a class="latest" href="#release/${id}">${cover(id, m.t, 500)}<span class="cap"><span class="mute">Latest log · ${fmtD(S.log[id].d)}</span><b>${esc(m.t)}</b><span>${esc(m.an)} · ${esc(m.k)} ${mini(S.log[id].r)}</span></span></a>`; }).join('')}</div>`
    : `<div class="empty"><b>Nothing logged yet.</b> Search for an artist above, open their page and tick what you've heard. Your latest logs will build a trail here.</div>`}
  </div></section>
  <section class="band rule"><div class="wrap">
    <div class="head2"><h2>Discography progress</h2><span class="mute">Each block is one ${S.count === 'all' ? 'release' : 'album or EP'}</span></div>
    ${arts.length ? `<div class="artists">${arts.map(aid => { const a = S.artists[aid]; return `<a class="acard" href="#artist/${aid}">
      <div class="row"><div><h3>${esc(a.name)}</h3><span class="mute">${esc(a.genre || '')}</span></div><span class="pct${pct(aid) === 100 ? ' done' : ''}">${pct(aid)}%</span></div>
      ${seg(aid)}<p>${done(aid)} of ${idsOf(aid).length} logged</p></a>`; }).join('')}</div>`
    : '<div class="empty">Artists you start logging show up here with their completion.</div>'}
  </div></section>`;
}

async function vSearch(type, q, tok) {
  const tabs = [['artist','Artists'],['album','Albums & EPs'],['song','Songs']];
  const head = `<section class="band"><div class="wrap"><span class="mute">Search</span><h1>${esc(q)}</h1>
    <div class="tabs">${tabs.map(([t, l]) => `<a class="chip${t === type ? ' on' : ''}" href="#search/${t}/${encodeURIComponent(q)}" style="display:inline-flex;align-items:center;text-decoration:none">${l}</a>`).join('')}</div>`;
  if (!q) return head + '<p class="mute">Type something to search.</p></div></section>';
  const rows = await need(search(q, type).then(rows => (seen(rows, type), rows)), `Searching for "${q}"…`, tok);
  const li = rows.map(r => type === 'artist'
    ? `<li><a href="#artist/${r.id}">${avatar(r.pic, r.name)}<span><b>${esc(r.name)}</b><small>Artist${r.fans ? ' · ' + fans(r.fans) : ''}</small></span></a></li>`
    : type === 'album'
    ? `<li><a href="#release/${r.id}">${cover(r.id, r.t)}<span><b>${esc(r.t)}</b><small>${esc(r.k)} · ${esc(r.an)}</small></span></a></li>`
    : `<li class="withplay"><a href="#release/${r.rg}">${cover(r.rg, r.rgt)}<span><b>${esc(r.t)}</b><small>Song · ${esc(r.an)} · ${esc(r.rgt)}</small></span></a>${playBtn(r.rid, r.t)}</li>`).join('');
  return head + (rows.length ? `<ul class="sres">${li}</ul>` : '<div class="empty">No matches. Try a different spelling, or another tab.</div>') + '</div></section>';
}

async function vArtist(id, tok) {
  const a = await need(getArtist(id), 'Loading the discography…', tok);
  snapArtist(a);
  if (!S.artists[id].genre) loadGenre(id, tok);
  const p = pct(id), all = idsOf(id).length;
  const next = a.releases.find(r => r.g === 'Albums' && !isOn(r.id)) || a.releases.find(r => counted().includes(r.g) && !isOn(r.id));
  const groups = GROUPS.filter(g => a.releases.some(r => r.g === g));
  if (flt !== 'All' && !groups.includes(flt)) flt = 'All';
  return `<section class="band artist-hero"${a.pic ? ` style="--pic:url(&quot;${esc(a.pic)}&quot;)"` : ''}>${backBar('home')}<div class="wrap ahead">
    <div><span class="mute">Artist</span><div style="display:flex;gap:14px;align-items:center;flex-wrap:wrap"><h1>${esc(a.name)}</h1>${heart('a', a.id, a.name)}</div>
      <div class="meta" id="ameta">${esc([S.artists[id].genre, a.first ? 'first release ' + a.first : '', a.fans ? fans(a.fans) : ''].filter(Boolean).join(' · '))}</div>
      ${next ? `<p style="margin-top:22px">Up next for you: <a class="crumb" href="#release/${next.id}">${esc(next.t)}</a> <span class="mute">${next.y ? '(' + next.y + ')' : ''}</span></p>` : all ? '<p style="margin-top:22px"><b>Discography complete.</b></p>' : ''}
    </div>
    <div class="meter"><div class="pct">${p}%</div><p>${done(id)} of ${all} ${S.count === 'all' ? 'releases' : 'albums and EPs'} logged</p>${seg(id, true)}
      <label class="scope"><input type="checkbox" id="scope" ${S.count === 'all' ? 'checked' : ''}> Count singles and other releases too</label></div>
  </div></section>
  <section class="rule"><div class="wrap band" style="padding-top:20px">
    <div class="chips" role="group" aria-label="Filter releases">${['All', ...groups].map(g => `<button class="chip${flt === g ? ' on' : ''}" data-act="flt" data-v="${g}" aria-pressed="${flt === g}">${g}</button>`).join('')}</div>
    ${groups.filter(g => flt === 'All' || flt === g).map(g => { const rs = a.releases.filter(r => r.g === g);
      return `<div class="sec-title"><h2>${g}</h2><span class="mute">${rs.filter(r => isOn(r.id)).length} / ${rs.length}</span></div>
      <div class="grid">${rs.map(r => { const on = isOn(r.id); return `<div class="rcard${on ? ' on' : ''}">
        <a class="t" href="#release/${r.id}">${cover(r.id, r.t)}<h3>${esc(r.t)}</h3></a>
        <div class="sub"><span>${r.y || ''}${g === 'Other' ? ' · ' + esc(r.k) : ''} ${mini(S.log[r.id]?.r)}</span>
        <button class="tick${on ? ' on' : ''}" data-act="log" data-id="${r.id}" aria-pressed="${on}" aria-label="${on ? 'Listened: ' : 'Mark listened: '}${esc(r.t)}">${on ? CHECK : PLUS}</button></div>
      </div>`; }).join('')}</div>`; }).join('') || '<div class="empty">No releases listed for this artist.</div>'}
  </div></section>`;
}

async function vRelease(id, tok) {
  const r = await need(getRelease(id), 'Loading the tracklist…', tok);
  KNOWN[id] = {...KNOWN[id], ...r};
  if (S.log[id] || S.fav.r.includes(id)) remember(id);
  const e = S.log[id] || {r:0, l:0}, heard = new Set(heardOf(id));
  let disc = null;
  return `<section class="band">${backBar(r.aid ? 'artist/' + r.aid : 'home')}<div class="wrap rel">
    <div>${cover(id, r.t, 500)}</div>
    <div>
      ${r.aid ? `<a class="crumb" href="#artist/${r.aid}">${esc(r.an)}</a>` : `<span>${esc(r.an)}</span>`}
      <h1>${esc(r.t)}</h1>
      <div class="mute">${esc(r.k)}${r.y ? ' · ' + r.y : ''}${r.tracks.length ? ` · ${r.tracks.length} track${r.tracks.length > 1 ? 's' : ''}` : ''}</div>
      <div class="score">
        <div class="num${e.r ? '' : ' none'}">${e.r ? e.r.toFixed(1) : '–'}</div>
        <div class="who"><b>Your score</b><span>${e.r ? `${e.r/2} stars` : 'Tap the stars to rate it'}</span></div>
      </div>
      <div class="actions">
        <button class="btn${e.l ? ' on' : ''}" data-act="log" data-id="${id}" aria-pressed="${!!e.l}">${e.l ? CHECK + ' Listened' : PLUS + ' Log as listened'}</button>
        ${stars(e.r || 0, id)}
        ${heart('r', id, r.t)}
        <details class="listpick">
          <summary class="btn">${PLUS} ${(() => { const n = S.lists.filter(l => l.items.includes(id)).length; return n ? `In ${n} list${n > 1 ? 's' : ''}` : 'Add to list'; })()}</summary>
          <div class="lpanel">
            <label class="l" for="addl">Add to a list</label>
            <div class="inline"><select id="addl">${S.lists.map(l => `<option value="${esc(l.id)}">${esc(l.name)}${l.items.includes(id) ? ' (added)' : ''}</option>`).join('')}<option value="__new">＋ New list…</option></select>
            <button class="btn dark" data-act="addto" data-id="${id}" type="button">Add</button></div>
            <input id="newl" type="text" maxlength="80" placeholder="Name your new list" aria-label="New list name"${S.lists.length ? ' hidden' : ''}>
          </div>
        </details>
        ${r.tracks.length ? bigPlayBtn(r.tracks[0].rid, r.tracks[0].t) : ''}
      </div>
      <label class="l" for="rev">${reviewsOf(id).length ? 'Write another review' : 'Write a review'}</label>
      <textarea id="rev" data-id="${id}" placeholder="What did you make of it?" maxlength="20000">${esc(DRAFTS[id] || '')}</textarea>
      <div class="revbar">
        <span class="saved" id="saved">${DRAFTS[id] ? 'Draft, not saved yet' : ''}</span>
        <button class="btn dark" id="revsave" data-act="revsave" data-id="${id}" type="button"${(DRAFTS[id] || '').trim() ? '' : ' disabled'}>Save review</button>
      </div>
      ${reviewsOf(id).length ? `<div class="myrevs"><h3>Your reviews</h3>${reviewsOf(id).map(v => `<article class="myrev">
        <div class="mrhead"><span class="mute">${longDate(v.d, v.at)}</span>${mini(v.r)}<button class="linkbtn" data-act="revdel" data-k="${esc(v.k)}" type="button">Delete</button></div>
        <p>${esc(v.t)}</p></article>`).join('')}</div>` : ''}
      <div class="inline">
        <div><label class="l" for="dt" style="margin-top:8px">Date listened</label><input id="dt" type="date" data-id="${id}" value="${esc(e.d || '')}" max="${today()}"></div>
      </div>
    </div>
  </div></section>
  <section class="band rule"><div class="wrap">
    <div class="head2"><h2>Tracklist</h2>${r.tracks.length ? `<span class="mute">${heard.size} / ${allTracks(id).length} heard</span>` : ''}</div>
    ${r.tracks.length ? `<ol class="tracks">${r.tracks.map((t, i) => { const h = heard.has(t.rid); const d = t.disc && t.disc !== disc ? `<li class="disc">Disc ${disc = t.disc}</li>` : '';
      return `${d}<li class="${h ? 'on' : ''}"><span class="n">${i + 1}</span>${playBtn(t.rid, t.t)}<span class="nm">${esc(t.t)}</span><span class="len">${fmtLen(t.len)}</span>
      ${heart('s', t.rid, t.t)}
      <button class="tick${h ? ' on' : ''}" data-act="track" data-id="${id}" data-rid="${esc(t.rid)}" aria-pressed="${h}" aria-label="${h ? 'Heard' : 'Mark heard'}: ${esc(t.t)}">${h ? CHECK : PLUS}</button></li>`; }).join('')}</ol>`
    : '<div class="empty">No tracklist available for this release.</div>'}
  </div></section>`;
}

function vDiary() {
  const revRows = S.reviews.filter(v => S.meta[v.id]).map(v => ({id:v.id, d:v.d, at:v.at, r:v.r, t:v.t, time:true}));
  const reviewed = new Set(revRows.map(x => x.id + '|' + x.d));
  const logRows = Object.entries(S.log).filter(([id, e]) => e.l && S.meta[id] && !reviewed.has(id + '|' + e.d)).map(([id, e]) => ({id, d:e.d, at:e.at || 0, r:e.r, t:''}));
  const rows = [...revRows, ...logRows].sort((a, b) => logKey(b).localeCompare(logKey(a)));
  return `<section class="band"><div class="wrap">
    <h1>Diary</h1><p class="lede">Everything you've logged and reviewed, newest first.</p>
    ${rows.length ? `<table class="stack"><thead><tr><th>Date</th><th></th><th>Release</th><th>Rating</th><th>Review</th></tr></thead><tbody>
    ${rows.map(x => { const m = S.meta[x.id], d = dparts(x.d); return `<tr>
      <td class="date"><b>${d.d || ''}</b>${d.m ? MON[d.m-1] + ' ' + d.y : ''}${x.time ? `<small>${clock(x.at)}</small>` : ''}</td>
      <td><a href="#release/${x.id}" aria-label="${esc(m.t)}">${cover(x.id, m.t)}</a></td>
      <td><a href="#release/${x.id}">${esc(m.t)}</a><br><span class="mute">${esc(m.an)}${m.y ? ' · ' + m.y : ''}</span></td>
      <td>${mini(x.r)}</td><td class="revtext">${esc(x.t)}</td></tr>`; }).join('')}</tbody></table>` : '<div class="empty">Nothing logged yet.</div>'}
  </div></section>`;
}

function vLists() {
  return `<section class="band"><div class="wrap">
    <h1>Lists</h1><p class="lede">Rank, collect and share albums, EPs and songs.</p>
    <form class="newlist" id="nl">
      <div><label for="ln">List name</label><input id="ln" type="text" required placeholder="Albums for a long drive"></div>
      <div><label for="ld">Description</label><input id="ld" type="text" placeholder="Optional"></div>
      <button class="btn dark" type="submit">Create list</button>
    </form>
    ${S.lists.length ? `<div class="lists">${S.lists.map(l => `<a class="lcard" href="#list/${esc(l.id)}">
      <div class="quad">${[0,1,2,3].map(i => l.items[i] ? itemInfo(l.items[i]).cov : '<div class="ph"></div>').join('')}</div>
      <h3>${esc(l.name)}</h3><p>${itemCount(l.items.length)}${l.desc ? ' · ' + esc(l.desc) : ''}</p></a>`).join('')}</div>` : '<div class="empty" style="margin-top:20px">No lists yet. Create one above, then search for albums and songs to add.</div>'}
  </div></section>`;
}
/* List items are release ids, or "s:<track id>" for songs (details kept in S.songs). */
const isSongItem = x => x.startsWith('s:');
function itemInfo(x) {
  if (isSongItem(x)) {
    const rid = x.slice(2), s = S.songs[rid] || {t:'Unknown song', an:''};
    return {song:true, rid, t:s.t, an:s.an, sub:`Song · ${s.an}${s.rgt ? ' · ' + s.rgt : ''}`, href:s.rg ? `#release/${s.rg}` : '', cov:cover(s.rg || rid, s.rgt || s.t)};
  }
  const m = info(x) || {t:'Unknown release', an:''};
  return {song:false, t:m.t, an:m.an, sub:`${m.k ? m.k + ' · ' : ''}${m.an}${m.y ? ' · ' + m.y : ''}`, href:`#release/${x}`, cov:cover(x, m.t), y:m.y, r:S.log[x]?.r};
}
const itemCount = n => `${n} item${n === 1 ? '' : 's'}`;
const shareText = l => `${l.name}${l.desc ? '\n' + l.desc : ''}\n\n` + l.items.map((x, i) => { const m = itemInfo(x); return `${i+1}. ${m.t} — ${m.an}${m.y ? ' (' + m.y + ')' : ''}${m.song ? ' [song]' : ''}`; }).join('\n');
function vList(l) {
  return `<section class="band"><div class="wrap">
    <a class="crumb" href="#lists">All lists</a>
    <h1 style="margin-top:12px">${esc(l.name)}</h1>${l.desc ? `<p class="lede">${esc(l.desc)}</p>` : '<p></p>'}
    <div class="actions"><button class="btn dark" data-act="copy" data-id="${esc(l.id)}">Copy list to share</button><button class="btn" data-act="dellist" data-id="${esc(l.id)}">Delete list</button></div>
    <div class="ladd">
      <label class="l" for="lsearch">Add to this list</label>
      <input id="lsearch" type="search" data-id="${esc(l.id)}" placeholder="Search albums, EPs and songs" autocomplete="off" maxlength="100" value="${esc(LSEARCH.q)}">
      <div id="lres" aria-live="polite">${lresHTML(l)}</div>
    </div>
    ${l.items.length ? `<p class="hint">Drag <span aria-hidden="true">⠿</span> to reorder, or focus it and use the arrow keys.</p>` : ''}
    <ol class="litems" data-list="${esc(l.id)}">${l.items.map((x, i) => { const m = itemInfo(x); return `<li data-i="${i}">
      <button class="grip" type="button" data-grip="${i}" aria-label="Move ${esc(m.t)}: use arrow keys">${GRIP}</button>
      ${m.href ? `<a href="${m.href}" tabindex="-1" aria-hidden="true">${m.cov}</a>` : m.cov}
      <div class="nm">${m.href ? `<a href="${m.href}">${esc(m.t)}</a>` : `<b>${esc(m.t)}</b>`}<small>${esc(m.sub)} ${mini(m.r)}</small></div>
      ${m.song ? playBtn(m.rid, m.t) : ''}
      <button class="tick" data-act="rm" data-id="${esc(l.id)}" data-i="${i}" aria-label="Remove ${esc(m.t)}">✕</button></li>`; }).join('')}</ol>
    ${l.items.length ? '' : '<div class="empty">Empty list. Search above to add albums, EPs and songs.</div>'}
    ${l.items.length ? `<div class="share" id="sharebox">${esc(shareText(l))}</div>` : ''}
  </div></section>`;
}
const GRIP = '<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="currentColor"><circle cx="9" cy="6" r="1.6"/><circle cx="15" cy="6" r="1.6"/><circle cx="9" cy="12" r="1.6"/><circle cx="15" cy="12" r="1.6"/><circle cx="9" cy="18" r="1.6"/><circle cx="15" cy="18" r="1.6"/></g></svg>';

/* search to add, on a list page */
const LSEARCH = {q:'', albums:[], songs:[], busy:false, err:''};
let lsTimer = 0, lsTok = 0;
function lresHTML(l) {
  if (!LSEARCH.q.trim()) return '';
  if (LSEARCH.err) return `<p class="hint">${esc(LSEARCH.err)}</p>`;
  if (LSEARCH.busy && !LSEARCH.albums.length && !LSEARCH.songs.length) return '<p class="hint">Searching…</p>';
  const row = (key, inList, cov, t, sub) => `<li>${cov}<span><b>${esc(t)}</b><small>${esc(sub)}</small></span>
    <button class="btn${inList ? ' on' : ''}" data-act="ladd" data-key="${esc(key)}" type="button"${inList ? ' disabled' : ''}>${inList ? CHECK + ' Added' : PLUS + ' Add'}</button></li>`;
  const albums = LSEARCH.albums.slice(0, 5).map(r => row('r:' + r.id, l.items.includes(r.id), cover(r.id, r.t), r.t, `${r.k} · ${r.an}`)).join('');
  const songs = LSEARCH.songs.slice(0, 5).map(r => row('s:' + r.rid, l.items.includes('s:' + r.rid), cover(r.rg, r.rgt), r.t, `Song · ${r.an} · ${r.rgt}`)).join('');
  if (!albums && !songs) return '<p class="hint">No matches. Try a different spelling.</p>';
  return `${albums ? `<h3 class="lrh">Albums &amp; EPs</h3><ul class="lres">${albums}</ul>` : ''}${songs ? `<h3 class="lrh">Songs</h3><ul class="lres">${songs}</ul>` : ''}`;
}
function redrawLres() { const box = $('lres'), l = S.lists.find(x => x.id === $('lsearch')?.dataset.id); if (box && l) box.innerHTML = lresHTML(l); }
function listSearch(q) {
  LSEARCH.q = q; LSEARCH.err = ''; clearTimeout(lsTimer);
  if (!q.trim()) { LSEARCH.albums = LSEARCH.songs = []; return redrawLres(); }
  LSEARCH.busy = true; redrawLres();
  const tok = ++lsTok;
  lsTimer = setTimeout(async () => {
    try {
      const [albums, songs] = await Promise.all([search(q.trim(), 'album'), search(q.trim(), 'song')]);
      if (tok !== lsTok) return;
      seen(albums, 'album'); seen(songs, 'song');
      Object.assign(LSEARCH, {albums, songs, busy:false});
    } catch (e) { if (tok === lsTok) Object.assign(LSEARCH, {busy:false, err:"Couldn't search right now. Try again in a moment."}); }
    redrawLres();
  }, 250);
}
function moveItem(listId, from, to) {
  const l = S.lists.find(x => x.id === listId); if (!l || from === to || to < 0 || to >= l.items.length) return false;
  commit(null, () => { const [x] = l.items.splice(from, 1); l.items.splice(to, 0, x); });
  return true;
}
/* drag to reorder (mouse, touch and pen) */
document.addEventListener('pointerdown', e => {
  const g = e.target.closest('[data-grip]'); if (!g || e.button > 0) return;
  e.preventDefault();
  const li = g.closest('li'), ol = li.parentElement, from = [...ol.children].indexOf(li);
  li.classList.add('dragging'); document.body.classList.add('is-dragging');
  const move = ev => {
    const y = ev.clientY;
    const before = [...ol.children].find(x => x !== li && y < x.getBoundingClientRect().top + x.offsetHeight / 2) || null;
    if (before !== li.nextSibling) ol.insertBefore(li, before);
    if (y < 60) scrollBy(0, -12); else if (y > innerHeight - 60) scrollBy(0, 12);
  };
  const end = () => {
    document.removeEventListener('pointermove', move); document.removeEventListener('pointerup', end); document.removeEventListener('pointercancel', end);
    li.classList.remove('dragging'); document.body.classList.remove('is-dragging');
    const to = [...ol.children].indexOf(li);
    if (to !== from) { moveItem(ol.dataset.list, from, to); toast('List reordered'); }
  };
  document.addEventListener('pointermove', move); document.addEventListener('pointerup', end); document.addEventListener('pointercancel', end);
});
document.addEventListener('keydown', e => {
  const g = e.target.closest?.('[data-grip]'); if (!g || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
  e.preventDefault();
  const from = +g.dataset.grip, to = from + (e.key === 'ArrowUp' ? -1 : 1), id = g.closest('ol').dataset.list;
  if (moveItem(id, from, to)) requestAnimationFrame(() => document.querySelector(`[data-grip="${to}"]`)?.focus());
});

function vFollowing() {
  return `<section class="band"><div class="wrap">
    <h1>Following</h1><p class="lede">Follow listeners and artists to see their progress, rotation and reviews. Following is one-way and every profile is open.</p>
    <div class="soon">
      <div><h3>Arrives with accounts</h3><p>Following needs other people on Sleeve, so it switches on once accounts and a shared server are in place. Your logs, ratings and lists already save, ready to carry over.</p></div>
      <div><h3>Verified artists <span class="vbadge" aria-hidden="true">✓</span></h3><p>Artists will be able to claim their page, get a verified badge, share their own rotation and reviews, and be followed like anyone else.</p></div>
    </div>
  </div></section>`;
}

async function vProfile(note) {
  const account = vAccount();
  if (NOTE_PROFILE[note]) { history.replaceState(history.state, '', '#profile'); lastHash = 'profile'; setTimeout(() => toast(NOTE_PROFILE[note], false)); }
  let rot = null, rotErr = '';
  if (ME.user.listenbrainz) { try { rot = await getRotation(); } catch (e) { rotErr = e.message; } }
  const rotation = vRotation(rot, rotErr);
  const arts = Object.keys(S.artists).filter(aid => done(aid)).sort((a, b) => pct(b) - pct(a) || done(b) - done(a));
  const logged = Object.values(S.log).filter(e => e.l).length;
  const revs = S.reviews.filter(v => S.meta[v.id]).sort((a, b) => b.at - a.at);
  const name = S.name || 'You';
  const artOpts = [...new Set([...S.fav.a, ...Object.keys(S.artists)])].filter(aid => S.artists[aid]);
  const sel = (id, cur, opts) => `<select id="${id}" aria-label="Rotation slot">${[['', 'Nothing'], ...opts].map(([v, l]) => `<option value="${esc(v)}"${v === cur ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  return `<section class="band"><div class="wrap phead">
    <span class="av big" aria-hidden="true">${esc(name[0])}</span>
    <div><h1>${esc(name)}</h1><div class="handle">@you</div>${S.bio ? `<p class="bio">${esc(S.bio)}</p>` : ''}
      <details class="edit"><summary>Edit profile</summary><div class="inline"><input id="pname" type="text" aria-label="Display name" placeholder="Display name" value="${esc(S.name)}"><input id="pbio" type="text" aria-label="Bio" placeholder="A line about your taste" value="${esc(S.bio)}"></div></details></div>
    <div class="stats">
      <div><b>${logged}</b><span>logged</span></div>
      <div><b>${arts.filter(aid => pct(aid) === 100).length}</b><span>completed</span></div>
      <div><b>${revs.length}</b><span>reviews</span></div>
      <div><b>${S.fav.a.length + S.fav.r.length + S.fav.s.length}</b><span>favourites</span></div>
    </div>
  </div></section>
  <section class="band rule"><div class="wrap" id="rotation">
    ${rotation}
    ${rot?.connected ? '' : `<details class="manual"${S.rot.a.length || S.rot.s.length ? ' open' : ''}><summary>Or pick your own for now</summary>
    <h3 class="rh">Top artists</h3>
    <div class="rots">${[0,1,2].map(i => { const aid = S.rot.a[i], a = S.artists[aid]; return a
      ? `<a class="rot" href="#artist/${aid}">${a.pic ? `<img class="rart${LOADED.has(a.pic) ? ' ld' : ''}" src="${esc(a.pic)}" alt="">` : initial(a.name, 'rart')}<b>${esc(a.name)}</b><small>${esc(a.genre || '')}</small></a>`
      : '<div class="rot"><div class="rph">Empty</div></div>'; }).join('')}</div>
    <h3 class="rh">Top songs</h3>
    <ol class="rsongs">${[0,1,2].map(i => { const rid = S.rot.s[i], s = S.songs[rid]; return s
      ? `<li><a href="#release/${s.rg}">${cover(s.rg, s.rgt)}<span><b>${esc(s.t)}</b><small>${esc(s.an)}</small></span></a></li>`
      : '<li class="ph">Empty</li>'; }).join('')}</ol>
    <details class="edit" id="rotedit"><summary>Change rotation</summary>
      <div class="inline">${[0,1,2].map(i => sel('rota' + i, S.rot.a[i] || '', artOpts.map(aid => [aid, S.artists[aid].name]))).join('')}</div>
      <div class="inline" style="margin-top:8px">${[0,1,2].map(i => sel('rots' + i, S.rot.s[i] || '', S.fav.s.filter(rid => S.songs[rid]).map(rid => [rid, `${S.songs[rid].t} — ${S.songs[rid].an}`]))).join('')}</div>
      <p class="hint">Artists come from ones you've visited. Songs come from your favourites: heart a track on any album page to add it here.</p>
    </details>
</details>`}
  </div></section>
  <section class="band rule"><div class="wrap">
    <h2>Discography progress</h2>
    ${arts.length ? `<ul class="prog">${arts.map(aid => { const a = S.artists[aid], p = pct(aid); return `<li>
      <a href="#artist/${aid}">${esc(a.name)}${p === 100 ? '<span class="stamp">Complete</span>' : ''}<small>${done(aid)} of ${idsOf(aid).length}</small></a>
      ${seg(aid)}<span class="pct${p === 100 ? ' done' : ''}">${p}%</span></li>`; }).join('')}</ul>` : '<div class="empty" style="margin-top:16px">No artists started yet.</div>'}
  </div></section>
  <section class="band rule"><div class="wrap">
    <h2>Favourites</h2>
    <div class="favs">
      <div><h3>Artists</h3>${S.fav.a.filter(aid => S.artists[aid]).map(aid => `<a class="frow" href="#artist/${aid}">${avatar(S.artists[aid].pic, S.artists[aid].name)}<span><b>${esc(S.artists[aid].name)}</b><small>${pct(aid)}% complete</small></span></a>`).join('') || '<p class="mute">None yet. Tap the heart on an artist.</p>'}</div>
      <div><h3>Albums &amp; releases</h3><div class="fgrid">${S.fav.r.map(id => `<a href="#release/${id}">${cover(id, info(id)?.t)}<div style="margin-top:4px">${esc(info(id)?.t || '')}</div></a>`).join('')}</div>${S.fav.r.length ? '' : '<p class="mute">None yet. Tap the heart on a release.</p>'}</div>
      <div><h3>Songs</h3>${S.fav.s.filter(rid => S.songs[rid]).map(rid => { const s = S.songs[rid]; return `<a class="frow" href="#release/${s.rg}">${cover(s.rg, s.rgt)}<span><b>${esc(s.t)}</b><small>${esc(s.an)} · ${esc(s.rgt)}</small></span></a>`; }).join('') || '<p class="mute">None yet. Tap the heart next to a track.</p>'}</div>
    </div>
  </div></section>
  <section class="band rule"><div class="wrap">
    <h2>Reviews</h2>
    ${revs.length ? `<div class="revs">${revs.map(v => { const m = S.meta[v.id]; return `<div class="rev"><a href="#release/${v.id}" aria-label="${esc(m.t)}">${cover(v.id, m.t)}</a><div><a href="#release/${v.id}">${esc(m.t)}</a> <span class="mute">${esc(m.an)} · ${longDate(v.d)}</span><div>${mini(v.r)}</div><p>${esc(v.t)}</p></div></div>`; }).join('')}</div>` : '<div class="empty" style="margin-top:16px">No reviews yet.</div>'}
  </div></section>
  ${account}`;
}


/* ================= accounts ================= */
const AUTH_VIEWS = ['signin', 'signup', 'forgot', 'reset', 'verify', 'check'];
const GOOGLE_G = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#EA4335" d="M12 10.2v3.9h5.5c-.2 1.3-1.6 3.9-5.5 3.9-3.3 0-6-2.7-6-6.1s2.7-6.1 6-6.1c1.9 0 3.1.8 3.8 1.5l2.6-2.5C16.8 3.3 14.6 2.3 12 2.3 6.7 2.3 2.4 6.6 2.4 12s4.3 9.7 9.6 9.7c5.5 0 9.2-3.9 9.2-9.4 0-.6-.1-1.1-.2-1.6H12z"/></svg>';
const NOTES = {
  expired: 'You were signed out. Sign in again to carry on.',
  out: 'You\'re signed out.',
  deleted: 'Your account and everything in it has been deleted.',
  'google-off': 'Google sign-in isn\'t set up on this server yet.',
  'google-cancelled': 'Google sign-in was cancelled.',
  'google-error': 'Google sign-in didn\'t work. Please try again, or use your email.',
};
let pendingEmail = '';

const field = (id, label, type, ac, extra = '') => `<label class="l" for="${id}">${label}</label><input id="${id}" name="${id}" type="${type}" autocomplete="${ac}" required ${extra}>`;
const googleBtn = () => ME?.google ? `<a class="btn gbtn" href="/auth/google/start">${GOOGLE_G} Continue with Google</a><div class="or"><span>or</span></div>` : '';
const authShell = (title, lede, body) => `<section class="band auth"><div class="wrap"><div class="authbox">
  <a class="logo" href="#signin" aria-label="Sleeve"><i></i>Sleeve</a>
  <h1>${title}</h1>${lede ? `<p class="lede">${lede}</p>` : ''}
  <p class="aerr" id="aerr" role="alert" hidden></p>${body}</div></div></section>`;
const mailNote = () => ME?.mail ? '' : '<p class="hint">Email sending isn\'t set up on this computer yet, so the link appears in the Terminal window running Sleeve (it\'s also saved in <code>data/outbox</code>).</p>';

function vAuth(v, a) {
  if (v === 'signup') return authShell('Create your account', 'Log what you listen to and work through every discography.', `${googleBtn()}
    <form data-auth="signup" novalidate>${field('em', 'Email', 'email', 'email', 'inputmode="email" maxlength="254"')}
    ${field('pw', 'Password', 'password', 'new-password', 'minlength="10" maxlength="256" aria-describedby="pwh"')}
    <p class="hint" id="pwh">At least 10 characters. A few random words works well.</p>
    <button class="btn dark wide" type="submit">Create account</button></form>
    <p class="alt">Already have an account? <a href="#signin">Sign in</a></p>`);
  if (v === 'check') return authShell('Check your email', `We've sent a confirmation link to <b>${esc(pendingEmail || 'your email')}</b>. It works once and expires in 24 hours.`, `${mailNote()}
    <button class="btn wide" data-act="resend" type="button" ${pendingEmail ? '' : 'disabled'}>Send the link again</button>
    <p class="alt"><a href="#signin">Back to sign in</a></p>`);
  if (v === 'forgot') return authShell('Reset your password', 'Enter your email and we\'ll send you a link to choose a new password.', `
    <form data-auth="forgot" novalidate>${field('em', 'Email', 'email', 'email', 'inputmode="email" maxlength="254"')}
    <button class="btn dark wide" type="submit">Send reset link</button></form>
    <p class="alt"><a href="#signin">Back to sign in</a></p>`);
  if (v === 'reset') return authShell('Choose a new password', 'This signs you out on every other device.', `
    <form data-auth="reset" data-token="${esc(a || '')}" novalidate>${field('pw', 'New password', 'password', 'new-password', 'minlength="10" maxlength="256" aria-describedby="pwh"')}
    <p class="hint" id="pwh">At least 10 characters.</p>${field('pw2', 'Type it again', 'password', 'new-password', 'maxlength="256"')}
    <button class="btn dark wide" type="submit">Save password and sign in</button></form>`);
  if (v === 'verify') return authShell('Confirm your email', 'Enter the password you chose when you signed up. This proves the link is yours.', `
    <form data-auth="verify" data-token="${esc(a || '')}" novalidate>${field('pw', 'Password', 'password', 'current-password', 'maxlength="256"')}
    <label class="remember"><input type="checkbox" id="rem" checked> Remember me</label>
    <button class="btn dark wide" type="submit">Confirm and sign in</button></form>
    <p class="alt">Link not working? <a href="#signup">Sign up again</a></p>`);
  const note = NOTES[a];
  return authShell('Sign in', note ? esc(note) : 'Welcome back.', `${googleBtn()}
    <form data-auth="signin" novalidate>${field('em', 'Email', 'email', 'username', 'inputmode="email" maxlength="254"')}
    ${field('pw', 'Password', 'password', 'current-password', 'maxlength="256"')}
    <div class="remrow"><label class="remember"><input type="checkbox" id="rem" checked> Remember me</label><a href="#forgot">Forgot your password?</a></div>
    <button class="btn dark wide" type="submit">Sign in</button></form>
    <p class="alt">New to Sleeve? <a href="#signup">Create an account</a></p>`);
}
function focusAuth() { const f = document.querySelector('.authbox input'); if (f && matchMedia('(pointer:fine)').matches) f.focus(); }
function authError(msg) { const el = $('aerr'); if (el) { el.textContent = msg; el.hidden = !msg; } }

async function signedIn(msg) {
  history.replaceState(null, '', '#home');  // drop any one-time link from the address bar and history
  lastHash = null;
  await boot();
  if (msg) toast(msg, false);
}

document.addEventListener('submit', async e => {
  const f = e.target.closest('form[data-auth]');
  if (!f) return;
  e.preventDefault(); e.stopImmediatePropagation();
  const kind = f.dataset.auth, val = id => f.querySelector('#' + id)?.value || '';
  const btn = f.querySelector('button[type=submit]');
  authError('');
  if (['signin', 'signup', 'forgot'].includes(kind) && !/^\S+@\S+\.\S+$/.test(val('em').trim())) return authError('Enter a valid email address.');
  if (kind === 'signup' && val('pw').length < 10) return authError('Use at least 10 characters for your password.');
  if (kind === 'reset' && val('pw') !== val('pw2')) return authError('The two passwords don\'t match.');
  btn.disabled = true;
  try {
    if (kind === 'signin') { await api('auth/login', {email:val('em'), password:val('pw'), remember:f.querySelector('#rem').checked}); await signedIn(); }
    else if (kind === 'signup') { pendingEmail = val('em').trim(); await api('auth/signup', {email:pendingEmail, password:val('pw')}); location.hash = 'check'; }
    else if (kind === 'forgot') { await api('auth/forgot', {email:val('em')}); $('app').innerHTML = authShell('Check your email', `If there's a Sleeve account for <b>${esc(val('em'))}</b>, we've sent it a reset link. It works once and expires in 1 hour.`, mailNote() + '<p class="alt"><a href="#signin">Back to sign in</a></p>'); }
    else if (kind === 'verify') { await api('auth/verify', {token:f.dataset.token, password:val('pw'), remember:f.querySelector('#rem').checked}); await signedIn('Email confirmed. Welcome to Sleeve.'); }
    else if (kind === 'reset') { await api('auth/reset', {token:f.dataset.token, password:val('pw')}); await signedIn('Password changed. You\'re signed in.'); }
  } catch (err) {
    if (err.body?.unverified) { pendingEmail = val('em').trim(); location.hash = 'check'; return; }
    authError(err.message);
    if (kind === 'signin' || kind === 'verify') { const p = f.querySelector('#pw'); p.value = ''; p.focus(); }
  } finally { if (btn.isConnected) btn.disabled = false; }
}, true);

/* ================= Rotation, from ListenBrainz ================= */
const NOTE_PROFILE = {};
const getRotation = (refresh = false) => { if (refresh) delete memo.rot; return cached('rot', () => api('rotation' + (refresh ? '?refresh=1' : ''))); };
const plays = n => n ? `${n} play${n === 1 ? '' : 's'} this week` : '';
const LB_MARK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#353070" d="M11.4 1.5 2.7 6.4v11.2l8.7 4.9z"/><path fill="#eb743b" d="m12.6 1.5 8.7 4.9v11.2l-8.7 4.9z"/></svg>';
const LB_USER = u => `https://listenbrainz.org/user/${encodeURIComponent(u)}/`;

function vRotation(rot, err) {
  if (rot?.connected) {
    seen(rot.songs.filter(x => x.rg), 'song');
    const when = new Date(rot.at * 1000).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
    const empty = !rot.artists.length && !rot.songs.length;
    return `<div class="head2"><h2>Rotation</h2><span class="src">${LB_MARK} Your last 7 days · <a href="${LB_USER(rot.user)}" target="_blank" rel="noopener noreferrer">${esc(rot.user)}</a> · updated ${when} <button class="linkbtn" data-act="rotrefresh" type="button">Refresh</button></span></div>
    ${empty ? `<div class="empty">Nothing played in the last 7 days yet. Check Spotify is connected in your <a href="https://listenbrainz.org/settings/music-services/details/" target="_blank" rel="noopener noreferrer">ListenBrainz settings</a>, play something, and it'll show up here within a few minutes.</div>` : `
    <h3 class="rh">Top artists</h3>
    <div class="rots">${[0,1,2].map(i => { const a = rot.artists[i]; if (!a) return '<div class="rot"><div class="rph">—</div></div>';
      const inner = `${a.pic ? `<img class="rart${LOADED.has(a.pic) ? ' ld' : ''}" src="${esc(a.pic)}" alt="">` : initial(a.name, 'rart')}<b>${esc(a.name)}</b><small>${plays(a.plays)}</small>`;
      return a.id ? `<a class="rot" href="#artist/${esc(a.id)}">${inner}</a>` : `<div class="rot">${inner}</div>`; }).join('')}</div>
    <h3 class="rh">Top songs</h3>
    <ol class="rsongs">${[0,1,2].map(i => { const t = rot.songs[i]; if (!t) return '<li class="ph">—</li>';
      const inner = `${t.rg ? cover(t.rg, t.rgt) : placeholder(t.t)}<span><b>${esc(t.t)}</b><small>${esc(t.an)}${t.plays ? ' · ' + plays(t.plays) : ''}</small></span>`;
      return `<li>${t.rg ? `<a href="#release/${esc(t.rg)}">${inner}</a>` : `<div class="srow">${inner}</div>`}</li>`; }).join('')}</ol>`}`;
  }
  if (err) return `<div class="head2"><h2>Rotation</h2></div><div class="err">${esc(err)} <button class="btn" data-act="rotrefresh">Try again</button></div>`;
  return `<div class="head2"><h2>Rotation</h2></div>
    <div class="connect">
      <div class="cmark">${LB_MARK}</div>
      <div><h3>Let your listening fill your Rotation</h3>
      <p>Connect ListenBrainz and your Rotation updates itself with your top artists and songs from the last 7 days. It's free, and works with Spotify and most other music apps.</p>
      <form data-lb novalidate class="lbform">
        <label class="l" for="lbuser">Your ListenBrainz username</label>
        <div class="lbrow"><input id="lbuser" name="lbuser" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="100" required><button class="btn dark" type="submit">Connect</button></div>
        <p class="aerr" role="alert" hidden></p>
      </form>
      <p class="hint">New to ListenBrainz? <a href="https://listenbrainz.org/login/" target="_blank" rel="noopener noreferrer">Create a free account</a>, then in its settings go to <b>Connect services</b> and connect Spotify so your plays are counted.</p></div>
    </div>`;
}
document.addEventListener('submit', async e => {
  const f = e.target.closest('form[data-lb]');
  if (!f) return;
  e.preventDefault(); e.stopImmediatePropagation();
  const err = f.querySelector('.aerr'), btn = f.querySelector('button[type=submit]');
  err.hidden = true; btn.disabled = true; btn.textContent = 'Connecting…';
  try {
    const r = await api('listenbrainz/connect', {username: f.querySelector('#lbuser').value});
    ME = await api('me'); delete memo.rot; render(true); toast(`Connected to ListenBrainz as ${r.username}.`, false);
  } catch (x) { err.textContent = x.message; err.hidden = false; if (btn.isConnected) { btn.disabled = false; btn.textContent = 'Connect'; } }
}, true);

/* account settings on the profile page */
function vAccount() {
  const u = ME.user;
  return `<section class="band rule"><div class="wrap account">
    <h2>Account</h2>
    <p>Signed in as <b>${esc(u.email)}</b>${u.google ? ' · linked to Google' : ''}</p>
    ${u.listenbrainz ? `<p>ListenBrainz: connected as <b>${esc(u.listenbrainz)}</b> <button class="linkbtn" data-act="lb-off" type="button">Disconnect</button></p>` : ''}
    <div class="actions"><button class="btn" data-act="signout">Sign out</button><button class="btn" data-act="signout-all">Sign out everywhere</button></div>
    <details><summary>${u.password ? 'Change password' : 'Add a password'}</summary>
      <form data-acct="password" novalidate>${u.password ? field('cur', 'Current password', 'password', 'current-password', 'maxlength="256"') : ''}
      ${field('npw', 'New password', 'password', 'new-password', 'minlength="10" maxlength="256"')}
      <p class="hint">At least 10 characters. Other devices will be signed out.</p>
      <button class="btn dark" type="submit">Save password</button><p class="aerr" role="alert" hidden></p></form></details>
    <details><summary>Delete account</summary>
      <form data-acct="delete" novalidate><p>This permanently deletes your account, logs, reviews and lists. It can't be undone.</p>
      ${u.password ? field('dpw', 'Enter your password to confirm', 'password', 'current-password', 'maxlength="256"') : field('dem', 'Type your email to confirm', 'email', 'off', 'maxlength="254"')}
      <button class="btn danger" type="submit">Delete my account</button><p class="aerr" role="alert" hidden></p></form></details>
  </div></section>`;
}
document.addEventListener('submit', async e => {
  const f = e.target.closest('form[data-acct]');
  if (!f) return;
  e.preventDefault(); e.stopImmediatePropagation();
  const val = id => f.querySelector('#' + id)?.value || '', err = f.querySelector('.aerr'), btn = f.querySelector('button[type=submit]');
  err.hidden = true; btn.disabled = true;
  try {
    if (f.dataset.acct === 'password') {
      await api('auth/password', {current:val('cur'), password:val('npw')});
      ME = await api('me'); f.reset(); f.closest('details').open = false; toast('Password saved. Other devices have been signed out.', false);
    } else {
      await api('auth/delete', {password:val('dpw'), email:val('dem')});
      ME = await api('me'); S = blank(); location.hash = 'signin/deleted';
    }
  } catch (x) { err.textContent = x.message; err.hidden = false; }
  finally { if (btn.isConnected) btn.disabled = false; }
}, true);
async function signOut(all) {
  try { await api(all ? 'auth/logout-all' : 'auth/logout', {}); } catch {}
  clearTimeout(saveTimer); ME = await api('me').catch(() => ({user:null})); S = blank();
  for (const k in memo) delete memo[k];
  for (const k in DRAFTS) delete DRAFTS[k];
  location.hash = 'signin/out';
}
async function resend() {
  await api('auth/resend', {email:pendingEmail}).catch(() => {});
  toast('If that account still needs confirming, a new link is on its way.', false);
}

/* ================= router ================= */
async function render(keep) {
  const tok = ++navTok, h = location.hash.slice(1) || 'home', [v, a, ...rest] = h.split('/');
  const b = decodeURIComponent(rest.join('/'));
  const navOf = {artist:'home', home:'home', diary:'diary', lists:'lists', list:'lists', following:'following', profile:'profile'};
  document.querySelectorAll('[data-nav]').forEach(x => x.dataset.nav === navOf[v] ? x.setAttribute('aria-current', 'page') : x.removeAttribute('aria-current'));
  if (h !== lastHash && !keep) flt = v === 'artist' && lastHash?.startsWith('artist/' + a) ? flt : 'All';
  document.body.classList.toggle('signed-out', !ME?.user);
  if (!ME?.user) { $('app').innerHTML = vAuth(v, a); lastHash = h; scrollTo(0, 0); focusAuth(); return; }
  if (AUTH_VIEWS.includes(v) && v !== 'verify') { location.replace('#home'); return; }
  let html;
  try {
    if (v === 'artist' && a) html = await vArtist(a, tok);
    else if (v === 'release' && a) html = await vRelease(a, tok);
    else if (v === 'search') html = await vSearch(a, b, tok);
    else if (v === 'diary') html = vDiary();
    else if (v === 'lists') html = vLists();
    else if (v === 'list' && S.lists.find(l => l.id === a)) html = vList(S.lists.find(l => l.id === a));
    else if (v === 'following') html = vFollowing();
    else if (v === 'profile') html = await vProfile(a);
    else html = vHome();
  } catch (e) { html = errorView(e.message); }
  if (tok !== navTok) return;  // the user moved on while we were loading
  const y = scrollY;
  $('app').innerHTML = html;
  if (h !== lastHash) { if (lastHash !== null) { stopPreview(); Object.assign(LSEARCH, {q:'', albums:[], songs:[], err:''}); } lastHash = h; if (!keep) scrollTo(0, forward ? 0 : SCROLL[h] || 0); forward = false; } else scrollTo(0, y);
}
const SCROLL = {};
let forward = false;
document.addEventListener('click', e => { if (e.target.closest('a[href^="#"]')) forward = true; }, true);
addEventListener('hashchange', e => { SCROLL[new URL(e.oldURL).hash.slice(1) || 'home'] = scrollY; trackDepth(); render(false); });

/* Start loading an artist or album as soon as you point at a link to it. */
function prefetch(href) {
  const m = /^#(artist|release)\/(\d+)$/.exec(href || '');
  if (m) (m[1] === 'artist' ? getArtist : getRelease)(m[2]).catch(() => {});
}
for (const ev of ['pointerover', 'focusin', 'touchstart']) document.addEventListener(ev, e => prefetch(e.target.closest?.('a[href^="#"]')?.getAttribute('href')), {passive:true});

/* Genre costs an extra Deezer request, so it's filled in after the page appears. */
function loadGenre(id, tok) {
  cached('g:' + id, () => api(`artist/${id}/genre`)).then(({genre}) => {
    if (!genre || !S.artists[id]) return;
    S.artists[id].genre = genre; persist();
    const el = $('ameta'); if (el && tok === navTok) el.textContent = [genre, ...el.textContent.split(' · ').filter(Boolean)].join(' · ');
  }).catch(() => {});
}

/* ================= events ================= */
document.addEventListener('click', e => {
  const b = e.target.closest('[data-act]'); if (!b || b.disabled) return;
  const {act, id} = b.dataset, i = +b.dataset.i, title = () => info(id)?.t || 'release';
  if (act === 'play') { togglePlay(b.dataset.rid, b.dataset.t); return; }
  if (act === 'retry') render(true);
  if (act === 'back') { if (inAppHistory > 0) history.back(); else location.hash = b.dataset.fb || 'home'; return; }
  if (act === 'signout') return signOut(false);
  if (act === 'rotrefresh') { getRotation(true).catch(() => {}).finally(() => render(true)); return; }
  if (act === 'lb-off') { api('listenbrainz/disconnect', {}).then(async () => { ME = await api('me'); delete memo.rot; render(true); toast('ListenBrainz disconnected.', false); }).catch(e => toast(e.message, false)); return; }
  if (act === 'signout-all') return signOut(true);
  if (act === 'resend') return resend();
  if (act === 'flt') { flt = b.dataset.v; render(true); }
  if (act === 'log') { const on = !isOn(id); commit(on ? `Logged ${title()}` : `Removed ${title()} from your log`, () => setLogged(id, on)); }
  if (act === 'track') { let m = ''; commit(null, () => { m = toggleTrack(id, b.dataset.rid); }); if (m) toast(m); }
  if (act === 'fav') {
    const {k, v} = b.dataset, on = !isFav(k, v);
    let label = k === 'a' ? S.artists[v]?.name : k === 'r' ? info(v)?.t : null;
    commit(null, () => {
      if (k === 'r') remember(v);
      if (k === 's') { const rg = location.hash.split('/')[1], r = KNOWN[rg], t = r?.tracks.find(x => x.rid === v); if (t) { S.songs[v] = {t:t.t, rg, rgt:r.t, c:r.c, an:r.an}; label = t.t; } }
      S.fav[k] = on ? [...S.fav[k], v] : S.fav[k].filter(x => x !== v);
      if (!on && k === 's') S.rot.s = S.rot.s.filter(x => x !== v);
    });
    toast(on ? `${label || 'Item'} added to favourites` : `${label || 'Item'} removed from favourites`);
  }
  if (act === 'addto') {
    if ($('addl').value === '__new') {
      const name = $('newl').value.trim();
      if (!name) { $('newl').hidden = false; $('newl').focus(); return toast('Give your new list a name first', false); }
      commit(`Created ${name} and added ${title()}`, () => { remember(id); S.lists.push({id:'l' + Date.now().toString(36), name, desc:'', items:[id]}); });
      return;
    }
    const l = S.lists.find(x => x.id === $('addl').value); if (!l) return;
    if (l.items.includes(id)) return toast('Already in that list', false);
    commit(`Added to ${l.name}`, () => { remember(id); l.items.push(id); });
  }
  if (act === 'revsave') {
    const text = (DRAFTS[id] || '').trim(); if (!text) return;
    commit('Review saved', () => {
      remember(id);
      const cur = S.log[id] || {r:0};
      if (!cur.l) S.log[id] = {...cur, l:1, at:Date.now(), d:today()};
      S.reviews.push({k:'v' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6), id, t:text, r:S.log[id].r || 0, d:today(), at:Date.now()});
      delete DRAFTS[id];
    });
  }
  if (act === 'revdel') { const k = b.dataset.k; commit('Review deleted', () => { S.reviews = S.reviews.filter(v => v.k !== k); }); }
  if (act === 'ladd') {
    const l = S.lists.find(x => x.id === $('lsearch')?.dataset.id), key = b.dataset.key; if (!l) return;
    if (key.startsWith('r:')) {
      const rid = key.slice(2), r = LSEARCH.albums.find(x => x.id === rid);
      if (!l.items.includes(rid)) commit(`Added ${r?.t || 'release'}`, () => { remember(rid); l.items.push(rid); });
    } else {
      const tid = key.slice(2), r = LSEARCH.songs.find(x => x.rid === tid); if (!r) return;
      if (!l.items.includes(key)) commit(`Added ${r.t}`, () => { S.songs[tid] = {...S.songs[tid], t:r.t, an:r.an, rg:r.rg, rgt:r.rgt, c:r.c, aid:r.aid}; l.items.push(key); });
    }
  }
  if (act === 'rm') { const l = S.lists.find(x => x.id === id); commit(`Removed ${itemInfo(l.items[i]).t}`, () => l.items.splice(i, 1)); }
  if (act === 'dellist') { const l = S.lists.find(x => x.id === id); commit(`Deleted ${l.name}`, () => { S.lists = S.lists.filter(x => x !== l); }); location.hash = 'lists'; }
  if (act === 'copy') { const t = shareText(S.lists.find(x => x.id === id));
    (navigator.clipboard?.writeText(t) || Promise.reject()).then(() => { b.textContent = 'Copied'; }, () => { const r = document.createRange(); r.selectNodeContents($('sharebox')); getSelection().removeAllRanges(); getSelection().addRange(r); b.textContent = 'Press Cmd+C to copy'; }); }
});

/* stars: click position or arrow keys */
function setStars(el, v) {
  const id = el.dataset.stars; v = Math.max(0, Math.min(10, v));
  commit(v ? `Rated ${info(id)?.t} ${v/2} stars` : 'Rating cleared', () => rate(id, v));
  setTimeout(() => document.querySelector('[data-stars]')?.focus());
}
document.addEventListener('click', e => { const el = e.target.closest('[data-stars]'); if (!el) return;
  const box = el.getBoundingClientRect(), v = Math.max(1, Math.ceil((e.clientX - box.left) / box.width * 10));
  setStars(el, v === (S.log[el.dataset.stars]?.r || 0) ? 0 : v); });
document.addEventListener('keydown', e => { const el = e.target.closest?.('[data-stars]'); if (!el) return;
  const cur = S.log[el.dataset.stars]?.r || 0;
  if (e.key === 'ArrowRight' || e.key === 'ArrowUp') { e.preventDefault(); setStars(el, cur + 1); }
  if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') { e.preventDefault(); setStars(el, cur - 1); }
  if (e.key === '0' || e.key === 'Backspace') { e.preventDefault(); setStars(el, 0); } });

/* typing saves as you go, without re-rendering */
document.addEventListener('input', e => {
  const t = e.target;
  if (t.id === 'pname' || t.id === 'pbio') { S[t.id === 'pname' ? 'name' : 'bio'] = t.value.slice(0, 120); persist(); }
  if (t.id === 'lsearch') { listSearch(t.value); return; }
  if (t.id === 'rev') { const id = t.dataset.id; if (t.value.trim()) DRAFTS[id] = t.value; else delete DRAFTS[id];
    $('saved').textContent = t.value.trim() ? 'Draft, not saved yet' : ''; $('revsave').disabled = !t.value.trim(); }
});
document.addEventListener('change', e => {
  const t = e.target;
  if (t.id === 'addl') { $('newl').hidden = t.value !== '__new'; if (!$('newl').hidden) $('newl').focus(); }
  if (t.id === 'scope') commit(t.checked ? 'Now counting every release' : 'Now counting albums and EPs', () => { S.count = t.checked ? 'all' : 'core'; });
  if (t.id === 'dt' && t.value) commit('Date updated', () => { remember(t.dataset.id); S.log[t.dataset.id] = {...(S.log[t.dataset.id] || {r:0}), l:1, at:stamp(t.dataset.id), d:t.value}; });
  if (/^rot[as][0-2]$/.test(t.id)) {
    const k = t.id[3], vals = [0,1,2].map(i => $('rot' + k + i).value).filter(Boolean);
    commit('Rotation updated', () => { S.rot[k] = [...new Set(vals)]; });
    setTimeout(() => $('rotedit')?.setAttribute('open', ''));
  }
});
document.addEventListener('submit', e => {
  if (e.target.id === 'nl') {
    e.preventDefault(); const name = $('ln').value.trim(); if (!name) return;
    const l = {id:'l' + Date.now().toString(36), name, desc:$('ld').value.trim(), items:[]};
    commit(`Created ${name}`, () => S.lists.push(l)); location.hash = 'list/' + l.id;
  }
});

/* ================= search box ================= */
const q = $('q'), res = $('res');
let st, hi = -1;
function showRes(html) { res.innerHTML = html; res.classList.add('on'); hi = -1; }
q.addEventListener('input', () => {
  clearTimeout(st); const s = q.value.trim();
  if (s.length < 2) { res.classList.remove('on'); return; }
  st = setTimeout(async () => {
    showRes('<p class="mute">Searching…</p>');
    const slow = setTimeout(() => { if (q.value.trim() === s && !res.querySelector('a')) showRes('<p class="mute">Still searching…</p>'); }, 5000);
    try {
      const rows = (await search(s, 'artist')).slice(0, 5);
      if (q.value.trim() !== s) return;
      if (rows[0]) prefetch('#artist/' + rows[0].id);
      showRes(rows.map(r => `<a href="#artist/${r.id}">${avatar(r.pic, r.name)}<span><b>${esc(r.name)}</b><small>Artist${r.fans ? ' · ' + fans(r.fans) : ''}</small></span></a>`).join('')
        + `<a class="more" href="#search/album/${encodeURIComponent(s)}">Albums and songs matching "${esc(s)}"</a>`);
    } catch (err) { if (q.value.trim() === s) showRes(`<p class="mute">${esc(err.message)}</p>`); }
    finally { clearTimeout(slow); }
  }, 450);
});
$('sform').addEventListener('submit', e => {
  e.preventDefault(); const as = res.querySelectorAll('a');
  if (hi >= 0 && as[hi]) location.hash = as[hi].getAttribute('href');
  else if (q.value.trim()) location.hash = 'search/artist/' + encodeURIComponent(q.value.trim());
  closeSearch();
});
q.addEventListener('keydown', e => {
  const as = res.querySelectorAll('a');
  if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && as.length) { e.preventDefault(); hi = (hi + (e.key === 'ArrowDown' ? 1 : -1) + as.length) % as.length; as.forEach((a, i) => a.classList.toggle('hl', i === hi)); }
  if (e.key === 'Escape') closeSearch();
});
function closeSearch() { clearTimeout(st); q.value = ''; res.classList.remove('on'); q.blur(); }
res.addEventListener('click', e => { if (e.target.closest('a')) setTimeout(closeSearch); });
document.addEventListener('click', e => { if (!e.target.closest('.search')) res.classList.remove('on'); });

/* logo spins like a record when clicked */
document.querySelector('.logo').addEventListener('click', e => { const l = e.currentTarget; l.classList.remove('spin'); void l.offsetWidth; l.classList.add('spin'); });

/* label stacked table cells on phones */
new MutationObserver(() => { for (const c of document.querySelectorAll('.stack td:not([data-l])')) { let i = 0, p = c; while ((p = p.previousElementSibling)) i += p.colSpan; c.dataset.l = c.closest('table').rows[0].cells[i]?.textContent || ''; } }).observe(document, {childList:true, subtree:true});

/* ================= boot ================= */
async function boot() {
  trackDepth();
  try { ME = await api('me'); } catch (e) { $('app').innerHTML = errorView(e.message); return; }
  S = blank();
  if (ME.user) {
    try { const d = await api('state'); if (d && d.v === 3) S = upgrade(d); }
    catch (e) { toast("Couldn't load your saved data: " + e.message, false); }
  }
  const [v] = (location.hash.slice(1) || 'home').split('/');
  render(false);
}
boot();
}
