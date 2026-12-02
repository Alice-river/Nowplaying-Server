"""Spotify の「最近再生した曲」を、定期的に取り込む。

Spotify Web API の recently-played (直近 50 曲まで) を取りに行くので、どの端末で聴いた曲も記録できる。
API が教えるのは「何を、いつ再生したか」だけなので、聴いた長さは推定する。再生した時刻 (played_at) は
聴き終わった時刻とみなして、長さは曲の長さ (前の曲の時刻からの間隔が短ければ、そこまで) にする。

認可は PKCE で、鍵 (Client secret) は使わない。手元の PC の tools/spotify_auth.py が認可して、
  python spotify.py --set-token   (標準入力に JSON)
でサーバに渡す。保存先は DATA_DIR の spotify.json (持ち主だけが読める)。認可は 6 か月で切れる。
確認      python spotify.py --check
やめる    python spotify.py --disconnect   (保存した認可を消す。取り込んだ記録は残る)

注意: Spotify の Developer Policy は、取得した内容から利用統計を作ることを禁じている (III.13)。
"""
import asyncio
import datetime as dt
import http.client
import json
import logging
import os
import re
import ssl
import sys
import time
import urllib.parse

from clean import clean_text
from importer import SPOTIFY_API, Entry, import_entries
from store import track_key

log = logging.getLogger("nowplaying.spotify")

TOKEN_URL = "https://accounts.spotify.com/api/token"
RECENT_URL = "https://api.spotify.com/v1/me/player/recently-played?limit=50"
HOSTS = ("accounts.spotify.com", "api.spotify.com")
TOKEN_FILE = "spotify.json"
INTERVAL = 300  # 取りに行く間隔 (秒)
LIFETIME = 182 * 86400  # 認可が切れるまで (約 6 か月)
MAX_LENGTH = 3600
MAX_BYTES = 4 * 1024 * 1024
CLIENT_ID_RE = re.compile(r"^[0-9a-zA-Z]{32}$")
REAUTHORIZE = "認可が切れています。tools/spotify_auth.py で認可し直してください"


class SpotifyError(Exception):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def send(method, url, headers, body=None):
    """(状態コード, ヘッダー, 中身)。決まった 2 つの宛先だけに送り、転送には従わない (鍵を他へ送らないため)。"""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in HOSTS:
        raise SpotifyError("宛先が正しくありません")
    connection = http.client.HTTPSConnection(parts.netloc, timeout=15, context=ssl.create_default_context())
    try:
        connection.request(method, parts.path + (f"?{parts.query}" if parts.query else ""), body, headers)
        response = connection.getresponse()
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise SpotifyError("返事が大きすぎます")
        return response.status, {k.lower(): v for k, v in response.getheaders()}, data
    except (OSError, http.client.HTTPException) as e:
        raise SpotifyError(f"Spotify につながりません ({type(e).__name__})") from None
    finally:
        connection.close()


def load_token(path):
    """保存した認可。無ければ None。壊れていれば SpotifyError。"""
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise SpotifyError("保存した認可を読めません") from None
    return check_token(value)


def check_token(value):
    if not (isinstance(value, dict) and isinstance(value.get("client_id"), str)
            and CLIENT_ID_RE.match(value["client_id"]) and isinstance(value.get("refresh_token"), str)
            and 0 < len(value["refresh_token"]) <= 2000 and isinstance(value.get("authorized_at"), (int, float))):
        raise SpotifyError("認可の内容が正しくありません")
    return {k: value[k] for k in ("client_id", "refresh_token", "authorized_at")}


def save_token(path, token):
    temp = f"{path}.tmp"
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as f:
        json.dump(token, f)
    os.replace(temp, path)


