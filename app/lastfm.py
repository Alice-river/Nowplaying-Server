"""Last.fm の再生履歴を、定期的に取り込む。

Spotify などを Last.fm に連携しておくと、どの端末で聴いた曲も Last.fm に集まる。それを API で取りに行く。
Last.fm が教えるのは「何を、いつ聴き始めたか」だけなので、聴いた長さは推定する
(曲の長さ。次の曲がそれより早く始まっていれば、そこまで)。

環境変数  LASTFM_USER、LASTFM_API_KEY (両方あるときだけ動く)、LASTFM_SOURCE (記録するソース名)
確認      python lastfm.py --check

利用規約により、非商用で使い、出典 (powered by AudioScrobbler) を表示する。
"""
import asyncio
import json
import logging
import os
import re
import sys
import time
import urllib.parse

from enrich import FetchError, fetch
from importer import ESTIMATE, Entry, import_entries
from store import track_key

log = logging.getLogger("nowplaying.lastfm")

API = "https://ws.audioscrobbler.com/2.0/"
INTERVAL = 300  # 取りに行く間隔 (秒)
SETTLE = 600  # 聴き始めてからこの時間がたった曲だけ取り込む (次の曲の開始が分かってから、長さを決める)
RECENT = 6 * 3600  # ふだん取り直す範囲
BACKFILL = 14 * 86400  # 起動したときと 1 日 1 回、取り直す範囲 (後から届く再生を拾う)
DEFAULT_LENGTH = 210  # 曲の長さが分からないときの秒数
MAX_LENGTH = 3600
PAGE_SIZE = 200
MAX_PAGES = 50
LOOKUP_GAP = 0.25
USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,14}$")
KEY_RE = re.compile(r"^[0-9a-fA-F]{32}$")


class LastFmError(Exception):
    pass


def _text(value):
    if isinstance(value, dict):
        value = value.get("#text") or value.get("name")
    return value if isinstance(value, str) else ""


class LastFm:
    def __init__(self, user, key, fetcher=fetch):
        self.user = user
        self.key = key
        self.fetcher = fetcher

    def call(self, method, **params):
        query = urllib.parse.urlencode({"method": method, "api_key": self.key, "format": "json", **params})
        try:
            data = self.fetcher(f"{API}?{query}", 4 * 1024 * 1024)
        except FetchError as e:
            # エラーの文に URL (キーを含む) が混ざらないようにする
            reason = str(e).replace(self.key, "***")
            hint = {"HTTP 403": " (API キーを確認してください)", "HTTP 404": " (ユーザー名を確認してください)"}.get(reason, "")
            raise LastFmError(f"{reason}{hint}") from None
        try:
            body = json.loads(data.decode("utf-8"))
            if "error" in body:
                raise LastFmError(f"Last.fm のエラー {int(body['error'])}: {str(body.get('message', ''))[:100]}")
        except (ValueError, UnicodeError, TypeError) as e:
            raise LastFmError("Last.fm の返事を読めません") from e
        return body

    def recent(self, since):
        """since 以降に聴き始めた曲を、古い順の [(開始時刻, 曲名, アーティスト, アルバム)] で返す。"""
        found = set()
        for page in range(1, MAX_PAGES + 1):
            body = self.call("user.getRecentTracks", user=self.user, limit=PAGE_SIZE, page=page, **{"from": int(since)})
            try:
                block = body["recenttracks"]
                tracks = block.get("track", [])
                pages = int(block.get("@attr", {}).get("totalPages", 1))
                for item in tracks if isinstance(tracks, list) else [tracks]:
                    # 再生中の曲には時刻が無い。聴き終えて記録されてから取り込む
                    if "date" not in item:
                        continue
                    found.add((int(item["date"]["uts"]), _text(item.get("name")), _text(item.get("artist")),
                               _text(item.get("album"))))
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                raise LastFmError("Last.fm の返事の形が違います") from e
            if page >= pages:
                break
        return sorted(found)

    def length(self, artist, title):
        """曲の長さ (秒)。分からなければ 0。"""
        try:
            body = self.call("track.getInfo", artist=artist, track=title, autocorrect=0)
            seconds = int(body["track"]["duration"]) // 1000
        except (LastFmError, KeyError, TypeError, ValueError):
            return 0
        return seconds if 0 < seconds <= MAX_LENGTH else 0


