// アクセントカラー。選んだ色は、このブラウザに覚える。画面が描かれる前に反映するので、<head> で読み込む
'use strict';

(() => {
  const KEY = 'nowplaying.accent';
  const BACKGROUND = '#0b1020';
  // [名前, アクセントカラー, 背景ににじむ色]。先頭が最初の色
  const PRESETS = [
    ['インディゴ', '#818cf8', '#4f46e5'],
    ['水色', '#38bdf8', '#0369a1'],
    ['緑', '#34d399', '#047857'],
    ['黄', '#fbbf24', '#b45309'],
    ['オレンジ', '#fb923c', '#c2410c'],
    ['赤', '#f87171', '#b91c1c'],
    ['ピンク', '#f472b6', '#be185d'],
    ['紫', '#c084fc', '#7e22ce'],
  ];
  const root = document.documentElement;
  const valid = (value) => /^#[0-9a-f]{6}$/.test(value);
  const channels = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  // a の色を、t (0〜1) の分だけ b の色に寄せる
  const mix = (a, b, t) => {
    const to = channels(b);
    return `#${channels(a).map((v, i) => Math.round(v + (to[i] - v) * t).toString(16).padStart(2, '0')).join('')}`;
  };
  const luminance = (hex) => channels(hex)
    .map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4))
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const contrast = (a, b) => {
    const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (high + 0.05) / (low + 0.05);
  };
  // 暗すぎる色は、背景に埋もれないところまで白に寄せる
  const readable = (hex) => {
    let color = hex;
    for (let t = 0.05; t <= 1 && contrast(color, BACKGROUND) < 3; t += 0.05) color = mix(hex, '#ffffff', t);
    return color;
  };

  let chosen = PRESETS[0][1];
  try {
    const saved = localStorage.getItem(KEY);
    if (valid(saved)) chosen = saved;
  } catch { /* 覚えられないブラウザでは、最初の色を使う */ }

  const preset = () => PRESETS.find((p) => p[1] === chosen);
  const accent = () => readable(chosen);

  function apply() {
    root.style.setProperty('--accent', accent());
    root.style.setProperty('--blob', preset() ? preset()[2] : mix(accent(), '#000000', 0.35));
  }
  apply();
  window.NPTheme = { accent, mix, background: BACKGROUND };

  function build() {
    const box = document.getElementById('accents');
    const buttons = PRESETS.map(([name, color]) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.title = name;
      button.dataset.color = color;
      button.setAttribute('aria-label', name);
      button.style.setProperty('--swatch', color);
      button.addEventListener('click', () => choose(color));
      return button;
    });
    // 一覧にない色は、色の選択欄で選ぶ
    const custom = document.createElement('label');
    const input = document.createElement('input');
    custom.title = '好きな色を選ぶ';
    input.type = 'color';
    input.setAttribute('aria-label', '好きな色を選ぶ');
    input.addEventListener('input', () => choose(input.value));
    custom.append(input);
    box.replaceChildren(...buttons, custom);

    function mark() {
      for (const button of buttons) button.setAttribute('aria-pressed', String(button.dataset.color === chosen));
      custom.classList.toggle('selected', !preset());
      if (!preset()) custom.style.setProperty('--swatch', chosen);
      input.value = chosen;
    }
    function choose(color) {
      if (!valid(color)) return;
      chosen = color;
      apply();
      mark();
      try { localStorage.setItem(KEY, color); } catch { /* 覚えられなくても、色は変える */ }
      window.dispatchEvent(new Event('np-accent'));
    }
    mark();
  }
  document.addEventListener('DOMContentLoaded', build);
})();
