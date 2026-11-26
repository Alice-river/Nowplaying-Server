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

async function loadNow() {
  try {
    const s = await getJson('/state');
    const active = s.state !== 2 && (s.title || s.artist);
    $('now').hidden = !active;
    if (!active) return;
    $('now-label').textContent = `${s.state === 0 ? '再生中' : '一時停止'}${s.source ? ` ・ ${s.source}` : ''}`;
    $('now-title').textContent = s.title;
    $('now-artist').textContent = s.artist;
    const image = $('now-cover');
    image.hidden = !s.coverPath;
    if (s.coverPath && image.getAttribute('src') !== s.coverPath) image.src = s.coverPath;
  } catch {
    $('now').hidden = true;
  }
}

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

async function start() {
  const wanted = fromHash();
  try {
    periods = await getJson('/api/periods');
  } catch {
    periods = {};
  }
  select(wanted ? wanted.kind : view.kind, wanted ? wanted.key : '');
  loadNow();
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
setInterval(() => { if (!document.hidden) loadNow(); }, 10_000);
// 今を含む期間は、記録が増えるので、ときどき読み直す
setInterval(() => { if (!document.hidden && report && report.period.isCurrent) refresh(); }, 60_000);
start();