class Sync:
    def __init__(self, store, client, source="Spotify", clean=str):
        self.store = store
        self.client = client
        self.source = source or "Spotify"
        self.clean = clean
        self.cursor = None
        self.full_at = None
        self.lengths = {}
        self.last_sync = None
        self.error = ""
        self.imported = 0

    def status(self):
        return {
            "enabled": True, "user": self.client.user, "imported": self.imported, "error": self.error,
            "lastSync": int(self.last_sync * 1000) if self.last_sync else None,
        }

    async def _length(self, artist, title):
        key = track_key(title, artist)
        row = self.store.db.execute("SELECT duration FROM tracks WHERE key=?", (key,)).fetchone()
        if row and row["duration"] > 0:
            return row["duration"]
        if key not in self.lengths:
            await asyncio.sleep(LOOKUP_GAP)
            self.lengths[key] = await asyncio.to_thread(self.client.length, artist, title)
        return self.lengths[key]

    async def step(self, now):
        """1 回取りに行く。取り込んだ件数を返す。"""
        full = self.full_at is None or now - self.full_at >= 86400
        since = now - BACKFILL if full or self.cursor is None else self.cursor - RECENT
        scrobbles = await asyncio.to_thread(self.client.recent, since)
        entries, durations = [], {}
        for index, (start, title, artist, album) in enumerate(scrobbles):
            if start > now - SETTLE:
                break
            title, artist, album = self.clean(title), self.clean(artist), self.clean(album)
            if not title or not artist:
                continue
            known = await self._length(artist, title)
            length = known or DEFAULT_LENGTH
            if index + 1 < len(scrobbles):
                length = min(length, scrobbles[index + 1][0] - start)
            if length < 1:
                continue
            if known:
                durations[track_key(title, artist)] = known
            entries.append(Entry(start, start + length, title, artist, album, ESTIMATE))
        result = import_entries(self.store, entries, self.source)
        for key, seconds in durations.items():
            self.store.db.execute("UPDATE tracks SET duration=? WHERE key=? AND duration=0", (seconds, key))
        if entries:
            self.cursor = max(entry.start for entry in entries)
        if full:
            self.full_at = now
        self.last_sync = now
        self.error = ""
        self.imported += result["imported"]
        if result["imported"]:
            log.info("imported %s plays from Last.fm", result["imported"])
        return result["imported"]

    async def run(self, interval=INTERVAL):
        while True:
            try:
                await self.step(time.time())
            except LastFmError as e:
                self.error = str(e)
                log.warning("Last.fm: %s", e)
            except Exception:  # 1 回の失敗で、止めない
                self.error = "取り込みに失敗しました (サーバのログを確認してください)"
                log.exception("Last.fm sync failed")
            await asyncio.sleep(interval)


def settings(env):
    """設定を (ユーザー名, キー) で返す。無ければ None。形がおかしければ LastFmError。"""
    user, key = env.get("LASTFM_USER", "").strip(), env.get("LASTFM_API_KEY", "").strip()
    if not user and not key:
        return None
    if not USER_RE.match(user):
        raise LastFmError("LASTFM_USER の形が違います")
    if not KEY_RE.match(key):
        raise LastFmError("LASTFM_API_KEY は 32 文字の英数字です")
    return user, key


def from_environment(store, env, clean=str):
    try:
        found = settings(env)
    except LastFmError as e:
        log.warning("Last.fm: %s", e)
        return None
    if not found:
        return None
    return Sync(store, LastFm(*found), env.get("LASTFM_SOURCE", "Spotify"), clean=clean)


def check(env=os.environ, fetcher=fetch, out=print):
    """設定で Last.fm から読めるかを確かめる。何も記録しない。"""
    try:
        found = settings(env)
        if not found:
            out("LASTFM_USER と LASTFM_API_KEY が設定されていません。")
            return 1
        scrobbles = LastFm(*found, fetcher=fetcher).recent(time.time() - BACKFILL)
    except LastFmError as e:
        out(f"接続できません: {e}")
        return 1
    out(f"接続できました。直近 14 日の再生: {len(scrobbles)} 件")
    if scrobbles:
        start, title, artist, _ = scrobbles[-1]
        out(f"最新: {time.strftime('%m/%d %H:%M', time.localtime(start))}  {artist} / {title}")
    else:
        out("まだ記録がありません。Last.fm の設定で Spotify を連携し、曲を聴いてから確認してください。")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        raise SystemExit(__doc__)
    sys.exit(check())
