// 統計ページ。曲名などは他人が付けた文字列なので、DOM には textContent でだけ入れる。
'use strict';

const KINDS = [['all', '全期間'], ['year', '年'], ['season', '季節'], ['month', '月'], ['week', '週'], ['day', '日']];
const WEEKDAYS = '月火水木金土日';
const SHORT_LIST = 10;

const $ = (id) => document.getElementById(id);
const view = { kind: 'month', key: '' };
let periods = {};
let report = null;
const expanded = { tracks: false, artists: false };
let requestNumber = 0;

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === 'text') node.textContent = value;
    else if (name === 'class') node.className = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter(Boolean));
  return node;
}

function duration(seconds) {
  const total = Math.round(seconds);
  if (total < 60) return `${total}秒`;
  const minutes = Math.round(total / 60);
  if (minutes < 60) return `${minutes}分`;
  const rest = minutes % 60;
  return `${Math.floor(minutes / 60).toLocaleString('ja-JP')}時間${rest ? `${rest}分` : ''}`;
}

const count = (n) => n.toLocaleString('ja-JP');

async function getJson(url) {
  const res = await fetch(url, { cache: 'no-store' });
  if (!res.ok || !(res.headers.get('content-type') || '').includes('json')) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function artwork(cover, label, className = 'art') {
  if (cover) return el('img', { class: className, src: cover, alt: '', loading: 'lazy' });
  return el('div', { class: className, 'aria-hidden': 'true', text: Array.from(label || '♪')[0] });
}

// ---- 吹き出し ----
const tip = $('tip');
function bindTip(node, value, label) {
  node.setAttribute('tabindex', '0');
  node.setAttribute('aria-label', `${label} ${value}`);
  const show = (x, y) => {
    tip.replaceChildren(el('strong', { text: value }), el('span', { text: label }));
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = `${Math.max(8, Math.min(window.innerWidth - box.width - 8, x - box.width / 2))}px`;
    tip.style.top = `${y - box.height - 10 < 8 ? y + 16 : y - box.height - 10}px`;
  };
  node.addEventListener('pointermove', (e) => show(e.clientX, e.clientY));
  node.addEventListener('pointerleave', () => { tip.hidden = true; });
  node.addEventListener('focus', () => { const r = node.getBoundingClientRect(); show(r.x + r.width / 2, r.y); });
  node.addEventListener('blur', () => { tip.hidden = true; });
}
window.addEventListener('scroll', () => { tip.hidden = true; }, { passive: true });

// ---- 各部分 ----
// 目盛りの最大値は、読みやすい時間にする
function niceMax(seconds) {
  const steps = [60, 120, 240, 600, 1200, 2400, 3600, 7200, 14400, 21600, 36000, 72000, 144000, 216000, 360000, 720000];
  return steps.find((s) => s >= seconds) || Math.ceil(seconds / 360000) * 360000;
}

function drawTimeline(timeline) {
  const box = $('timeline');
  const { buckets } = timeline;
  const max = niceMax(Math.max(1, ...buckets.map((b) => b.seconds)));
  const nodes = [1, 0.5].map((f) => {
    const line = el('div', { class: 'gridline' }, el('span', { text: duration(max * f) }));
    line.style.bottom = `${f * 100}%`;
    return line;
  });
  const every = Math.max(1, Math.ceil(buckets.length / (window.innerWidth < 600 ? 7 : 16)));
  buckets.forEach((b, i) => {
    const bar = el('i');
    bar.style.height = b.seconds ? `max(2px, ${(b.seconds / max) * 100}%)` : '0';
    const column = el('div', { class: 'column' }, bar, i % every === 0 ? el('span', { text: b.label }) : null);
    bindTip(column, `${duration(b.seconds)} / ${count(b.plays)}回`, b.name);
    nodes.push(column);
  });
  box.replaceChildren(...nodes);
  const unit = { hour: '時間帯', day: '日', week: '週', month: '月', year: '年' }[timeline.unit];
  $('timeline-title').textContent = `${unit}ごとの再生時間`;
  const rows = buckets.map((b) => el('tr', {}, el('td', { text: b.name }), el('td', { text: duration(b.seconds) }), el('td', { text: count(b.plays) })));
  $('timeline-table').replaceChildren(el('table', {},
    el('thead', {}, el('tr', {}, el('th', { text: unit }), el('th', { text: '再生時間' }), el('th', { text: '回数' }))),
    el('tbody', {}, ...rows)));
}

function drawRanking(name) {
  const items = report[name];
  const top = items.length ? items[0].seconds || 1 : 1;
  const shown = expanded[name] ? items : items.slice(0, SHORT_LIST);
  $(name).replaceChildren(...shown.map((item, i) => {
    const sub = name === 'tracks'
      ? [item.artist, item.genre, item.sources.join('・')].filter(Boolean).join(' / ')
      : `${count(item.tracks)}曲`;
    const fill = el('i');
    fill.style.width = `${(item.seconds / top) * 100}%`;
    return el('li', {},
      el('span', { class: 'rank', text: String(i + 1) }),
      artwork(item.cover, item.name),
      el('div', { class: 'name' }, el('strong', { text: item.name, title: item.name }), el('span', { text: sub, title: sub }),
        el('div', { class: 'meter' }, fill)),
      el('div', { class: 'value', text: duration(item.seconds) }, el('span', { text: `${count(item.plays)}回` })));
  }));
  const more = document.querySelector(`.more[data-list="${name}"]`);
  more.hidden = items.length <= SHORT_LIST;
  more.textContent = expanded[name] ? '閉じる' : 'もっと見る';
}

function drawBars(id, items, total) {
  const top = items.length ? items[0].seconds || 1 : 1;
  $(id).replaceChildren(...items.slice(0, 12).map((item) => {
    const fill = el('i');
    fill.style.width = `${(item.seconds / top) * 100}%`;
    const share = total ? Math.round((item.seconds / total) * 100) : 0;
    const row = el('li', {},
      el('span', { class: 'label', text: item.name, title: item.name }),
      el('div', { class: 'track' }, fill),
      el('span', { class: 'value', text: `${share}%` }));
    bindTip(row, `${duration(item.seconds)} / ${count(item.plays)}回`, item.name);
    return row;
  }));
}

function drawAlbums(albums) {
  $('albums').replaceChildren(...albums.slice(0, 18).map((a) => {
    const item = el('li', {}, artwork(a.cover, a.name),
      el('strong', { text: a.name, title: a.name }), el('span', { text: `${a.artist} ・ ${duration(a.seconds)}` }));
    return item;
  }));
  if (!albums.length) $('albums').replaceChildren(el('li', { class: 'muted', text: 'アルバム名のある曲がありません。' }));
}

function drawHeatmap(heatmap) {
  const max = Math.max(1, ...heatmap.flat());
  const nodes = [el('b')];
  for (let h = 0; h < 24; h++) nodes.push(el('b', { text: h % 6 === 0 ? String(h) : '' }));
  heatmap.forEach((row, day) => {
    nodes.push(el('b', { text: WEEKDAYS[day] }));
    row.forEach((seconds, hour) => {
      const level = seconds ? Math.max(1, Math.ceil((seconds / max) * 5)) : 0;
      const cell = el('div', { class: `cell h${level}` });
      bindTip(cell, duration(seconds), `${WEEKDAYS[day]}曜 ${hour}時台`);
      nodes.push(cell);
    });
  });
  $('heatmap').replaceChildren(...nodes);
}

function drawHero() {
  const { period, totals, previous, records } = report;
  $('label').textContent = period.label;
  $('range').textContent = period.range;
  $('total').textContent = duration(totals.seconds);
  const delta = $('delta');
  delta.className = 'muted';
  if (previous && previous.seconds > 0) {
    const diff = totals.seconds - previous.seconds;
    const percent = Math.round((diff / previous.seconds) * 100);
    delta.textContent = `${previous.label}より ${diff >= 0 ? '▲' : '▼'} ${duration(Math.abs(diff))} (${percent >= 0 ? '+' : ''}${percent}%)${period.isCurrent ? ' ※この期間は途中です' : ''}`;
    if (diff > 0) delta.classList.add('up');
  } else {
    delta.textContent = '';
  }
  const tiles = [
    ['再生回数', totals.plays], ['曲', totals.tracks], ['アーティスト', totals.artists],
    ['ジャンル', totals.genres], ['聴いた日', totals.activeDays],
  ];
  if (period.kind !== 'all') tiles.push(['はじめての曲', totals.newTracks], ['はじめてのアーティスト', totals.newArtists]);
  $('tiles').replaceChildren(...tiles.map(([name, value]) => el('div', {}, el('dt', { text: name }), el('dd', { text: count(value) }))));
  const notes = [];
  if (records.busiestDay && period.kind !== 'day') notes.push(`いちばん聴いた日: ${records.busiestDay.date.replaceAll('-', '.')} (${duration(records.busiestDay.seconds)})`);
  if (records.longestStreak > 1) notes.push(`連続で聴いた日数: 最長 ${records.longestStreak}日`);
  $('records').textContent = notes.join(' ・ ');
}

function draw() {
  drawHero();
  const hasData = report.totals.seconds > 0;
  $('empty').hidden = hasData;
  $('content').hidden = !hasData;
  $('export').hidden = !hasData;
  if (!hasData) return;
  drawTimeline(report.timeline);
  drawRanking('tracks');
  drawRanking('artists');
  drawBars('genres', report.genres, report.totals.seconds);
  drawBars('sources', report.sources, report.totals.seconds);
  drawAlbums(report.albums);
  drawHeatmap(report.heatmap);
  window.NPExport.update(report);
}

// ---- 期間の選択 ----
function drawFilters() {
  $('kinds').replaceChildren(...KINDS.map(([kind, label]) => {
    const button = el('button', { type: 'button', 'aria-pressed': String(kind === view.kind), text: label });
    button.addEventListener('click', () => select(kind, ''));
    return button;
  }));
  const list = periods[view.kind] || [];
  $('picker').hidden = view.kind === 'all';
  if (view.kind === 'all') return;
  const options = list.map((p) => el('option', { value: p.key, text: p.label }));
  if (view.key && !list.some((p) => p.key === view.key)) options.push(el('option', { value: view.key, text: view.key }));
  $('period').replaceChildren(...options);
  $('period').value = view.key;
  const index = list.findIndex((p) => p.key === view.key);
  $('older').disabled = index < 0 || index >= list.length - 1;
  $('newer').disabled = index <= 0;
}

function select(kind, key) {
  view.kind = kind;
  view.key = kind === 'all' ? '' : key || (periods[kind] && periods[kind][0] ? periods[kind][0].key : '');
  expanded.tracks = false;
  expanded.artists = false;
  history.replaceState(null, '', `#${view.kind}${view.key ? `/${view.key}` : ''}`);
  drawFilters();
  load();
}

function fromHash() {
  const [kind, key] = location.hash.slice(1).split('/');
  return KINDS.some(([k]) => k === kind) ? { kind, key: key || '' } : null;
}

function step(offset) {
  const list = periods[view.kind] || [];
  const next = list[list.findIndex((p) => p.key === view.key) + offset];
  if (next) select(view.kind, next.key);
}

async function load() {
  const mine = ++requestNumber;
  $('content').classList.add('loading');
  try {
    const query = new URLSearchParams({ kind: view.kind, key: view.key, limit: '50' });
    const [data, recent] = await Promise.all([getJson(`/api/stats?${query}`), getJson('/api/recent?limit=15')]);
    if (mine !== requestNumber) return;
    report = data;
    $('error').hidden = true;
    draw();
    drawRecent(recent);
  } catch {
    if (mine !== requestNumber) return;
    $('error').textContent = '読み込めませんでした。ページを再読み込みしてください (ログインの期限が切れている場合があります)。';
    $('error').hidden = false;
  } finally {
    if (mine === requestNumber) $('content').classList.remove('loading');
  }
}

function drawRecent(items) {
  const time = new Intl.DateTimeFormat('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Tokyo' });
  $('recent').replaceChildren(...items.map((r) => el('li', {},
    artwork(r.cover, r.title),
    el('div', { class: 'name' }, el('strong', { text: r.title, title: r.title }), el('span', { text: [r.artist, r.source].filter(Boolean).join(' / ') })),
    el('div', { class: 'value', text: time.format(r.startedAt) }, el('span', { text: duration(r.seconds) })))));
  if (!items.length) $('recent').replaceChildren(el('li', { class: 'muted', text: 'まだ記録がありません。' }));
}

