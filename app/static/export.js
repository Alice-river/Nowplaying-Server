// 統計を、Instagram 向けの画像 (PNG) と動画 (MP4) にする。すべてこのブラウザの中で描く。
// 画像は内容を 1 つ、動画は内容を複数選べる。動画では、選んだ順に 1 つずつ場面として流す。
//   story    1080×1920 (9:16)  ストーリーズ / リール。上下は画面の部品が重なるので空ける
//   portrait 1080×1350 (4:5)   フィード
//   square   1080×1080 (1:1)   フィード
'use strict';

(() => {
  const FORMATS = {
    story: { width: 1080, height: 1920, top: 250, bottom: 340, side: 90, ratio: '9x16' },
    portrait: { width: 1080, height: 1350, top: 72, bottom: 72, side: 80, ratio: '4x5' },
    square: { width: 1080, height: 1080, top: 60, bottom: 60, side: 72, ratio: '1x1' },
  };
  const FPS = 30;
  const FONT = '"Hiragino Sans", "Hiragino Kaku Gothic ProN", "Yu Gothic UI", "Noto Sans JP", system-ui, sans-serif';
  const INK = '#ffffff';
  const INK_2 = 'rgba(255,255,255,0.72)';
  // 書き出しの色は、ページで選んだアクセントカラーに合わせる (palette で決める)
  let ACCENT;
  let BAR;
  let BASE;
  let shadeOf; // アクセントカラーを、背景の色に t の分だけ寄せる
  const WEEKDAYS = '月火水木金土日';
  const FADE = 0.35; // 次の内容に移る前に、薄くしていく秒数
  const STILL = 1000; // 静止画は、動きが終わった状態

  // 選べる内容 (この順に並べる)。available があるものは、条件に合うときだけ選べる
  const TOPICS = [
    { id: 'summary', name: 'まとめ' },
    { id: 'sources', name: 'サービス' },
    { id: 'artists', name: 'アーティスト' },
    { id: 'tracks', name: '曲' },
    { id: 'genres', name: 'ジャンル' },
    { id: 'albums', name: 'アルバム', available: (r) => r.albums.length > 0 },
    { id: 'covers', name: 'ジャケット' },
    { id: 'hours', name: '時間帯' },
    { id: 'weekdays', name: '曜日', available: (r) => r.period.kind !== 'day' },
    // 1 日の推移は「時間帯」と同じになるので出さない
    { id: 'timeline', name: '推移', available: (r) => r.period.kind !== 'day' },
    { id: 'records', name: '記録' },
  ];

  const $ = (id) => document.getElementById(id);
  const canvas = $('ex-canvas');
  let report = null;
  let images = new Map();
  let busy = false;
  let resultUrl = '';
  let resultFile = null;
  let single = 'summary'; // 画像で選んでいる内容
  let multi = null; // 動画で選んでいる内容 (選んだ順)。はじめて動画に切り替えたときに作る
  let page = 0; // 動画のプレビューで見ている場面

  // ---- 描くための道具 ----
  function palette() {
    const { accent, mix, background: base } = window.NPTheme;
    BAR = accent();
    ACCENT = mix(BAR, '#ffffff', 0.35);
    BASE = base;
    shadeOf = (t) => mix(BAR, base, t);
  }
  const clamp = (v) => Math.min(1, Math.max(0, v));
  const ease = (v) => 1 - (1 - clamp(v)) ** 3;
  // 時刻 t (秒) に、delay から 0.7 秒かけて現れる。静止画では t を十分大きくする
  const appear = (t, delay, length = 0.7) => ease((t - delay) / length);
  const highest = (values) => values.reduce((best, v, i) => (v > values[best] ? i : best), 0);
  const count = (n) => Math.round(n).toLocaleString('ja-JP');

  function duration(seconds) {
    const minutes = Math.round(seconds / 60);
    if (seconds < 60) return [[String(Math.round(seconds)), '秒']];
    if (minutes < 60) return [[String(minutes), '分']];
    const out = [[Math.floor(minutes / 60).toLocaleString('ja-JP'), '時間']];
    if (minutes % 60) out.push([String(minutes % 60), '分']);
    return out;
  }
  const durationText = (seconds) => duration(seconds).map((p) => p.join('')).join('');

  function percentText(seconds, total) {
    const percent = Math.round((seconds / total) * 100);
    return percent === 0 && seconds > 0 ? '1%未満' : `${percent}%`;
  }

  function font(ctx, size, weight = 500) { ctx.font = `${weight} ${Math.round(size)}px ${FONT}`; }

  function fit(ctx, value, width) {
    if (ctx.measureText(value).width <= width) return value;
    const chars = Array.from(value);
    let low = 0;
    let high = chars.length;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      if (ctx.measureText(`${chars.slice(0, mid).join('')}…`).width <= width) low = mid; else high = mid - 1;
    }
    return `${chars.slice(0, low).join('')}…`;
  }

  // 2 行に分ける。1 行目に入るだけ入れて、空白があればそこで切る
  function split(ctx, value, width) {
    const chars = Array.from(value);
    let end = chars.length;
    while (end > 1 && ctx.measureText(chars.slice(0, end).join('')).width > width) end -= 1;
    const space = chars.lastIndexOf(' ', end);
    if (space > end * 0.5 && ctx.measureText(chars.slice(space + 1).join('')).width <= width) end = space;
    return [chars.slice(0, end).join('').trim(), chars.slice(end).join('').trim()];
  }

  // width に入らない文字は、切らずに小さくする。それでも長いものは 2 行にする (「…」は、よほど長いときだけ)。
  // フォントの幅は端末で違う (iPhone は広い) ので、描くときに測って決める
  function write(ctx, value, x, y, { size, weight = 500, color = INK, width = Infinity, align = 'left' }) {
    font(ctx, size, weight);
    ctx.fillStyle = color;
    ctx.textAlign = align;
    ctx.textBaseline = 'alphabetic';
    const text = String(value);
    const needed = width === Infinity ? 0 : ctx.measureText(text).width;
    if (needed <= width) { ctx.fillText(text, x, y); return; }
    // 数字や短い言葉は、1 行のまま小さくする
    const ratio = (width / needed) * 0.98;
    if (ratio >= 0.7 || (ratio >= 0.4 && /^[\d,.▲▼+\- %時間分秒月日年]+$/.test(text))) {
      font(ctx, size * ratio, weight);
      ctx.fillText(fit(ctx, text, width), x, y);
      return;
    }
    let small = size * 0.6;
    let lines;
    for (;;) {
      font(ctx, small, weight);
      lines = split(ctx, text, width);
      if (ctx.measureText(lines[1]).width <= width || small <= size * 0.45) break;
      small *= 0.94;
    }
    // 元の 1 行の高さの中に、2 行を収める。このあと幅を測る呼び出し元のために、フォントは小さいままにする
    ctx.fillText(lines[0], x, y - small * 0.75);
    ctx.fillText(fit(ctx, lines[1], width), x, y + small * 0.35);
  }

  // 下から少し持ち上げながら現れる
  function rise(ctx, amount, draw) {
    if (amount <= 0) return;
    ctx.save();
    ctx.globalAlpha *= amount;
    ctx.translate(0, (1 - amount) * 48);
    draw();
    ctx.restore();
  }

  function roundedPath(ctx, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.arcTo(x + w, y, x + w, y + h, radius);
    ctx.arcTo(x + w, y + h, x, y + h, radius);
    ctx.arcTo(x, y + h, x, y, radius);
    ctx.arcTo(x, y, x + w, y, radius);
    ctx.closePath();
  }

  function picture(ctx, cover, label, x, y, size, radius) {
    ctx.save();
    roundedPath(ctx, x, y, size, size, radius);
    ctx.clip();
    const image = images.get(cover);
    if (image) {
      // 正方形でない画像は、中央を切り出す
      const side = Math.min(image.naturalWidth, image.naturalHeight);
      ctx.drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2, side, side, x, y, size, size);
    } else {
      const gradient = ctx.createLinearGradient(x, y, x + size, y + size);
      gradient.addColorStop(0, shadeOf(0.35));
      gradient.addColorStop(1, shadeOf(0.75));
      ctx.fillStyle = gradient;
      ctx.fillRect(x, y, size, size);
      write(ctx, Array.from(label || '♪')[0], x + size / 2, y + size * 0.66, { size: size * 0.46, weight: 700, color: INK_2, align: 'center' });
    }
    ctx.restore();
  }

  // 背景は、いちばん聴いた曲のジャケットを大きくぼかしたもの
  const tiny = document.createElement('canvas');
  const soft = document.createElement('canvas');
  function background(ctx, f, t) {
    ctx.fillStyle = BASE;
    ctx.fillRect(0, 0, f.width, f.height);
    const image = images.get(report.covers[0]);
    if (image) {
      // 一度とても小さくしてから 2 段で引き伸ばすと、どのブラウザでも同じようにぼける
      tiny.width = tiny.height = 12;
      tiny.getContext('2d').drawImage(image, 0, 0, 12, 12);
      soft.width = soft.height = 96;
      const s = soft.getContext('2d');
      s.imageSmoothingQuality = 'high';
      s.drawImage(tiny, 0, 0, 96, 96);
      const size = Math.max(f.width, f.height) * (1.15 + Math.min(t, 30) * 0.008);
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(soft, (f.width - size) / 2, (f.height - size) / 2, size, size);
    } else {
      const gradient = ctx.createLinearGradient(0, 0, f.width, f.height);
      gradient.addColorStop(0, shadeOf(0.6));
      gradient.addColorStop(1, BASE);
      ctx.fillStyle = gradient;
      ctx.fillRect(0, 0, f.width, f.height);
    }
    const shade = ctx.createLinearGradient(0, 0, 0, f.height);
    shade.addColorStop(0, 'rgba(8,8,14,0.66)');
    shade.addColorStop(1, 'rgba(8,8,14,0.84)');
    ctx.fillStyle = shade;
    ctx.fillRect(0, 0, f.width, f.height);
  }

  // 見出し。戻り値は、本文を描き始める高さ
  function heading(ctx, area, title, t) {
    rise(ctx, appear(t, 0), () => {
      write(ctx, 'MY NOWPLAYING', area.x, area.y + 30, { size: 30, weight: 700, color: ACCENT });
      write(ctx, report.period.label, area.x, area.y + 104, { size: 68, weight: 700, width: area.w });
      write(ctx, [title, report.period.range].filter(Boolean).join('  ·  '), area.x, area.y + 154, { size: 30, color: INK_2, width: area.w });
    });
    return area.y + 190;
  }

  function bigDuration(ctx, seconds, x, y, size, width) {
    const parts = duration(seconds);
    const measure = (s) => parts.reduce((n, [num, unit]) => {
      font(ctx, s, 800);
      n += ctx.measureText(num).width;
      font(ctx, s * 0.45, 700);
      return n + ctx.measureText(unit).width + s * 0.08;
    }, 0);
    const scale = Math.min(1, width / measure(size));
    const s = size * scale;
    let at = x;
    for (const [num, unit] of parts) {
      write(ctx, num, at, y, { size: s, weight: 800 });
      at += ctx.measureText(num).width + s * 0.03;
      write(ctx, unit, at, y, { size: s * 0.45, weight: 700, color: INK_2 });
      at += ctx.measureText(unit).width + s * 0.05;
    }
  }

  // 順位の一覧 (曲、アーティスト、アルバム)
  function rows(ctx, f, area, t, title, all, subtitle, radius) {
    const y = heading(ctx, area, title, t) + 16;
    const limit = f === FORMATS.story ? 8 : f === FORMATS.portrait ? 7 : 5;
    const items = all.slice(0, limit);
    const step = Math.min(160, (area.y + area.h - y) / Math.max(items.length, 1));
    const size = step - 22;
    items.forEach((item, i) => {
      const at = y + step * i;
      rise(ctx, appear(t, 0.4 + i * 0.2), () => {
        write(ctx, String(i + 1), area.x + 30, at + size * 0.65, { size: 44, weight: 800, color: i === 0 ? ACCENT : INK_2, align: 'center' });
        picture(ctx, item.cover, item.name, area.x + 78, at, size, radius);
        const x = area.x + 78 + size + 26;
        const width = area.x + area.w - x;
        write(ctx, item.name, x, at + size * 0.38, { size: Math.min(38, size * 0.33), weight: 700, width });
        write(ctx, subtitle(item), x, at + size * 0.66, { size: Math.min(28, size * 0.24), color: INK_2, width });
        write(ctx, durationText(item.seconds), x, at + size * 0.93, { size: Math.min(26, size * 0.22), color: ACCENT, width });
      });
    });
  }

  // 見出しの下の、いちばん大きく見せる値。戻り値は、続きを描き始める高さ
  function headline(ctx, f, area, t, y, { label, value, aside = '', sub }) {
    const square = f === FORMATS.square;
    const size = square ? 68 : 96;
    const baseline = y + (square ? 52 : 70) + size * 0.8;
    rise(ctx, appear(t, 0.3), () => {
      write(ctx, label, area.x, y + (square ? 30 : 46), { size: 30, weight: 700, color: ACCENT });
      let room = area.w;
      if (aside) {
        write(ctx, aside, area.x + area.w, baseline, { size, weight: 800, color: ACCENT, align: 'right' });
        room -= ctx.measureText(aside).width + 32;
      }
      write(ctx, value, area.x, baseline, { size, weight: 800, width: room });
      write(ctx, sub, area.x, baseline + 52, { size: 32, color: INK_2, width: area.w });
    });
    return baseline + (square ? 80 : 110);
  }

  // 割合の一覧 (サービス、ジャンル)
  function shares(ctx, f, area, t, title, label, top, items) {
    const total = report.totals.seconds || 1;
    const y = headline(ctx, f, area, t, heading(ctx, area, title, t), {
      label, value: top.name, aside: percentText(top.seconds, total),
      sub: `${durationText(top.seconds)} ・ ${count(top.plays)}回`,
    });
    const shown = items.slice(0, f === FORMATS.story ? 7 : f === FORMATS.portrait ? 5 : 4);
    const step = Math.min(150, (area.y + area.h - y) / Math.max(shown.length, 1));
    const size = Math.min(38, step * 0.3);
    shown.forEach((item, i) => {
      const at = y + step * i;
      rise(ctx, appear(t, 0.7 + i * 0.18), () => {
        const detail = `${durationText(item.seconds)}  ${percentText(item.seconds, total)}`;
        write(ctx, detail, area.x + area.w, at + step * 0.4, { size: size * 0.85, weight: 700, color: INK_2, align: 'right' });
        const room = area.w - ctx.measureText(detail).width - 28;
        write(ctx, item.name, area.x, at + step * 0.4, { size, weight: 700, width: room });
        const width = Math.max(10, area.w * (item.seconds / (items[0].seconds || 1)) * appear(t, 0.9 + i * 0.18, 1.2));
        ctx.fillStyle = 'rgba(255,255,255,0.12)';
        roundedPath(ctx, area.x, at + step * 0.55, area.w, 18, 9);
        ctx.fill();
        ctx.fillStyle = BAR;
        roundedPath(ctx, area.x, at + step * 0.55, width, 18, 9);
        ctx.fill();
      });
    });
  }

  // 縦の棒グラフ (時間帯、曜日、推移)。いちばん大きい棒は明るい色にして、値を添える
  function chart(ctx, f, area, t, { title, label, value, sub, values, labels, every, peak }) {
    const y = headline(ctx, f, area, t, heading(ctx, area, title, t), { label, value, sub });
    const room = area.y + area.h - 50 - (y + 40);
    const height = Math.min(room, f === FORMATS.story ? 580 : 520);
    const base = y + 40 + (room - height) / 2 + height;
    const slot = area.w / values.length;
    const width = Math.max(2, Math.min(90, slot * 0.72));
    const max = Math.max(1, ...values);
    ctx.fillStyle = 'rgba(255,255,255,0.28)';
    ctx.fillRect(area.x, base, area.w, 2);
    values.forEach((v, i) => {
      const x = area.x + slot * i + (slot - width) / 2;
      const grow = appear(t, 0.6 + i * Math.min(0.06, 1 / values.length), 0.9);
      const bar = (v / max) * height * grow;
      if (v > 0 && bar > 0) {
        const radius = Math.min(10, width / 2, bar);
        ctx.fillStyle = i === peak ? ACCENT : BAR;
        ctx.beginPath();
        ctx.moveTo(x, base);
        ctx.arcTo(x, base - bar, x + width, base - bar, radius);
        ctx.arcTo(x + width, base - bar, x + width, base, radius);
        ctx.lineTo(x + width, base);
        ctx.closePath();
        ctx.fill();
      }
      if (i % every === 0) write(ctx, labels[i], x + width / 2, base + 40, { size: 24, color: INK_2, align: 'center' });
    });
    rise(ctx, appear(t, 1.8), () => {
      const text = durationText(values[peak]);
      font(ctx, 26, 700);
      const half = ctx.measureText(text).width / 2;
      const center = area.x + slot * peak + slot / 2;
      const x = Math.min(area.x + area.w - half, Math.max(area.x + half, center));
      write(ctx, text, x, base - (values[peak] / max) * height - 14, { size: 26, weight: 700, align: 'center' });
    });
  }

  // ---- 内容ごとの描き方 ----
  const TEMPLATES = {
    summary(ctx, f, area, t) {
      let y = heading(ctx, area, 'まとめ', t);
      const square = f === FORMATS.square;
      const bigSize = square ? 112 : 160;
      y += square ? 30 : 60;
      rise(ctx, appear(t, 0.3), () => {
        write(ctx, '累計再生時間', area.x, y + 20, { size: 34, color: INK_2 });
        // 数字は 0 から数え上げる
        bigDuration(ctx, report.totals.seconds * appear(t, 0.4, 1.6), area.x, y + 30 + bigSize, bigSize, area.w);
      });
      y += bigSize + 130;
      const stats = [['再生回数', report.totals.plays], ['曲', report.totals.tracks], ['アーティスト', report.totals.artists]];
      stats.forEach(([name, value], i) => {
        const x = area.x + (area.w / 3) * i;
        rise(ctx, appear(t, 0.9 + i * 0.15), () => {
          write(ctx, count(value * appear(t, 1 + i * 0.15, 1.4)), x, y, { size: square ? 62 : 76, weight: 700, width: area.w / 3 - 20 });
          write(ctx, name, x, y + 44, { size: 28, color: INK_2 });
        });
      });
      y += square ? 80 : 120;

      const bottom = area.y + area.h;
      const track = report.tracks[0];
      const artist = report.artists[0];
      const genre = report.genres.find((g) => g.name !== '未分類');
      const lines = [['No.1 アーティスト', artist && artist.name], ['No.1 ジャンル', genre && genre.name]].filter((l) => l[1]);
      if (f === FORMATS.story) {
        const size = Math.min(area.w * 0.62, bottom - y - 150 - lines.length * 82);
        const x = area.x + (area.w - size) / 2;
        rise(ctx, appear(t, 1.8), () => {
          write(ctx, 'いちばん聴いた曲', area.x + area.w / 2, y + 20, { size: 30, color: ACCENT, weight: 700, align: 'center' });
          picture(ctx, track.cover, track.name, x, y + 44, size, 32);
          write(ctx, track.name, area.x + area.w / 2, y + size + 100, { size: 44, weight: 700, width: area.w, align: 'center' });
          write(ctx, track.artist, area.x + area.w / 2, y + size + 144, { size: 30, color: INK_2, width: area.w, align: 'center' });
        });
        let at = y + size + 220;
        lines.forEach(([name, value], i) => {
          rise(ctx, appear(t, 2.4 + i * 0.25), () => {
            write(ctx, name, area.x, at, { size: 28, color: INK_2 });
            write(ctx, value, area.x + area.w, at, { size: 38, weight: 700, width: area.w - 300, align: 'right' });
          });
          at += 66;
        });
      } else {
        const extra = lines.length * 56 + 20;
        const size = Math.max(120, Math.min(square ? 220 : 300, bottom - y - extra - 50));
        rise(ctx, appear(t, 1.8), () => {
          write(ctx, 'いちばん聴いた曲', area.x, y + 20, { size: 28, color: ACCENT, weight: 700 });
          picture(ctx, track.cover, track.name, area.x, y + 40, size, 24);
          const x = area.x + size + 32;
          write(ctx, track.name, x, y + 40 + size * 0.45, { size: 42, weight: 700, width: area.w - size - 32 });
          write(ctx, track.artist, x, y + 40 + size * 0.45 + 46, { size: 30, color: INK_2, width: area.w - size - 32 });
          write(ctx, durationText(track.seconds), x, y + 40 + size * 0.45 + 90, { size: 28, color: INK_2 });
        });
        let at = y + size + 96;
        lines.forEach(([name, value], i) => {
          rise(ctx, appear(t, 2.4 + i * 0.25), () => {
            write(ctx, name, area.x, at, { size: 26, color: INK_2 });
            write(ctx, value, area.x + area.w, at, { size: 34, weight: 700, width: area.w - 300, align: 'right' });
          });
          at += 54;
        });
      }
    },

    sources(ctx, f, area, t) {
      shares(ctx, f, area, t, 'サービス', 'いちばん使ったサービス', report.sources[0], report.sources);
    },

    artists(ctx, f, area, t) {
      rows(ctx, f, area, t, 'よく聴いたアーティスト', report.artists, (item) => `${item.tracks}曲 ・ ${item.plays}回`, 1000);
    },

    tracks(ctx, f, area, t) {
      rows(ctx, f, area, t, 'よく聴いた曲', report.tracks, (item) => item.artist, 18);
    },

    genres(ctx, f, area, t) {
      // 大きく見せる 1 位には、分類できたジャンルを出す
      const top = report.genres.find((g) => g.name !== '未分類') || report.genres[0];
      shares(ctx, f, area, t, 'ジャンル', 'いちばん聴いたジャンル', top, report.genres);
    },

    albums(ctx, f, area, t) {
      rows(ctx, f, area, t, 'よく聴いたアルバム', report.albums, (item) => item.artist, 18);
    },

    covers(ctx, f, area, t) {
      const y = heading(ctx, area, 'ジャケット', t) + 10;
      const footer = 80;
      const height = area.y + area.h - y - footer;
      const items = report.tracks.filter((track, i, all) => !track.cover || all.findIndex((x) => x.cover === track.cover) === i);
      // 曲の数に合わせて列と行の数を選ぶ。場所を十分に使える組の中で、いちばん多く並ぶものにする
      const layouts = [];
      for (let cols = 1; cols <= 5; cols++) {
        for (let lines = 1; lines <= 7; lines++) {
          const cells = cols * lines;
          if (cells > items.length) continue;
          const size = Math.min((area.w - (cols - 1) * 12) / cols, (height - (lines - 1) * 12) / lines);
          if (size > 0) layouts.push({ cols, lines, size, cells, covered: size * size * cells });
        }
      }
      const widest = Math.max(0, ...layouts.map((l) => l.covered));
      const best = layouts.filter((l) => l.covered >= widest * 0.8).sort((a, b) => b.cells - a.cells || b.covered - a.covered)[0];
      if (!best) return;
      const { cols, lines, size } = best;
      const left = area.x + (area.w - cols * size - (cols - 1) * 12) / 2;
      const top = y + (height - lines * size - (lines - 1) * 12) / 2;
      items.slice(0, cols * lines).forEach((item, i) => {
        const shown = appear(t, 0.3 + i * Math.min(0.12, 2 / (cols * lines)));
        if (shown <= 0) return;
        ctx.save();
        ctx.globalAlpha *= shown;
        const grow = size * (0.85 + 0.15 * shown);
        picture(ctx, item.cover, item.name, left + (i % cols) * (size + 12) + (size - grow) / 2, top + Math.floor(i / cols) * (size + 12) + (size - grow) / 2, grow, 18);
        ctx.restore();
      });
      rise(ctx, appear(t, 2.4), () => {
        write(ctx, `${durationText(report.totals.seconds)} ・ ${count(report.totals.tracks)}曲`, area.x + area.w / 2, area.y + area.h - 12, { size: 44, weight: 700, align: 'center', width: area.w });
      });
    },

    hours(ctx, f, area, t) {
      const values = report.hours;
      const peak = highest(values);
      chart(ctx, f, area, t, {
        title: '時間帯', label: 'いちばん聴いた時間帯', value: `${peak}時台`, sub: durationText(values[peak]),
        values, labels: values.map((_, hour) => String(hour)), every: 3, peak,
      });
    },

    weekdays(ctx, f, area, t) {
      const values = report.heatmap.map((row) => row.reduce((a, b) => a + b, 0));
      const peak = highest(values);
      chart(ctx, f, area, t, {
        title: '曜日', label: 'いちばん聴いた曜日', value: `${WEEKDAYS[peak]}曜日`, sub: durationText(values[peak]),
        values, labels: [...WEEKDAYS], every: 1, peak,
      });
    },

    timeline(ctx, f, area, t) {
      const { unit, buckets } = report.timeline;
      const values = buckets.map((b) => b.seconds);
      const peak = highest(values);
      const name = { hour: '時間帯', day: '日', week: '週', month: '月', year: '年' }[unit];
      chart(ctx, f, area, t, {
        title: `${name}ごとの推移`, label: `いちばん聴いた${name}`, value: buckets[peak].name, sub: durationText(values[peak]),
        values, labels: buckets.map((b) => b.label), every: Math.max(1, Math.ceil(buckets.length / 8)), peak,
      });
    },

    records(ctx, f, area, t) {
      let y = heading(ctx, area, '記録', t) + 10;
      const { period, totals, previous, records } = report;
      const square = f === FORMATS.square;
      const number = (name, value, unit) => ({ name, value, unit });
      let cards;
      if (period.kind === 'day') {
        cards = [number('再生回数', totals.plays, '回'), number('曲', totals.tracks, '曲'),
          number('アーティスト', totals.artists, '組'), number('ジャンル', totals.genres, '種類')];
      } else {
        // 全期間では「はじめて」が合計と同じになるので、曲とアーティストの数を出す
        cards = [number('聴いた日', totals.activeDays, '日'), number('最長の連続', records.longestStreak, '日'),
          ...(period.kind === 'all'
            ? [number('曲', totals.tracks, '曲'), number('アーティスト', totals.artists, '組')]
            : [number('はじめての曲', totals.newTracks, '曲'), number('はじめてのアーティスト', totals.newArtists, '組')])];
      }
      const wide = [];
      if (records.busiestDay && period.kind !== 'day') {
        const [, month, day] = records.busiestDay.date.split('-').map(Number);
        wide.push({ name: 'いちばん聴いた日', value: `${month}月${day}日`, note: durationText(records.busiestDay.seconds) });
      }
      if (previous && previous.seconds > 0) {
        const diff = totals.seconds - previous.seconds;
        const percent = Math.round((diff / previous.seconds) * 100);
        wide.push({
          name: `${previous.label}より${period.isCurrent ? ' (この期間は途中)' : ''}`,
          value: `${diff >= 0 ? '▲' : '▼'} ${durationText(Math.abs(diff))}`,
          note: `${percent >= 0 ? '+' : ''}${percent}%`,
        });
      }
      const small = square ? 170 : 220;
      const large = square ? 150 : 190;
      const height = Math.ceil(cards.length / 2) * (small + 20) + wide.length * (large + 20) - 20;
      if (!square) y += Math.max(0, (area.y + area.h - y - height) / 2);
      const half = (area.w - 20) / 2;
      const panel = (x, top, w, h) => {
        ctx.fillStyle = 'rgba(255,255,255,0.09)';
        roundedPath(ctx, x, top, w, h, 28);
        ctx.fill();
      };
      cards.forEach((card, i) => {
        const x = area.x + (i % 2) * (half + 20);
        const top = y + Math.floor(i / 2) * (small + 20);
        rise(ctx, appear(t, 0.3 + i * 0.15), () => {
          panel(x, top, half, small);
          write(ctx, card.name, x + 32, top + 54, { size: 28, color: INK_2, width: half - 64 });
          const shown = count(card.value * appear(t, 0.5 + i * 0.15, 1.4));
          const room = half - 150;
          write(ctx, shown, x + 32, top + small - 36, { size: square ? 72 : 96, weight: 800, width: room });
          const used = Math.min(ctx.measureText(shown).width, room);
          write(ctx, card.unit, x + 44 + used, top + small - 36, { size: 32, weight: 700, color: INK_2 });
        });
      });
      let top = y + Math.ceil(cards.length / 2) * (small + 20);
      wide.forEach((card, i) => {
        const at = top;
        rise(ctx, appear(t, 1.2 + i * 0.25), () => {
          panel(area.x, at, area.w, large);
          write(ctx, card.name, area.x + 32, at + 52, { size: 28, color: INK_2, width: area.w - 64 });
          write(ctx, card.note, area.x + area.w - 32, at + large - 34, { size: 36, weight: 700, color: ACCENT, align: 'right' });
          const room = area.w - ctx.measureText(card.note).width - 96;
          write(ctx, card.value, area.x + 32, at + large - 34, { size: square ? 60 : 76, weight: 800, width: room });
        });
        top += large + 20;
      });
    },
  };

  // list の内容を 1 つあたり per 秒ずつ流したときの、時刻 t の画面を描く
  function render(formatName, list, t, per) {
    const f = FORMATS[formatName];
    if (canvas.width !== f.width || canvas.height !== f.height) { canvas.width = f.width; canvas.height = f.height; }
    const ctx = canvas.getContext('2d');
    const index = Math.min(list.length - 1, Math.floor(t / per));
    const local = t - index * per;
    ctx.save();
    ctx.clearRect(0, 0, f.width, f.height);
    background(ctx, f, t);
    if (index < list.length - 1) ctx.globalAlpha = clamp((per - local) / FADE);
    TEMPLATES[list[index]](ctx, f, { x: f.side, y: f.top, w: f.width - f.side * 2, h: f.height - f.top - f.bottom }, local);
    ctx.restore();
    // 取得元の出典を入れる (それぞれの規約で必要)
    const credits = report.credits || [];
    const credit = [
      credits.includes('Last.fm') ? 'Data from Last.fm · powered by AudioScrobbler' : '',
      credits.includes('Spotify') ? 'Data from Spotify' : '',
    ].filter(Boolean).join(' / ');
    if (credit) {
      write(ctx, credit, f.width / 2, f.height - Math.max(18, f.bottom - 48), { size: 20, color: INK_2, align: 'center' });
    }
  }

  const renderStill = (formatName, id) => render(formatName, [id], STILL, STILL * 2);

  // ---- 画像の読み込み ----
  async function loadImages(data) {
    const urls = new Set([...data.covers, ...[data.tracks, data.artists, data.albums].flat().map((x) => x.cover)].filter(Boolean));
    await Promise.all([...urls].filter((url) => !images.has(url)).map((url) => new Promise((resolve) => {
      const image = new Image();
      image.onload = () => { images.set(url, image); resolve(); };
      image.onerror = () => resolve();
      image.src = url;
    })));
  }

  // ---- 内容の選択 ----
  const inputs = new Map();
  const mode = () => document.querySelector('input[name="ex-mode"]:checked').value;
  const topic = (id) => TOPICS.find((x) => x.id === id);
  const available = (id) => !!report && (!topic(id).available || topic(id).available(report));
  // 今の指定で描く内容。この期間で選べない内容は除く
  function scenes() {
    if (mode() === 'image') return [available(single) ? single : 'summary'];
    return (multi || []).filter(available);
  }
  const choice = () => ({ format: $('ex-format').value, per: Number($('ex-length').value) });

  function buildTopics() {
    $('ex-topics').replaceChildren(...TOPICS.map(({ id, name }) => {
      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'ex-topic';
      input.value = id;
      const order = document.createElement('b');
      const face = document.createElement('span');
      face.append(order, name);
      const label = document.createElement('label');
      label.append(input, face);
      input.addEventListener('change', () => pick(id, input.checked));
      inputs.set(id, { input, order });
      return label;
    }));
  }

  function pick(id, checked) {
    if (mode() === 'image') {
      single = id;
    } else {
      multi = (multi || []).filter((x) => x !== id);
      if (checked) multi.push(id);
      // 選んだ内容をプレビューに出す
      page = checked ? scenes().indexOf(id) : page;
    }
    preview();
  }

  function refreshControls() {
    const video = mode() === 'video';
    const selected = scenes();
    // 先に全部の種類をそろえる。1 つずつ変えると、選択が残ったままラジオになった欄が、ほかの選択を外す
    for (const { input } of inputs.values()) input.type = video ? 'checkbox' : 'radio';
    for (const [id, { input, order }] of inputs) {
      input.disabled = busy || !available(id);
      input.checked = selected.includes(id);
      order.textContent = video && input.checked ? String(selected.indexOf(id) + 1) : '';
    }
    const total = selected.length * choice().per;
    $('ex-hint').textContent = video ? '複数選べます。選んだ順に流れます。' : '1 つ選びます。';
    $('ex-bulk').hidden = !video;
    $('ex-length-row').hidden = !video;
    $('ex-total').hidden = !video;
    $('ex-total').textContent = selected.length
      ? `動画の長さ: ${total} 秒 (内容 ${selected.length} つ)${total > 60 ? '。ストーリーズでは 60 秒を超える分が分割されます' : ''}`
      : '内容を 1 つ以上選んでください。';
    $('ex-make').textContent = video ? '動画を作る' : '画像を作る';
    $('ex-make').disabled = busy || selected.length === 0;
    $('ex-pager').hidden = !video || selected.length < 2 || !!resultFile;
    if (selected[page]) $('ex-page').textContent = `${page + 1} / ${selected.length}  ${topic(selected[page]).name}`;
  }

  function preview() {
    if (!report || busy) return;
    palette();
    clearResult();
    const selected = scenes();
    page = Math.min(Math.max(0, page), Math.max(0, selected.length - 1));
    const { format } = choice();
    if (selected.length) renderStill(format, selected[page]);
    else canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
    refreshControls();
  }

  function clearResult() {
    $('ex-result').hidden = true;
    $('ex-player').hidden = true;
    $('ex-player').removeAttribute('src');
    canvas.hidden = false;
    $('ex-status').textContent = '';
    if (resultUrl) URL.revokeObjectURL(resultUrl);
    resultUrl = '';
    resultFile = null;
  }

  function offer(blob, extension, list) {
    const content = list.length === 1 ? list[0] : `mix${list.length}`;
    const name = `nowplaying_${report.period.key}_${content}_${FORMATS[choice().format].ratio}.${extension}`;
    resultFile = new File([blob], name, { type: blob.type });
    resultUrl = URL.createObjectURL(blob);
    $('ex-download').href = resultUrl;
    $('ex-download').download = name;
    $('ex-download').textContent = `保存する (${(blob.size / 1024 / 1024).toFixed(1)} MB)`;
    // スマートフォンでは、共有の画面から Instagram に直接渡せる
    $('ex-share').hidden = !(navigator.canShare && navigator.canShare({ files: [resultFile] }));
    $('ex-result').hidden = false;
  }

  async function makeImage() {
    const { format } = choice();
    const list = scenes();
    renderStill(format, list[0]);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw new Error('画像を作れませんでした。');
    offer(blob, 'png', list);
    $('ex-status').textContent = `画像ができました (${FORMATS[format].width}×${FORMATS[format].height})。`;
  }

  // ---- 動画 ----
  async function encoderConfig(f) {
    if (typeof VideoEncoder === 'undefined') return null;
    // 上から順に: High / Main / Constrained Baseline (レベル 4.0)
    for (const codec of ['avc1.640028', 'avc1.4d0028', 'avc1.42e028']) {
      const config = { codec, width: f.width, height: f.height, bitrate: 8_000_000, framerate: FPS, avc: { format: 'avc' } };
      try {
        if ((await VideoEncoder.isConfigSupported(config)).supported) return config;
      } catch { /* 次の形式を試す */ }
    }
    return null;
  }

  async function encodeVideo(config, format, list, per, progress) {
    const frames = list.length * per * FPS;
    const samples = [];
    let avcC = null;
    let failure = null;
    const encoder = new VideoEncoder({
      output(chunk, meta) {
        const description = meta && meta.decoderConfig && meta.decoderConfig.description;
        if (description) {
          avcC = new Uint8Array(ArrayBuffer.isView(description)
            ? description.buffer.slice(description.byteOffset, description.byteOffset + description.byteLength)
            : description.slice(0));
        }
        const data = new Uint8Array(chunk.byteLength);
        chunk.copyTo(data);
        samples.push({ data, key: chunk.type === 'key', frame: Math.round((chunk.timestamp * FPS) / 1e6) });
      },
      error(e) { failure = e; },
    });
    try {
      encoder.configure(config);
      for (let i = 0; i < frames; i++) {
        if (failure) throw failure;
        render(format, list, i / FPS, per);
        const frame = new VideoFrame(canvas, { timestamp: Math.round((i * 1e6) / FPS), duration: Math.round(1e6 / FPS) });
        // 2 秒ごとと、内容の切り替わりを、単独で表示できる画面にする
        encoder.encode(frame, { keyFrame: i % (FPS * 2) === 0 || i % (FPS * per) === 0 });
        frame.close();
        // エンコーダが追いつくのを待ちながら、画面の表示も更新する
        while (encoder.encodeQueueSize > 4 && !failure) await new Promise((r) => setTimeout(r, 5));
        if (i % 5 === 0) { progress(i / frames); await new Promise((r) => setTimeout(r, 0)); }
      }
      await encoder.flush();
      if (failure) throw failure;
    } finally {
      if (encoder.state !== 'closed') encoder.close();
    }
    if (!avcC || samples.length !== frames) throw new Error('動画を最後まで作れませんでした。');
    return window.NPMp4.build({ width: config.width, height: config.height, fps: FPS, samples, avcC });
  }

  // VideoEncoder が使えないブラウザでは、画面を実時間で録画する
  async function recordVideo(type, format, list, per, progress) {
    const length = list.length * per;
    render(format, list, 0, per);
    const stream = canvas.captureStream(FPS);
    const recorder = new MediaRecorder(stream, { mimeType: type, videoBitsPerSecond: 8_000_000 });
    const chunks = [];
    recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    const stopped = new Promise((resolve, reject) => { recorder.onstop = resolve; recorder.onerror = (e) => reject(e.error); });
    recorder.start();
    const started = performance.now();
    await new Promise((resolve) => {
      const tick = () => {
        const t = (performance.now() - started) / 1000;
        render(format, list, Math.min(t, length), per);
        progress(t / length);
        if (t < length) requestAnimationFrame(tick); else resolve();
      };
      tick();
    });
    recorder.stop();
    await stopped;
    stream.getTracks().forEach((track) => track.stop());
    return new Blob(chunks, { type: 'video/mp4' });
  }

  async function makeVideo() {
    const { format, per } = choice();
    const list = scenes();
    const f = FORMATS[format];
    const bar = $('ex-progress');
    const progress = (v) => { bar.value = Math.min(1, v); };
    bar.hidden = false;
    progress(0);
    $('ex-status').textContent = '動画を作っています。この画面を開いたままにしてください。';
    const config = await encoderConfig(f);
    let blob;
    if (config) {
      blob = await encodeVideo(config, format, list, per, progress);
    } else {
      const type = typeof MediaRecorder !== 'undefined'
        && ['video/mp4;codecs=avc1.640028', 'video/mp4;codecs=avc1', 'video/mp4'].find((x) => MediaRecorder.isTypeSupported(x));
      if (!type) throw new Error('このブラウザでは MP4 を作れません。新しい Chrome、Edge、Safari で開いてください。');
      blob = await recordVideo(type, format, list, per, progress);
    }
    offer(blob, 'mp4', list);
    const player = $('ex-player');
    player.src = resultUrl;
    player.hidden = false;
    canvas.hidden = true;
    player.play().catch(() => {});
    $('ex-status').textContent = `動画ができました (${f.width}×${f.height}、${list.length * per}秒、音声なし)。`;
  }

  // 作っているあいだは、指定を変えられないようにする
  function lock(on) {
    for (const control of document.querySelectorAll('#export input, #export select, #export button')) control.disabled = on;
  }

  async function run(job) {
    if (!report || busy || !scenes().length) return;
    palette();
    clearResult();
    busy = true;
    lock(true);
    try {
      await job();
    } catch (e) {
      console.error(e);
      $('ex-status').textContent = e.message || '作成に失敗しました。';
    } finally {
      busy = false;
      lock(false);
      $('ex-progress').hidden = true;
      refreshControls();
    }
  }

  buildTopics();
  $('ex-make').addEventListener('click', () => run(mode() === 'video' ? makeVideo : makeImage));
  for (const radio of document.querySelectorAll('input[name="ex-mode"]')) {
    radio.addEventListener('change', () => {
      if (mode() === 'video' && !multi) multi = [single];
      page = 0;
      preview();
    });
  }
  for (const id of ['ex-format', 'ex-length']) $(id).addEventListener('change', preview);
  $('ex-all').addEventListener('click', () => { multi = TOPICS.map((x) => x.id).filter(available); page = 0; preview(); });
  $('ex-none').addEventListener('click', () => { multi = []; page = 0; preview(); });
  for (const [id, offset] of [['ex-prev', -1], ['ex-next', 1]]) {
    $(id).addEventListener('click', () => {
      const { length } = scenes();
      if (length) page = (page + offset + length) % length;
      preview();
    });
  }
  $('ex-share').addEventListener('click', async () => {
    try { await navigator.share({ files: [resultFile] }); } catch (e) {
      if (e.name !== 'AbortError') $('ex-status').textContent = '共有できませんでした。「保存する」を使ってください。';
    }
  });

  // 色を変えたら、プレビューを描き直す
  window.addEventListener('np-accent', preview);

  let signature = '';
  window.NPExport = {
    async update(data) {
      if (busy) return;
      // 同じ内容の読み直しでは、できあがった画像や動画を消さない
      const next = JSON.stringify([data.period, data.credits, data.totals, data.previous, data.records, data.covers, data.tracks,
        data.artists, data.albums, data.genres, data.sources, data.hours, data.heatmap, data.timeline]);
      if (next === signature) return;
      const samePeriod = report && report.period.key === data.period.key;
      await loadImages(data);
      if (busy) return; // 待っているあいだに作成が始まった場合は、次の読み直しで反映する
      signature = next;
      report = data;
      if (samePeriod && resultFile) refreshControls();
      else preview();
    },
  };
})();
