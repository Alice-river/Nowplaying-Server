// 統計を、Instagram 向けの画像 (PNG) と動画 (MP4) にする。すべてこのブラウザの中で描く。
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
  const ACCENT = '#86b6ef';

  const $ = (id) => document.getElementById(id);
  const canvas = $('ex-canvas');
  let report = null;
  let images = new Map();
  let busy = false;
  let resultUrl = '';
  let resultFile = null;

  // ---- 描くための道具 ----
  const clamp = (v) => Math.min(1, Math.max(0, v));
  const ease = (v) => 1 - (1 - clamp(v)) ** 3;
  // 時刻 t (秒) に、delay から 0.7 秒かけて現れる。静止画では t を十分大きくする
  const appear = (t, delay, length = 0.7) => ease((t - delay) / length);

  function duration(seconds) {
    const minutes = Math.round(seconds / 60);
    if (seconds < 60) return [[String(Math.round(seconds)), '秒']];
    if (minutes < 60) return [[String(minutes), '分']];
    const out = [[Math.floor(minutes / 60).toLocaleString('ja-JP'), '時間']];
    if (minutes % 60) out.push([String(minutes % 60), '分']);
    return out;
  }
  const durationText = (seconds) => duration(seconds).map((p) => p.join('')).join('');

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

  function write(ctx, value, x, y, { size, weight = 500, color = INK, width = Infinity, align = 'left' }) {
    font(ctx, size, weight);
    ctx.fillStyle = color;
    ctx.textAlign = align;
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(width === Infinity ? value : fit(ctx, value, width), x, y);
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
      gradient.addColorStop(0, '#256abf');
      gradient.addColorStop(1, '#0d366b');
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
    ctx.fillStyle = '#10111a';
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
      gradient.addColorStop(0, '#2b1d45');
      gradient.addColorStop(1, '#0d2442');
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
          write(ctx, Math.round(value * appear(t, 1 + i * 0.15, 1.4)).toLocaleString('ja-JP'), x, y, { size: square ? 62 : 76, weight: 700, width: area.w / 3 - 20 });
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

    tracks(ctx, f, area, t) {
      rows(ctx, f, area, t, 'よく聴いた曲', report.tracks, (item) => item.artist, 18);
    },

    artists(ctx, f, area, t) {
      rows(ctx, f, area, t, 'よく聴いたアーティスト', report.artists, (item) => `${item.tracks}曲 ・ ${item.plays}回`, 1000);
    },

    genres(ctx, f, area, t) {
      const y = heading(ctx, area, 'ジャンル', t) + 20;
      const items = report.genres.slice(0, f === FORMATS.story ? 8 : 6);
      const total = report.totals.seconds || 1;
      const step = Math.min(150, (area.y + area.h - y) / items.length);
      items.forEach((item, i) => {
        const at = y + step * i;
        rise(ctx, appear(t, 0.4 + i * 0.18), () => {
          write(ctx, item.name, area.x, at + step * 0.4, { size: 40, weight: 700, width: area.w - 180 });
          write(ctx, `${Math.round((item.seconds / total) * 100)}%`, area.x + area.w, at + step * 0.4, { size: 40, weight: 700, align: 'right' });
          const width = Math.max(10, area.w * (item.seconds / (items[0].seconds || 1)) * appear(t, 0.6 + i * 0.18, 1.2));
          ctx.fillStyle = 'rgba(255,255,255,0.12)';
          roundedPath(ctx, area.x, at + step * 0.55, area.w, 18, 9);
          ctx.fill();
          ctx.fillStyle = '#3987e5';
          roundedPath(ctx, area.x, at + step * 0.55, width, 18, 9);
          ctx.fill();
        });
      });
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
        ctx.globalAlpha = shown;
        const grow = size * (0.85 + 0.15 * shown);
        picture(ctx, item.cover, item.name, left + (i % cols) * (size + 12) + (size - grow) / 2, top + Math.floor(i / cols) * (size + 12) + (size - grow) / 2, grow, 18);
        ctx.restore();
      });
      rise(ctx, appear(t, 2.4), () => {
        write(ctx, `${durationText(report.totals.seconds)} ・ ${report.totals.tracks.toLocaleString('ja-JP')}曲`, area.x + area.w / 2, area.y + area.h - 12, { size: 44, weight: 700, align: 'center', width: area.w });
      });
    },
  };

  // 順位の一覧 (曲、アーティスト)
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

  function render(formatName, template, t) {
    const f = FORMATS[formatName];
    if (canvas.width !== f.width || canvas.height !== f.height) { canvas.width = f.width; canvas.height = f.height; }
    const ctx = canvas.getContext('2d');
    ctx.save();
    ctx.clearRect(0, 0, f.width, f.height);
    background(ctx, f, t);
    TEMPLATES[template](ctx, f, { x: f.side, y: f.top, w: f.width - f.side * 2, h: f.height - f.top - f.bottom }, t);
    ctx.restore();
  }

  // ---- 画像の読み込み ----
  async function loadImages(data) {
    const urls = new Set([...data.covers, ...data.tracks.map((x) => x.cover), ...data.artists.map((x) => x.cover)].filter(Boolean));
    await Promise.all([...urls].filter((url) => !images.has(url)).map((url) => new Promise((resolve) => {
      const image = new Image();
      image.onload = () => { images.set(url, image); resolve(); };
      image.onerror = () => resolve();
      image.src = url;
    })));
  }

  const choice = () => ({ format: $('ex-format').value, template: $('ex-template').value, length: Number($('ex-length').value) });
  const STILL = 1000; // 静止画は、動きが終わった状態

  function preview() {
    if (!report || busy) return;
    clearResult();
    const { format, template } = choice();
    render(format, template, STILL);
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

  function offer(blob, extension) {
    const { format, template } = choice();
    const name = `nowplaying_${report.period.key}_${template}_${FORMATS[format].ratio}.${extension}`;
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
    const { format, template } = choice();
    render(format, template, STILL);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw new Error('画像を作れませんでした。');
    offer(blob, 'png');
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

  async function encodeVideo(config, format, template, length, progress) {
    const frames = length * FPS;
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
        render(format, template, i / FPS);
        const frame = new VideoFrame(canvas, { timestamp: Math.round((i * 1e6) / FPS), duration: Math.round(1e6 / FPS) });
        encoder.encode(frame, { keyFrame: i % (FPS * 2) === 0 });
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
  async function recordVideo(type, format, template, length, progress) {
    render(format, template, 0);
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
        render(format, template, Math.min(t, length));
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
    const { format, template, length } = choice();
    const f = FORMATS[format];
    const bar = $('ex-progress');
    const progress = (v) => { bar.value = Math.min(1, v); };
    bar.hidden = false;
    progress(0);
    $('ex-status').textContent = '動画を作っています。この画面を開いたままにしてください。';
    const config = await encoderConfig(f);
    let blob;
    if (config) {
      blob = await encodeVideo(config, format, template, length, progress);
    } else {
      const type = typeof MediaRecorder !== 'undefined'
        && ['video/mp4;codecs=avc1.640028', 'video/mp4;codecs=avc1', 'video/mp4'].find((x) => MediaRecorder.isTypeSupported(x));
      if (!type) throw new Error('このブラウザでは MP4 を作れません。新しい Chrome、Edge、Safari で開いてください。');
      blob = await recordVideo(type, format, template, length, progress);
    }
    offer(blob, 'mp4');
    const player = $('ex-player');
    player.src = resultUrl;
    player.hidden = false;
    canvas.hidden = true;
    player.play().catch(() => {});
    $('ex-status').textContent = `動画ができました (${f.width}×${f.height}、${length}秒、音声なし)。`;
  }

  async function run(job) {
    if (!report || busy) return;
    clearResult();
    busy = true;
    const controls = [...$('export-form').querySelectorAll('select, button')];
    controls.forEach((c) => { c.disabled = true; });
    try {
      await job();
    } catch (e) {
      console.error(e);
      $('ex-status').textContent = e.message || '作成に失敗しました。';
    } finally {
      busy = false;
      controls.forEach((c) => { c.disabled = false; });
      $('ex-progress').hidden = true;
    }
  }

  $('ex-image').addEventListener('click', () => run(makeImage));
  $('ex-video').addEventListener('click', () => run(makeVideo));
  for (const id of ['ex-format', 'ex-template', 'ex-length']) $(id).addEventListener('change', preview);
  $('ex-share').addEventListener('click', async () => {
    try { await navigator.share({ files: [resultFile] }); } catch (e) {
      if (e.name !== 'AbortError') $('ex-status').textContent = '共有できませんでした。「保存する」を使ってください。';
    }
  });

  let signature = '';
  window.NPExport = {
    async update(data) {
      if (busy) return;
      // 同じ内容の読み直しでは、できあがった画像や動画を消さない
      const next = JSON.stringify([data.period.key, data.totals, data.covers, data.tracks, data.artists, data.genres]);
      if (next === signature) return;
      const samePeriod = report && report.period.key === data.period.key;
      await loadImages(data);
      signature = next;
      report = data;
      if (samePeriod && resultFile) return;
      preview();
    },
  };
})();