// ---- 画面の下の、再生中の曲と操作 ----
// 操作ボタンはいつも出す。使えるのは、ログインを確かめられて、操作を受け付ける PC があるときだけ。
// 使えないときは薄く表示して、押されたら理由を出す
const REMOTE_ERRORS = {
  'no agent': '操作を受け付けている PC がありません。',
  disabled: 'PC の Agent で、操作の受け付けがオフになっています。',
  no_session: '操作できるアプリが、PC で見つかりません。',
  no_audio: '再生中のアプリの音量が見つかりません。',
  rejected: 'アプリが、この操作を受け付けませんでした。',
  busy: '操作が続いています。少し待ってください。',
  timeout: 'PC から返事がありません。',
};
let playback = null; // 直近の再生状態と、受け取った時刻
let remote = null; // 操作できるかどうかの、サーバの返事
let statusTimer = null;

function clock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const rest = String(total % 60).padStart(2, '0');
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${rest}` : `${minutes}:${rest}`;
}

const canControl = () => !!remote && remote.available === true;

function blockedReason() {
  if (!remote) return '状態を確認できません。ページを再読み込みしてください。';
  if (!remote.allowed) return 'ログインを確認できないため、このページからは操作できません。';
  return 'PC の Agent で「サーバや Web からの操作を受け付ける」をオンにすると使えます。';
}

const isActive = (s) => !!s && s.state !== 2 && !!(s.title || s.artist);

// 再生中は、受け取ってからの時間を足して、進み具合を動かす
function drawProgress() {
  const s = playback;
  const length = isActive(s) ? s.duration : 0;
  const position = length > 0
    ? Math.min(length, s.position + (s.state === 0 ? (performance.now() - s.at) / 1000 : 0)) : 0;
  $('player-bar').style.width = length > 0 ? `${(position / length) * 100}%` : '0';
  $('player-time').textContent = length > 0 ? `${clock(position)} / ${clock(length)}` : '';
}

function drawPlayer() {
  const s = playback;
  const active = isActive(s);
  const usable = canControl();
  $('player').classList.toggle('no-control', !usable);
  for (const button of document.querySelectorAll('#player button')) {
    button.setAttribute('aria-disabled', String(!usable));
  }
  const playing = active && s.state === 0;
  const toggle = $('player-toggle');
  toggle.dataset.command = playing ? 'pause' : 'play';
  toggle.title = playing ? '停止' : '再生';
  toggle.setAttribute('aria-label', toggle.title);
  for (const button of document.querySelectorAll('#player button')) {
    const name = button.getAttribute('aria-label');
    button.title = usable ? name : `${name} (${blockedReason()})`;
  }
  toggle.classList.toggle('playing', playing);
  $('player-title').textContent = active ? s.title || s.artist : '再生中の曲はありません';
  $('player-title').title = $('player-title').textContent;
  $('player-sub').textContent = active
    ? [s.state === 1 ? '一時停止' : '', s.artist, s.album, s.source].filter(Boolean).join(' ・ ') : '';
  const cover = active ? s.coverPath || (String(s.cover).startsWith('data:image/') ? s.cover : '') : '';
  const image = $('player-cover');
  image.hidden = !cover;
  $('player-noart').hidden = !!cover;
  if (cover && image.getAttribute('src') !== cover) image.src = cover;
  drawProgress();
}

async function loadNow() {
  try {
    playback = { ...await getJson('/state'), at: performance.now() };
  } catch {
    playback = null;
  }
  drawPlayer();
}

async function loadRemote() {
  try {
    remote = await getJson('/api/control');
  } catch {
    remote = null;
  }
  drawPlayer();
}

function showStatus(text) {
  clearTimeout(statusTimer);
  $('player-status').textContent = text;
  if (text) statusTimer = setTimeout(() => { $('player-status').textContent = ''; }, 5000);
}

async function sendCommand(command) {
  showStatus('');
  if (!canControl()) {
    // 押した時点の状態を確かめ直してから、使えなければ理由を出す
    await loadRemote();
    if (!canControl()) {
      showStatus(blockedReason());
      return;
    }
  }
  try {
    const res = await fetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-NowPlaying-Control': '1' },
      body: JSON.stringify({ command }),
    });
    const body = await res.json();
    if (res.ok && body.ok) {
      if (Number.isInteger(body.volume)) showStatus(`音量 ${body.volume}%`);
    } else {
      showStatus(REMOTE_ERRORS[body.error || body.detail] || (res.status === 403
        ? '操作できません。ページを再読み込みしてください。' : '操作に失敗しました。'));
      loadRemote();
    }
  } catch {
    showStatus('送れませんでした。ページを再読み込みしてください。');
  }
  // 曲や状態が変わるのを待って、表示を新しくする
  setTimeout(loadNow, 1200);
  setTimeout(loadNow, 3500);
}

for (const button of document.querySelectorAll('#player button')) {
  button.addEventListener('click', () => sendCommand(button.dataset.command));
}
// 下に固定した分だけ余白を空けて、ページの末尾が隠れないようにする
new ResizeObserver(() => {
  const height = $('player').offsetHeight;
  document.body.style.paddingBottom = height ? `${height + 24}px` : '';
}).observe($('player'));
setInterval(() => { if (!document.hidden) drawProgress(); }, 500);
document.addEventListener('visibilitychange', () => { if (!document.hidden) { loadNow(); loadRemote(); } });

async function refresh() {
  try {
    periods = await getJson('/api/periods');
    drawFilters();
    await load();
  } catch {
    $('error').textContent = '読み込めませんでした。ページを再読み込みしてください (ログインの期限が切れている場合があります)。';
    $('error').hidden = false;
  }
}

// Spotify の API から取り込んでいる場合は、出典と取得の状況を出す
async function loadSpotify() {
  try {
    const status = await getJson('/api/spotify');
    $('spotify').hidden = !status.enabled;
    if (!status.enabled) return;
    const time = new Intl.DateTimeFormat('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Tokyo' });
    const day = new Intl.DateTimeFormat('ja-JP', { year: 'numeric', month: 'numeric', day: 'numeric', timeZone: 'Asia/Tokyo' });
    const fetched = status.error
      ? ` 取得できていません: ${status.error}`
      : status.lastSync ? ` 最終取得 ${time.format(status.lastSync)}` : ' まだ取得していません。';
    $('spotify-status').textContent = fetched + (status.expiresAt ? ` (認可の期限 ${day.format(status.expiresAt)} ごろ)` : '');
  } catch {
    $('spotify').hidden = true;
  }
}

async function start() {
  const wanted = fromHash();
  try {
    periods = await getJson('/api/periods');
  } catch {
    periods = {};
  }
  select(wanted ? wanted.kind : view.kind, wanted ? wanted.key : '');
  loadNow();
  loadRemote();
  loadSpotify();
}

window.addEventListener('hashchange', () => {
  const wanted = fromHash();
  if (wanted) select(wanted.kind, wanted.key);
});
$('older').addEventListener('click', () => step(1));
$('newer').addEventListener('click', () => step(-1));
$('period').addEventListener('change', (e) => select(view.kind, e.target.value));
for (const button of document.querySelectorAll('.more')) {
  button.addEventListener('click', () => {
    expanded[button.dataset.list] = !expanded[button.dataset.list];
    drawRanking(button.dataset.list);
  });
}
let resizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => { if (report && report.totals.seconds > 0) drawTimeline(report.timeline); }, 200);
});
setInterval(() => { if (!document.hidden) loadNow(); }, 5000);
setInterval(() => { if (!document.hidden) loadRemote(); }, 10_000);
setInterval(() => { if (!document.hidden) loadSpotify(); }, 60_000);
// 今を含む期間は、記録が増えるので、ときどき読み直す
setInterval(() => { if (!document.hidden && report && report.period.isCurrent) refresh(); }, 60_000);
start();