class Spotify:
    def __init__(self, path, sender=send, clock=time.time):
        self.path = path
        self.send = sender
        self.clock = clock
        self._access = ("", 0.0, "")  # アクセストークン、期限、元の認可

    def _json(self, method, url, headers, body=None):
        status, got, data = self.send(method, url, headers, body)
        try:
            value = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeError):
            value = None
        if status == 429:
            wait = got.get("retry-after", "")
            raise SpotifyError("問い合わせが多すぎます (HTTP 429)", int(wait) if wait.isdigit() else 600)
        return status, value if isinstance(value, dict) else {}

    def access_token(self, token):
        value, until, owner = self._access
        if value and owner == token["refresh_token"] and self.clock() < until:
            return value
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token", "refresh_token": token["refresh_token"], "client_id": token["client_id"]})
        status, reply = self._json("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, body)
        if status == 400 and reply.get("error") == "invalid_grant":
            raise SpotifyError(REAUTHORIZE)
        value = reply.get("access_token")
        if status != 200 or not isinstance(value, str) or not value:
            raise SpotifyError(f"認可を更新できません (HTTP {status})")
        used = token["refresh_token"]
        new = reply.get("refresh_token")
        if isinstance(new, str) and new and new != used:
            # 待っているあいだに認可し直されていたら、新しい認可を上書きしない
            current = load_token(self.path)
            if current and current["refresh_token"] == used:
                used = new
                save_token(self.path, {**current, "refresh_token": new})
        expires = reply.get("expires_in")
        expires = expires if isinstance(expires, int) else 3600
        self._access = (value, self.clock() + max(0, expires - 60), used)
        return value

    def recent(self, token):
        """直近の再生を、古い順の [(再生した時刻, 曲名, アーティスト, アルバム, 曲の長さ)] で返す。"""
        headers = {"Authorization": f"Bearer {self.access_token(token)}"}
        status, body = self._json("GET", RECENT_URL, headers)
        if status == 401:
            self._access = ("", 0.0, "")
        if status != 200:
            hint = " (アプリの利用者の登録と、Premium の契約を確認してください)" if status == 403 else ""
            raise SpotifyError(f"再生を取得できません (HTTP {status}){hint}")
        items = body.get("items")
        if not isinstance(items, list):
            raise SpotifyError("Spotify の返事の形が違います")
        found = set()
        for item in items:
            try:
                played = dt.datetime.fromisoformat(item["played_at"].replace("Z", "+00:00")).timestamp()
                track = item["track"]
                if track.get("type", "track") != "track":
                    continue
                album = track.get("album") or {}
                found.add((played, str(track["name"]), str(track["artists"][0]["name"]), str(album.get("name") or ""),
                           int(track["duration_ms"]) / 1000))
            except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
                raise SpotifyError("Spotify の返事の形が違います") from None
        return sorted(found)


def entries_from(plays, clean=clean_text):
    """recent() の結果を、取り込む形にする。"""
    entries, previous = [], None
    for played, title, artist, album, duration in plays:
        gap = played - previous if previous is not None else None
        previous = played
        title, artist, album = clean(title), clean(artist), clean(album)
        if not title or not artist or not 0 < duration <= MAX_LENGTH:
            continue
        length = duration if gap is None else min(duration, gap)
        if length >= 1:
            entries.append(Entry(played - length, played, title, artist, album, SPOTIFY_API, round(duration)))
    return entries


class Sync:
    def __init__(self, store, client, clean=clean_text):
        self.store = store
        self.client = client
        self.clean = clean
        self.last_sync = None
        self.error = ""
        self.imported = 0
        self.rejected = ""  # 使えないと分かった認可。認可し直すまで、問い合わせない

    def status(self):
        try:
            token = load_token(self.client.path)
        except SpotifyError as e:
            return {"enabled": True, "imported": self.imported, "error": str(e), "lastSync": None, "expiresAt": None}
        if not token:
            return {"enabled": False}
        return {
            "enabled": True, "imported": self.imported, "error": self.error,
            "lastSync": int(self.last_sync * 1000) if self.last_sync else None,
            "expiresAt": int((token["authorized_at"] + LIFETIME) * 1000),
        }

    async def step(self, now):
        """1 回取りに行く。取り込んだ件数を返す。認可が無ければ何もしない。"""
        token = load_token(self.client.path)
        if not token:
            return 0
        if token["refresh_token"] == self.rejected:
            raise SpotifyError(REAUTHORIZE)
        try:
            plays = await asyncio.to_thread(self.client.recent, token)
        except SpotifyError as e:
            if str(e) == REAUTHORIZE:
                self.rejected = token["refresh_token"]
            raise
        entries = entries_from(plays, self.clean)
        result = import_entries(self.store, entries)
        for entry in entries:
            self.store.db.execute(
                "UPDATE tracks SET duration=? WHERE key=? AND duration=0",
                (entry.duration, track_key(entry.title, entry.artist)))
        self.last_sync = now
        self.error = ""
        self.imported += result["imported"]
        if result["imported"]:
            log.info("imported %s plays from Spotify", result["imported"])
        return result["imported"]

    async def run(self, interval=INTERVAL):
        while True:
            wait = interval
            try:
                await self.step(time.time())
            except SpotifyError as e:
                if str(e) != self.error:
                    log.warning("Spotify: %s", e)
                self.error = str(e)
                wait = max(interval, e.retry_after)
            except Exception:  # 1 回の失敗で、止めない
                self.error = "取り込みに失敗しました (サーバのログを確認してください)"
                log.exception("Spotify sync failed")
            await asyncio.sleep(wait)


def token_path(data_dir):
    return os.path.join(data_dir, TOKEN_FILE)


def check(path, sender=send, out=print):
    """保存した認可で読めるかを確かめる。何も記録しない。"""
    try:
        token = load_token(path)
        if not token:
            out("Spotify の認可がありません。tools/spotify_auth.py で認可してください。")
            return 1
        plays = Spotify(path, sender).recent(token)
    except SpotifyError as e:
        out(f"接続できません: {e}")
        return 1
    out(f"接続できました。取得できた最近の再生: {len(plays)} 件")
    for played, title, artist, _, duration in plays[-3:]:
        out(f"  {time.strftime('%m/%d %H:%M:%S', time.localtime(played))}  ({duration:.0f} 秒)  {artist} / {title}")
    until = token["authorized_at"] + LIFETIME
    out(f"認可の期限 (約): {time.strftime('%Y-%m-%d', time.localtime(until))}")
    return 0


def main(argv, env=os.environ, stdin=None, sender=send, out=print):
    path = token_path(env.get("DATA_DIR", "/data"))
    if argv == ["--check"]:
        return check(path, sender, out)
    if argv == ["--set-token"]:
        try:
            token = check_token(json.loads((stdin or sys.stdin).read(10_000)))
        except (ValueError, SpotifyError):
            out("認可の内容を読めません。何も保存していません。")
            return 1
        save_token(path, token)
        out("認可を保存しました。")
        return check(path, sender, out)
    if argv == ["--disconnect"]:
        try:
            os.remove(path)
        except FileNotFoundError:
            out("保存した認可はありません。")
            return 0
        out("保存した認可を消しました。取り込んだ記録は残っています。")
        return 0
    out(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
