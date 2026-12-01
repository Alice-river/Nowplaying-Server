"""SoundCloud に開示を請求して届くデータ (play-history.csv) から、再生を読む。取り込むのは importer.py。

届くのは、再生した時刻 (UTC)、曲名、曲のページの URL だけで、アーティスト名と長さは無い。
  聴いた長さ    次の曲が始まるまで。長くても 4 分 (推定)
  アーティスト  曲の公開情報 (oEmbed) にある投稿者名。曲の URL が SoundCloud に送られる。
                削除や非公開で分からない曲は、URL にあるアカウント名
ZIP のほかのファイル (ログインの記録など) は読まない。
"""
import collections
import csv
import datetime as dt
import io
import json
import os
import re
import time
import urllib.parse
import zipfile

from clean import clean_cover, clean_text
from enrich import FetchError, fetch

MEMBER = "play-history.csv"
COLUMNS = ("play_time", "track_title", "track_url")
URL_RE = re.compile(r"^https://soundcloud\.com/([^/?#\s]+)/[^?#\s]+$")
ARTWORK_RE = re.compile(r"^https://[a-z0-9-]+\.sndcdn\.com/")
MAX_LENGTH = 240  # 聴いた長さの推定の上限 (秒)
MAX_CSV_BYTES = 50 * 1024 * 1024

OEMBED = "https://soundcloud.com/oembed"
LOOKUP_GAP = 0.5  # 問い合わせの間隔 (秒)
RETRY_WAITS = (2, 10, 30)
GIVE_UP_AFTER = 5  # 続けて調べられないときは、やめる
FORBIDDEN_LIMIT = 10  # 非公開の曲は 403。続くときは、こちらが断られているとみなしてやめる
SAVE_EVERY = 25

# start は UTC の秒。seconds は聴いた長さの推定
Play = collections.namedtuple("Play", "title url start seconds")


class Unreadable(Exception):
    pass


class LookupFailed(Exception):
    pass


def is_history(data):
    """この CSV が、SoundCloud の再生履歴か (列の名前で見分ける)。"""
    first = data[:4096].split(b"\n", 1)[0].decode("utf-8-sig", "replace")
    return {x.strip().strip('"').casefold() for x in first.split(",")} >= set(COLUMNS)


class History:
    """読んだファイルをためて、再生の一覧にする。"""

    def __init__(self):
        self.used = []  # (ファイル名, 件数)
        self.skipped = collections.Counter()
        self._rows = {}  # (開始時刻, URL) -> 曲名

    def add_zip(self, data, name):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for member in archive.infolist():
                    if member.filename.rsplit("/", 1)[-1].casefold() != MEMBER:
                        continue
                    if member.file_size > MAX_CSV_BYTES:
                        raise Unreadable(f"{member.filename} が大きすぎます")
                    content = archive.read(member)
                    if not is_history(content):
                        raise Unreadable(f"{member.filename}: 必要な列がありません: {', '.join(COLUMNS)}")
                    self.add_csv(member.filename, content)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as e:
            raise Unreadable(f"{name}: ZIP を読めません ({e})") from e

    def add_csv(self, name, data):
        count = 0
        try:
            reader = csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"), newline=""))
            header = [x.strip().casefold() for x in next(reader, [])]
            at, title_at, url_at = (header.index(column) for column in COLUMNS)
            for row in reader:
                if not row:
                    continue
                count += 1
                try:
                    start = dt.datetime.strptime(row[at].strip(), "%Y-%m-%d %H:%M:%S UTC")
                    start = start.replace(tzinfo=dt.timezone.utc).timestamp()
                    url = row[url_at].strip()
                    title = clean_text(row[title_at])
                except (ValueError, IndexError, OverflowError):
                    self.skipped["invalid"] += 1
                    continue
                if len(url) > 500 or not URL_RE.match(url):
                    self.skipped["invalid"] += 1
                elif (start, url) in self._rows:
                    self.skipped["duplicate"] += 1
                else:
                    self._rows[(start, url)] = title
        except (csv.Error, ValueError) as e:
            raise Unreadable(f"{name}: CSV を読めません ({e})") from e
        self.used.append((name, count))

    def plays(self):
        """古い順の再生。長さは、次の再生が始まるまで (長くても MAX_LENGTH)。"""
        rows = sorted(self._rows.items(), key=lambda item: item[0][0])
        out = []
        for index, ((start, url), title) in enumerate(rows):
            seconds = MAX_LENGTH
            if index + 1 < len(rows):
                seconds = min(seconds, rows[index + 1][0][0] - start)
            if title:
                out.append(Play(title, url, start, seconds))
            else:
                self.skipped["not_music"] += 1
        return out


