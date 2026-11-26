"""ジャケット画像の保存と、ジャンルの取得。

画像は、Agent が送ってきたもの (data URI または https の URL) を、手元のフォルダに保存する。
WebNowPlaying や Windows はジャンルを教えないので、iTunes Search API で曲名とアーティスト名を調べる。
調べると、曲名とアーティスト名が Apple へ送られる。止めるときは環境変数 GENRE_LOOKUP=off。
"""
import asyncio
import base64
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import struct
import time
import unicodedata
import urllib.parse

log = logging.getLogger("nowplaying.enrich")

MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
MAX_REDIRECTS = 3
LOOKUP_INTERVAL = 4.0  # iTunes Search API は 1 分に 20 回ほどが目安
USER_AGENT = "Nowplaying-Server/1.0"
COVER_NAME_RE = re.compile(r"^[0-9a-f]{32}\.(jpg|png|webp)$")


# ---- 画像 ----
def image_info(data):
    """(拡張子, 幅, 高さ) を返す。JPEG / PNG / WebP 以外や、壊れたものは None。"""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return ("png", w, h) if w and h else None
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    return None
                marker = data[i + 1]
                if marker == 0xFF:
                    i += 1
                    continue
                if marker == 0x01 or 0xD0 <= marker <= 0xD9:
                    i += 2
                    continue
                length = struct.unpack(">H", data[i + 2:i + 4])[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return ("jpg", w, h) if w and h else None
                i += 2 + length
            return None
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8X":
                w = 1 + int.from_bytes(data[24:27], "little")
                h = 1 + int.from_bytes(data[27:30], "little")
            elif kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
                w, h = (v & 0x3FFF for v in struct.unpack("<HH", data[26:30]))
            elif kind == b"VP8L" and data[20] == 0x2F:
                bits = int.from_bytes(data[21:25], "little")
                w, h = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            else:
                return None
            return ("webp", w, h) if w and h else None
    except (struct.error, IndexError):
        return None
    return None


def save_cover(directory, data):
    """画像を中身の指紋の名前で保存して (ファイル名, 短い辺の長さ) を返す。画像でなければ None。"""
    info = image_info(data)
    if info is None or len(data) > MAX_IMAGE_BYTES:
        return None
    ext, w, h = info
    name = f"{hashlib.sha256(data).hexdigest()[:32]}.{ext}"
    path = os.path.join(directory, name)
    if not os.path.exists(path):
        temp = f"{path}.tmp"
        with open(temp, "wb") as f:
            f.write(data)
        os.replace(temp, path)
    return name, min(w, h)


def decode_data_uri(uri):
    try:
        return base64.b64decode(uri.split(",", 1)[1], validate=True)
    except (ValueError, IndexError):
        return b""


# ---- 外への通信 ----
class FetchError(Exception):
    pass


def public_address(host, port):
    """名前を解決して、インターネット上のアドレスだけを返す。内側のアドレスには接続しない。"""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise FetchError(f"cannot resolve {host}: {e}") from e
    addresses = [item[4][0] for item in found]
    if not addresses or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise FetchError(f"refusing non-public address for {host}")
    # IPv6 の経路が無いコンテナもあるので、IPv4 を先に使う
    return sorted(addresses, key=lambda a: ":" in a)[0]


class _PinnedConnection(http.client.HTTPSConnection):
    """確認したアドレスへ、そのまま接続する (確認と接続のあいだで名前の指す先が変わらないように)。"""

    def __init__(self, host, address, **kwargs):
        super().__init__(host, **kwargs)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch(url, limit, timeout=8):
    """https の URL を取得する。転送先も毎回確認する。"""
    for _ in range(MAX_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise FetchError("only plain https URLs are allowed")
        try:
            port = parts.port or 443
        except ValueError as e:
            raise FetchError("bad port") from e
        address = public_address(parts.hostname, port)
        conn = _PinnedConnection(
            parts.hostname, address, port=port, timeout=timeout, context=ssl.create_default_context()
        )
        try:
            path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += "?" + urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=-._~?")
            conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            res = conn.getresponse()
            if res.status in (301, 302, 303, 307, 308):
                location = res.getheader("Location")
                if not location:
                    raise FetchError("redirect without location")
                url = urllib.parse.urljoin(url, location)
                continue
            if res.status != 200:
                raise FetchError(f"HTTP {res.status}")
            data = res.read(limit + 1)
            if len(data) > limit:
                raise FetchError("response too large")
            return data
        except (OSError, http.client.HTTPException, UnicodeError) as e:
            raise FetchError(str(e)) from e
        finally:
            conn.close()
    raise FetchError("too many redirects")


# ---- 曲の照合 ----
BRACKETS_RE = re.compile(r"[(\[{【〈《].*?[)\]}】〉》]")
# 日本の動画の題名では、曲名がかぎかっこに入ることが多い
QUOTED_RE = re.compile(r"[「『](.+?)[」』]")
FEAT_RE = re.compile(r"\b(?:feat|ft|featuring)\b\.?.*$", re.IGNORECASE)
CHANNEL_RE = re.compile(r"(?:\s*-\s*topic|vevo|official(?:\s+(?:channel|youtube channel))?|公式(?:チャンネル)?)\s*$", re.IGNORECASE)
VIDEO_RE = re.compile(r"(?:official\s*)?(?:music\s*video|lyric\s*video|\bmv\b|\bpv\b)", re.IGNORECASE)
ARTIST_SPLIT_RE = re.compile(r"[,、&＆×/／・;；|]|\s+(?:x|and|with|vs\.?)\s+|\b(?:feat|ft|featuring)\b\.?|[()\[\]（）【】]|cv[.:：]", re.IGNORECASE)


def squash(text):
    """比べるための形。記号と空白を除いて、小文字にする。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in text if c.isalnum())


def simple_title(title):
    title = unicodedata.normalize("NFKC", title)
    stripped = BRACKETS_RE.sub(" ", title)
    stripped = FEAT_RE.sub("", VIDEO_RE.sub(" ", stripped)).strip()
    return stripped or title.strip()


def simple_artist(artist):
    return CHANNEL_RE.sub("", unicodedata.normalize("NFKC", artist)).strip() or artist.strip()


def artist_parts(artist):
    return {p for p in (squash(x) for x in ARTIST_SPLIT_RE.split(simple_artist(artist))) if len(p) >= 2}


def artists_match(a, b):
    left, right = artist_parts(a), artist_parts(b)
    return any(x == y or (min(len(x), len(y)) >= 4 and (x in y or y in x)) for x in left for y in right)


def titles_match(a, b):
    x, y = squash(simple_title(a)), squash(simple_title(b))
    if not x or not y:
        return False
    if x == y:
        return True
    # 「曲名 - Remastered」「曲名 - Instrumental」のような後ろの説明は除いて比べる
    head_a = squash(simple_title(a).split(" - ")[0])
    head_b = squash(simple_title(b).split(" - ")[0])
    return bool(head_a) and head_a == head_b


def candidates(title, artist):
    """調べる (曲名, アーティスト) の組。動画サイトの「アーティスト - 曲名」にも対応する。"""
    pairs = [(title, artist)]
    pairs.extend((inner, artist) for inner in QUOTED_RE.findall(unicodedata.normalize("NFKC", title)))
    plain = simple_title(title)
    for dash in (" - ", " – ", " — ", " / ", "／"):
        if dash in plain:
            left, right = (s.strip() for s in plain.split(dash, 1))
            if artists_match(left, artist):
                pairs.append((right, artist))
            elif artists_match(right, artist):
                pairs.append((left, artist))
    return pairs


def pick_result(results, title, artist, album=""):
    """検索結果から、曲名とアーティストの両方が合うものを選ぶ。合うものが無ければ None。"""
    best = None
    for item in results:
        name, who = item.get("trackName") or "", item.get("artistName") or ""
        for want_title, want_artist in candidates(title, artist):
            if titles_match(want_title, name) and artists_match(want_artist, who):
                score = (
                    squash(item.get("collectionName") or "") == squash(album) and bool(album),
                    squash(name) == squash(want_title),
                )
                if best is None or score > best[0]:
                    best = (score, item)
    return best[1] if best else None


def itunes_search(title, artist, album, country="JP", lang="ja_jp", fetcher=fetch):
    """合う曲があれば {genre, artwork, album} を返す。無ければ None。通信の失敗は FetchError。"""
    terms = []
    for want_title, want_artist in reversed(candidates(title, artist)):
        parts = [p for p in ARTIST_SPLIT_RE.split(simple_artist(want_artist)) if p and p.strip()]
        first = parts[0].strip() if parts else ""
        terms.append(f"{first} {simple_title(want_title)}".strip())
    for index, term in enumerate(dict.fromkeys(terms)):
        if index:
            time.sleep(LOOKUP_INTERVAL)
        query = urllib.parse.urlencode(
            {"term": term[:200], "country": country, "lang": lang, "media": "music", "entity": "song", "limit": 15}
        )
        data = fetcher(f"https://itunes.apple.com/search?{query}", MAX_JSON_BYTES)
        try:
            results = json.loads(data.decode("utf-8")).get("results", [])
        except (ValueError, AttributeError, UnicodeError) as e:
            raise FetchError("bad response") from e
        item = pick_result([r for r in results if isinstance(r, dict)], title, artist, album)
        if item:
            artwork = str(item.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
            return {
                "genre": str(item.get("primaryGenreName") or ""),
                "artwork": artwork,
                "album": str(item.get("collectionName") or ""),
            }
    return None


class Enricher:
    """裏で 1 曲ずつ処理する。通信は別のスレッド、記録の読み書きはイベントループで行う。"""

    def __init__(self, store, cover_dir, lookup=True, country="JP", lang="ja_jp", fetcher=fetch, clean=str):
        self.store = store
        self.cover_dir = cover_dir
        self.lookup = lookup
        self.country = country
        self.lang = lang
        self.fetcher = fetcher
        self.clean = clean

    async def download_cover(self, url):
        data = await asyncio.to_thread(self.fetcher, url, MAX_IMAGE_BYTES)
        return save_cover(self.cover_dir, data)

    async def step(self, now=None):
        """1 件処理する。したことを返す ("cover" / "lookup" / None)。"""
        now = time.time() if now is None else now
        row = self.store.next_cover_download()
        if row is not None:
            try:
                saved = await self.download_cover(row["cover_url"])
                if saved is None:
                    raise FetchError("not an image")
                self.store.set_cover(row["id"], *saved)
            except (FetchError, OSError) as e:
                log.warning("cover download failed (track %s): %s", row["id"], e)
                self.store.cover_failed(row["id"])
            return "cover"
        if not self.lookup:
            return None
        row = self.store.next_lookup(now)
        if row is None:
            return None
        try:
            found = await asyncio.to_thread(
                itunes_search, row["title"], row["artist"], row["album"], self.country, self.lang, self.fetcher
            )
        except FetchError as e:
            log.warning("genre lookup failed (track %s): %s", row["id"], e)
            self.store.lookup_failed(row["id"], now)
            return "lookup"
        if not found:
            self.store.lookup_finished(row["id"], now)
            return "lookup"
        cover = None
        if found["artwork"] and (not row["cover"] or row["cover_px"] < 300):
            try:
                cover = await self.download_cover(found["artwork"])
            except (FetchError, OSError) as e:
                log.warning("artwork download failed (track %s): %s", row["id"], e)
        self.store.lookup_finished(
            row["id"], now, genre=self.clean(found["genre"]), cover=cover, album=self.clean(found["album"])
        )
        return "lookup"

    async def run(self, interval=LOOKUP_INTERVAL):
        while True:
            try:
                await self.step()
            except Exception:  # 1 曲の失敗で、全体を止めない
                log.exception("enrich step failed")
            await asyncio.sleep(interval)
