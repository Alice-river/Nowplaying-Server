// H.264 の映像だけを持つ MP4 を組み立てる (外部のライブラリは使わない)。
// moov を先頭に置くので、受け取った側は読み込みの途中から再生できる。
'use strict';

(() => {
  const encoder = new TextEncoder();
  const u16 = (v) => new Uint8Array([(v >>> 8) & 255, v & 255]);
  const u32 = (v) => new Uint8Array([(v >>> 24) & 255, (v >>> 16) & 255, (v >>> 8) & 255, v & 255]);
  const text = (s) => encoder.encode(s);
  const zeros = (n) => new Uint8Array(n);

  function concat(parts) {
    const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let at = 0;
    for (const part of parts) { out.set(part, at); at += part.length; }
    return out;
  }
  const box = (type, ...parts) => {
    const body = concat(parts);
    return concat([u32(body.length + 8), text(type), body]);
  };
  const full = (type, version, flags, ...parts) => box(type, u32(((version << 24) | flags) >>> 0), ...parts);
  const list = (values) => concat(values.map(u32));
  const MATRIX = list([0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000]);

  /**
   * samples: エンコーダが出した順の [{ data: Uint8Array, key: boolean, frame: 何番目の画面か }]
   * avcC: VideoEncoder の decoderConfig.description
   */
  function build({ width, height, fps, samples, avcC }) {
    const delta = 1000;
    const timescale = fps * delta;
    const duration = samples.length * delta;
    // 表示の順と、デコードの順が違う場合だけ、ずれ (ctts) を書く
    const shifts = samples.map((s, i) => (s.frame - i) * delta);
    const keys = samples.map((s, i) => (s.key ? i + 1 : 0)).filter(Boolean);
    const dataSize = samples.reduce((n, s) => n + s.data.length, 0);
    const ftyp = box('ftyp', text('isom'), u32(0x200), text('isomiso2avc1mp41'));

    const moov = (offset) => {
      const avc1 = box('avc1',
        zeros(6), u16(1), zeros(16), u16(width), u16(height), u32(0x00480000), u32(0x00480000), u32(0), u16(1),
        zeros(32), u16(24), u16(0xffff), box('avcC', avcC));
      const stbl = box('stbl',
        full('stsd', 0, 0, u32(1), avc1),
        full('stts', 0, 0, u32(1), u32(samples.length), u32(delta)),
        ...(shifts.some(Boolean) ? [full('ctts', 1, 0, u32(samples.length), concat(shifts.map((s) => concat([u32(1), u32(s >>> 0)]))))] : []),
        full('stss', 0, 0, u32(keys.length), list(keys)),
        full('stsc', 0, 0, u32(1), u32(1), u32(samples.length), u32(1)),
        full('stsz', 0, 0, u32(0), u32(samples.length), list(samples.map((s) => s.data.length))),
        full('stco', 0, 0, u32(1), u32(offset)));
      const minf = box('minf',
        full('vmhd', 0, 1, zeros(8)),
        box('dinf', full('dref', 0, 0, u32(1), full('url ', 0, 1))),
        stbl);
      const mdia = box('mdia',
        full('mdhd', 0, 0, u32(0), u32(0), u32(timescale), u32(duration), u16(0x55c4), u16(0)),
        full('hdlr', 0, 0, u32(0), text('vide'), zeros(12), text('VideoHandler\0')),
        minf);
      const tkhd = full('tkhd', 0, 3, u32(0), u32(0), u32(1), u32(0), u32(duration), zeros(8), zeros(8), MATRIX,
        u32(width * 65536), u32(height * 65536));
      const mvhd = full('mvhd', 0, 0, u32(0), u32(0), u32(timescale), u32(duration), u32(0x00010000), u16(0x0100),
        zeros(10), MATRIX, zeros(24), u32(2));
      return box('moov', mvhd, box('trak', tkhd, mdia));
    };

    const offset = ftyp.length + moov(0).length + 8;
    return new Blob([ftyp, moov(offset), u32(dataSize + 8), text('mdat'), ...samples.map((s) => s.data)], { type: 'video/mp4' });
  }

  window.NPMp4 = { build };
})();
