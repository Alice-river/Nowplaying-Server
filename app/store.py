"""再生の記録 (SQLite)。

tracks  曲 (曲名とアーティストの組で 1 件)
plays   1 回の再生。一時停止して再開した場合は、同じ再生に足す
listens 再生ごと・1 時間ごとの聴いた秒数。長い曲が日や月をまたいでも、正しい期間に数えられる

時刻の区切り (lhour) は、設定した時差を足した「現地時間の通し時」で持つ。
"""
import sqlite3
import unicodedata

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  artist TEXT NOT NULL,
  album TEXT NOT NULL DEFAULT '',
  duration INTEGER NOT NULL DEFAULT 0,
  genre TEXT NOT NULL DEFAULT '',
  cover TEXT NOT NULL DEFAULT '',
  cover_px INTEGER NOT NULL DEFAULT 0,
  cover_url TEXT NOT NULL DEFAULT '',
  cover_tries INTEGER NOT NULL DEFAULT 0,
  lookup_at REAL NOT NULL DEFAULT 0,
  lookup_tries INTEGER NOT NULL DEFAULT 0,
  lookup_done INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS plays (
  id INTEGER PRIMARY KEY,
  track_id INTEGER NOT NULL REFERENCES tracks(id),
  source TEXT NOT NULL,
  started_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  lhour INTEGER NOT NULL,
  seconds REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS listens (
  play_id INTEGER NOT NULL REFERENCES plays(id),
  lhour INTEGER NOT NULL,
  seconds REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (play_id, lhour)
);
-- 後から取り込んだ再生 (importer.py)。同じ履歴を二度取り込まないための目印
CREATE TABLE IF NOT EXISTS imports (
  key TEXT PRIMARY KEY,
  play_id INTEGER NOT NULL REFERENCES plays(id),
  format TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS imports_play ON imports(play_id);
CREATE INDEX IF NOT EXISTS plays_lhour ON plays(lhour);
CREATE INDEX IF NOT EXISTS plays_track ON plays(track_id);
CREATE INDEX IF NOT EXISTS listens_lhour ON listens(lhour);
"""
SCHEMA_VERSION = 1


def normalize_key(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def track_key(title, artist):
    return f"{normalize_key(title)}\x1f{normalize_key(artist)}"


class Store:
    def __init__(self, path=":memory:", offset_seconds=9 * 3600):
        self.offset = int(offset_seconds)
        # 呼び出すのは 1 つのスレッド (イベントループ) だけ
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"database is newer than this program (version {version})")
        self.db.executescript(SCHEMA)
        self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self):
        self.db.close()

    def lhour(self, ts):
        return int((ts + self.offset) // 3600)

    # ---- 書き込み ----
    def upsert_track(self, title, artist, album, duration, now):
        """曲を登録して id を返す。アルバム名と長さは、分かった時点で埋める。"""
        key = track_key(title, artist)
        row = self.db.execute("SELECT id, album, duration FROM tracks WHERE key=?", (key,)).fetchone()
        if row is None:
            cur = self.db.execute(
                "INSERT INTO tracks (key, title, artist, album, duration, created_at) VALUES (?,?,?,?,?,?)",
                (key, title, artist, album, duration, now),
            )
            return cur.lastrowid
        if (album and not row["album"]) or (duration > 0 and duration != row["duration"]):
            self.db.execute(
                "UPDATE tracks SET album=?, duration=? WHERE id=?",
                (row["album"] or album, duration or row["duration"], row["id"]),
            )
        return row["id"]

    def track(self, track_id):
        return self.db.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()

    def set_cover(self, track_id, name, px):
        """Agent から届いた画像を採用する。ずっと小さい画像で、大きい画像を上書きしない。"""
        row = self.track(track_id)
        if row is None or row["cover"] == name:
            return False
        if row["cover"] and px < min(row["cover_px"], 300):
            return False
        self.db.execute("UPDATE tracks SET cover=?, cover_px=? WHERE id=?", (name, px, track_id))
        return True

    def set_cover_url(self, track_id, url):
        self.db.execute(
            "UPDATE tracks SET cover_url=?, cover_tries=0 WHERE id=? AND cover_url<>?", (url, track_id, url)
        )

    def new_play(self, track_id, source, started_at):
        cur = self.db.execute(
            "INSERT INTO plays (track_id, source, started_at, updated_at, lhour) VALUES (?,?,?,?,?)",
            (track_id, source, started_at, started_at, self.lhour(started_at)),
        )
        return cur.lastrowid

    def add_listen(self, play_id, start, end):
        """start から end まで聴いたことを足す。時の変わり目をまたぐ分は、分けて記録する。"""
        if end <= start:
            return
        self.db.execute("BEGIN")
        try:
            self.add_listen_rows(play_id, start, end)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def add_listen_rows(self, play_id, start, end):
        """add_listen の中身。呼ぶ側がトランザクションを開いておく (まとめて取り込むとき用)。"""
        at = start
        while at < end:
            hour = self.lhour(at)
            boundary = (hour + 1) * 3600 - self.offset
            stop = min(end, boundary)
            self.db.execute(
                "INSERT INTO listens (play_id, lhour, seconds) VALUES (?,?,?) "
                "ON CONFLICT(play_id, lhour) DO UPDATE SET seconds = seconds + excluded.seconds",
                (play_id, hour, stop - at),
            )
            at = stop
        self.db.execute(
            "UPDATE plays SET seconds = seconds + ?, updated_at=? WHERE id=?", (end - start, end, play_id)
        )

    # ---- 追加の情報 (画像とジャンル) を取りに行く対象 ----
    def next_cover_download(self, max_tries=3):
        return self.db.execute(
            "SELECT * FROM tracks WHERE cover='' AND cover_url<>'' AND cover_tries<? "
            "AND EXISTS (SELECT 1 FROM plays WHERE track_id=tracks.id) ORDER BY cover_tries, id DESC LIMIT 1",
            (max_tries,),
        ).fetchone()

    def cover_failed(self, track_id):
        self.db.execute("UPDATE tracks SET cover_tries = cover_tries + 1 WHERE id=?", (track_id,))

    def next_lookup(self, now, min_seconds=10, max_tries=6):
        """ジャンルを調べる曲。少しだけ流れた曲 (広告や、切り替わり途中の情報) は対象にしない。"""
        rows = self.db.execute(
            "SELECT * FROM tracks WHERE lookup_done=0 AND lookup_tries<? AND artist<>'' "
            "AND (SELECT COALESCE(SUM(seconds),0) FROM plays WHERE track_id=tracks.id) >= ? "
            "ORDER BY lookup_tries, id DESC LIMIT 50",
            (max_tries, min_seconds),
        ).fetchall()
        for row in rows:
            wait = min(6 * 3600, 60 * 2 ** row["lookup_tries"]) if row["lookup_tries"] else 0
            if now - row["lookup_at"] >= wait:
                return row
        return None

    def lookup_failed(self, track_id, now):
        self.db.execute(
            "UPDATE tracks SET lookup_at=?, lookup_tries = lookup_tries + 1 WHERE id=?", (now, track_id)
        )

    def lookup_finished(self, track_id, now, genre="", cover=None, album=""):
        self.db.execute(
            "UPDATE tracks SET lookup_at=?, lookup_done=1, genre=CASE WHEN ?<>'' THEN ? ELSE genre END, "
            "album=CASE WHEN album='' THEN ? ELSE album END WHERE id=?",
            (now, genre, genre, album, track_id),
        )
        if cover:
            # 調べた画像は、手元の画像が無いか小さいときだけ使う
            name, px = cover
            self.db.execute(
                "UPDATE tracks SET cover=?, cover_px=? WHERE id=? AND (cover='' OR (cover_px<300 AND cover_px<?))",
                (name, px, track_id, px),
            )