def account_name(url):
    return clean_text(urllib.parse.unquote(URL_RE.match(url).group(1)))


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(v, dict)}


def _save(path, cache):
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(temp, path)


def _ask(url, fetcher, sleep):
    """1 曲の公開情報。(中身, None) か (None, "HTTP 403" などの理由)。一時的な失敗は、待って繰り返す。"""
    query = urllib.parse.urlencode({"format": "json", "url": url})
    for wait in (*RETRY_WAITS, None):
        try:
            body = json.loads(fetcher(f"{OEMBED}?{query}", 1024 * 1024).decode("utf-8"))
            artist = clean_text(body.get("author_name"))
            artwork = clean_cover(body.get("thumbnail_url"))
            return {"artist": artist, "artwork": artwork if ARTWORK_RE.match(artwork) else ""}, None
        except FetchError as e:
            reason = str(e)
            if reason in ("HTTP 403", "HTTP 404", "HTTP 410"):
                return None, reason
        except (ValueError, UnicodeError, AttributeError):
            reason = "返事を読めません"
        if wait is None:
            return None, reason
        sleep(wait)


def look_up(urls, cache_path, offline=False, fetcher=fetch, sleep=time.sleep, progress=None):
    """URL ごとの {"artist", "artwork", "found"} を返す。

    調べた結果は cache_path に残し、次からは問い合わせない。offline では問い合わせず、残した結果だけを使う。
    一時的な失敗で調べられない曲があるときは LookupFailed (調べられた分は残るので、もう一度実行すればよい)。
    """
    cache = _load(cache_path)
    wanted = [url for url in dict.fromkeys(urls) if url not in cache]
    failed, failures, forbidden, unsaved = [], 0, 0, 0
    held = {}  # 403 の曲。断られていないと分かってから、結果を残す
    if not offline:
        try:
            for index, url in enumerate(wanted):
                if index:
                    sleep(LOOKUP_GAP)
                found, reason = _ask(url, fetcher, sleep)
                if reason == "HTTP 403":
                    forbidden += 1
                    held[url] = {"artist": "", "artwork": ""}
                    if forbidden >= FORBIDDEN_LIMIT:
                        raise LookupFailed("SoundCloud に断られているようです (HTTP 403 が続きます)")
                    continue
                forbidden = 0
                cache.update(held)
                held.clear()
                if found or reason in ("HTTP 404", "HTTP 410"):
                    cache[url] = found or {"artist": "", "artwork": ""}
                    failures = 0
                    unsaved += 1
                else:
                    failed.append(reason)
                    failures += 1
                    if failures >= GIVE_UP_AFTER:
                        raise LookupFailed(f"SoundCloud に問い合わせられません ({reason})")
                if unsaved >= SAVE_EVERY:
                    _save(cache_path, cache)
                    unsaved = 0
                    if progress:
                        progress(index + 1, len(wanted))
            cache.update(held)
        finally:
            if wanted:
                _save(cache_path, cache)
        if failed:
            raise LookupFailed(f"{len(failed)} 曲を調べられませんでした ({failed[-1]})")
    out = {}
    for url in dict.fromkeys(urls):
        saved = cache.get(url, {})
        artist = clean_text(saved.get("artist"))
        artwork = clean_cover(saved.get("artwork"))
        out[url] = {
            "artist": artist or account_name(url),
            "artwork": artwork if ARTWORK_RE.match(artwork) else "",
            "found": bool(artist),
        }
    return out
