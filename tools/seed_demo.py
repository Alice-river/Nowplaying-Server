"""動作確認用の架空の記録を作る。本番のデータには使わない。

使い方: python seed_demo.py <データのフォルダ> (app フォルダのモジュールを使う)
指定したフォルダに記録がすでにある場合は、何もせずに終わる。
"""
import datetime as dt
import os
import random
import struct
import sys
import time
import zlib

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))
sys.path.insert(1, "/app")

from enrich import save_cover  # noqa: E402
from store import Store  # noqa: E402

SONGS = [
    ("ネオンの海", "Luna Harbor", "City Lights", "J-Pop"),
    ("夜明け前の列車", "Luna Harbor", "City Lights", "J-Pop"),
    ("Paper Planes at Dawn", "The Quiet Meridians", "Altitude", "オルタナティブ"),
    ("とても長い曲名のテスト：夜明け前の街を走る列車と、遠い海へ続く線路の物語", "名前がとても長いアーティスト楽団 feat. 合唱団",
     "長いアルバム名のテスト盤", "サウンドトラック"),
    ("星屑のレシピ", "春川ことり", "台所の宇宙", "アニメ"),
    ("<script>alert(1)</script>", "# [test] & \"quotes\"", "", ""),
    ("Glass Garden", "Mono Orchard", "Glass Garden", "エレクトロニック"),
    ("雨上がりの交差点", "青井レン", "窓辺", "ロック"),
    ("Slow Orbit", "The Quiet Meridians", "Altitude", "オルタナティブ"),
    ("帰り道のワルツ", "春川ことり", "台所の宇宙", "アニメ"),
    ("Midnight Ferry", "Mono Orchard", "Harbor Tapes", "エレクトロニック"),
    ("朝のスケッチ", "青井レン", "窓辺", "ロック"),
]
SOURCES = ["Spotify", "Spotify", "YouTube Music", "YouTube"]


def png(size, a, b):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            ring = ((x - size * 0.62) ** 2 + (y - size * 0.4) ** 2) ** 0.5 < size * 0.24
            mix = (x + y) / (2 * size)
            rows.extend((250, 235, 200) if ring else (int(a[i] + (b[i] - a[i]) * mix) for i in range(3)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


def main(folder):
    os.makedirs(os.path.join(folder, "covers"), exist_ok=True)
    store = Store(os.path.join(folder, "nowplaying.db"))
    if store.db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]:
        raise SystemExit("記録がすでにあるので、何もしません")
    rng = random.Random(7)
    ids = []
    for index, (title, artist, album, genre) in enumerate(SONGS):
        track_id = store.upsert_track(title, artist, album, rng.randint(150, 290), 0)
        cover = None
        if index not in (5,):
            a = [rng.randint(20, 235) for _ in range(3)]
            b = [rng.randint(20, 235) for _ in range(3)]
            cover = save_cover(os.path.join(folder, "covers"), png(600, a, b))
        store.lookup_finished(track_id, 0, genre=genre, cover=cover)
        ids.append(track_id)
    now = time.time()
    day = dt.timedelta(days=1).total_seconds()
    weights = [1 / (i + 1) ** 0.7 for i in range(len(ids))]
    plays = 0
    for back in range(430, -1, -1):
        for _ in range(rng.choice([0, 1, 3, 5, 8, 12])):
            at = now - back * day + rng.randint(-40000, 40000)
            if at > now - 600:
                continue
            track_id = rng.choices(ids, weights)[0]
            duration = store.track(track_id)["duration"]
            seconds = duration if rng.random() < 0.85 else rng.randint(5, duration)
            play_id = store.new_play(track_id, rng.choice(SOURCES), at)
            store.add_listen(play_id, at, at + seconds)
            plays += 1
    print(f"{len(ids)} 曲、{plays} 回の架空の記録を作りました")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
