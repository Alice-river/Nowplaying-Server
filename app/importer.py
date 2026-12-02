"""Spotify、Apple Music、SoundCloud から取り寄せた再生履歴を、記録に取り込む (Spotify の API からの取得 spotify.py も、ここを通して足す)。

使い方 (データのあるサーバで):
  python importer.py [--dry-run] [--include-private] [--no-lookup] [--data /data] <ZIP か JSON か CSV> ...
  「-」を指定すると、標準入力の ZIP か JSON か CSV を読む。

対応する形式
  Apple Music             Apple Music Play Activity.csv と、アーティストを調べるためのファイル (apple.py)
  SoundCloud              play-history.csv。長さは推定し、投稿者名は SoundCloud に問い合わせる (soundcloud.py)
  Spotify (どちらも、時刻は再生が「終わった」時刻で UTC)
    拡張ストリーミング履歴   Streaming_History_Audio_*.json、endsong_*.json   (ts, ms_played)
    アカウントデータ         StreamingHistory_music_*.json、StreamingHistory*.json   (endTime は分まで, msPlayed)

取り込まないもの
  曲名やアーティスト名の無いもの (ポッドキャストなど)、1 秒未満、プライベートセッション (Spotify。指定で含められる)、
  すでに取り込んだもの、Agent が記録した時間と半分より多く重なるもの (二重に数えないため)。
曲、アーティスト、アルバム、時刻、聴いた長さ以外の項目 (IP アドレスなど) は保存しない。
"""
import argparse
import bisect
import collections
import datetime as dt
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import zipfile

import apple
import soundcloud
from clean import clean_text
from store import SCHEMA, Store, track_key

SOURCE = "Spotify"
APPLE = "apple"  # Apple から取り寄せた履歴
APPLE_SOURCE = "Apple Music"
ESTIMATE = "lastfm"  # 聴いた長さが推定の取り込み (以前の Last.fm からの分)
SPOTIFY_API = "spotify-api"  # Spotify の API からの取り込み (長さは推定)
ESTIMATES = (ESTIMATE, SPOTIFY_API)
SOUNDCLOUD = "soundcloud"  # SoundCloud から取り寄せた履歴 (長さは推定)
SOURCES = {APPLE: APPLE_SOURCE, SOUNDCLOUD: "SoundCloud"}  # 形式でソース名が決まるもの
# 実際の長さが分かる形式と、定期取得の推定。SoundCloud の推定は、これらと同じ時間なら足さない
BEFORE_SOUNDCLOUD = ("extended", "basic", APPLE, *ESTIMATES)
MEMBER_RE = re.compile(
    r"(^|/)(Streaming_History_Audio[^/]*|endsong[^/]*|StreamingHistory(_music)?_?\d*)\.json$", re.IGNORECASE
)
ZIP_MAGIC = b"PK\x03\x04"
MIN_MS = 1000
MAX_MS = 24 * 3600 * 1000
MAX_MEMBER_BYTES = 200 * 1024 * 1024
LIVE_PADDING = 30  # Agent の記録の前後に足す余裕 (秒)
SAME_PLAY_END = 90  # 形式の違う履歴で、同じ再生とみなす終了時刻のずれ (秒)
SAME_PLAY_LENGTH = 5
BATCH = 500
OLDEST = dt.datetime(2006, 1, 1, tzinfo=dt.timezone.utc).timestamp()

# duration は曲の長さ (秒)。分からなければ 0。ref は曲のページの URL (SoundCloud)
Entry = collections.namedtuple("Entry", "start end title artist album format duration ref", defaults=(0, ""))


class ImportFailed(Exception):
    pass


def documents(name, data):
    """(ファイル名, JSON の中身) を返す。ZIP なら、対応する名前の中身だけ。"""
    if data[:4] == ZIP_MAGIC:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = [m for m in archive.infolist() if MEMBER_RE.search(m.filename)]
                for member in sorted(members, key=lambda m: m.filename):
                    if member.file_size > MAX_MEMBER_BYTES:
                        raise ImportFailed(f"{member.filename} が大きすぎます")
                    yield member.filename, _json(member.filename, archive.read(member))
        except zipfile.BadZipFile as e:
            raise ImportFailed(f"{name}: ZIP を読めません ({e})") from e
    else:
        yield name, _json(name, data)


def _json(name, data):
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeError, RecursionError) as e:
        raise ImportFailed(f"{name}: JSON を読めません") from e
    if not isinstance(value, list):
        raise ImportFailed(f"{name}: 再生履歴の形式ではありません")
    return value


def parse(item, include_private=False, now=None):
    """1 件を読む。(Entry, None) か (None, 取り込まない理由) を返す。"""
    if not isinstance(item, dict):
        return None, "unknown"
    try:
        if "ms_played" in item and "ts" in item:
            kind, ms = "extended", item["ms_played"]
            end = dt.datetime.fromisoformat(str(item["ts"]).replace("Z", "+00:00"))
            title = item.get("master_metadata_track_name")
            artist = item.get("master_metadata_album_artist_name")
            album = item.get("master_metadata_album_album_name")
            private = item.get("incognito_mode") is True
        elif "msPlayed" in item and "endTime" in item:
            kind, ms = "basic", item["msPlayed"]
            end = dt.datetime.strptime(str(item["endTime"]), "%Y-%m-%d %H:%M")
            title, artist, album, private = item.get("trackName"), item.get("artistName"), "", False
        else:
            return None, "unknown"
        if end.tzinfo is None:
            end = end.replace(tzinfo=dt.timezone.utc)
        end = end.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None, "invalid"
    title, artist, album = clean_text(title), clean_text(artist), clean_text(album)
    if not title or not artist:
        return None, "not_music"
    if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms <= MAX_MS:
        return None, "invalid"
    if ms < MIN_MS:
        return None, "too_short"
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now is None else now
    if not OLDEST <= end <= now + 86400:
        return None, "invalid"
    if private and not include_private:
        return None, "private"
    return Entry(end - ms / 1000, end, title, artist, album, kind), None


def apple_entry(play, now=None):
    """Apple の再生 1 件を確かめる。(Entry, None) か (None, 取り込まない理由) を返す。"""
    if play.ms > MAX_MS:
        return None, "invalid"
    if play.ms < MIN_MS:
        return None, "too_short"
    end = play.start + play.ms / 1000
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now is None else now
    if not OLDEST <= end <= now + 86400:
        return None, "invalid"
    duration = play.media_ms / 1000 if play.media_ms <= MAX_MS else 0
    return Entry(play.start, end, play.title, play.artist, play.album, APPLE, duration), None


def soundcloud_entry(play, now=None):
    """SoundCloud の再生 1 件を確かめる。アーティストは、調べるまで URL のアカウント名にしておく。"""
    if play.seconds * 1000 < MIN_MS:
        return None, "too_short"
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now is None else now
    if not OLDEST <= play.start <= now + 86400:
        return None, "invalid"
    artist = soundcloud.account_name(play.url)
    if not artist:
        return None, "invalid"
    return Entry(play.start, play.start + play.seconds, play.title, artist, "", SOUNDCLOUD, 0, play.url), None


class Spans:
    """重なりをまとめた時間の区間。ある区間と、何秒重なるかを調べる。"""

    def __init__(self, spans):
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        self.spans = merged
        self.ends = [end for _, end in merged]

    def overlap(self, start, end):
        total = 0.0
        for index in range(bisect.bisect_right(self.ends, start), len(self.spans)):
            low, high = self.spans[index]
            if low >= end:
                break
            total += min(end, high) - max(start, low)
        return total


def entry_key(entry):
    if entry.format == ESTIMATE:
        # Last.fm は聴いた長さが推定で、取り直すと変わることがあるので、開始時刻と曲で見分ける
        text = f"{ESTIMATE}|{entry.start:.0f}|{track_key(entry.title, entry.artist)}"
    elif entry.format == SPOTIFY_API:
        # 長さは推定で変わることがあるので、再生した時刻 (終わり) と曲で見分ける
        text = f"{SPOTIFY_API}|{entry.end:.3f}|{track_key(entry.title, entry.artist)}"
    elif entry.format == APPLE:
        # アーティストは調べて決めるので、取り直すと変わることがある。開始時刻と曲名と長さで見分ける
        text = f"{APPLE}|{entry.start:.0f}|{track_key(entry.title, '')}|{(entry.end - entry.start) * 1000:.0f}"
    elif entry.format == SOUNDCLOUD:
        # 長さは推定で、アーティストは調べて決めるので、開始時刻と曲の URL で見分ける
        text = f"{SOUNDCLOUD}|{entry.start:.0f}|{entry.ref}"
    else:
        text = f"{entry.end:.0f}|{track_key(entry.title, entry.artist)}|{(entry.end - entry.start) * 1000:.0f}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def overlapping_imports(store, entry, formats=None, track_id=None):
    """この再生と時間が重なる、取り込み済みの再生。短いほうの半分より多く重なるものを返す。"""
    rows = store.db.execute(
        "SELECT p.id, p.track_id, p.started_at, p.updated_at, i.format FROM plays p "
        "JOIN imports i ON i.play_id = p.id "
        "WHERE p.lhour BETWEEN ? AND ? AND p.started_at < ? AND p.updated_at > ?",
        (store.lhour(entry.start) - 25, store.lhour(entry.end), entry.end, entry.start),
    ).fetchall()
    found = []
    for row in rows:
        if formats and row["format"] not in formats:
            continue
        if track_id is not None and row["track_id"] != track_id:
            continue
        shared = min(entry.end, row["updated_at"]) - max(entry.start, row["started_at"])
        if shared > min(entry.end - entry.start, row["updated_at"] - row["started_at"]) / 2:
            found.append(row["id"])
    return found


def delete_imported(store, play_id):
    store.db.execute("DELETE FROM imports WHERE play_id=?", (play_id,))
    store.db.execute("DELETE FROM listens WHERE play_id=?", (play_id,))
    store.db.execute("DELETE FROM plays WHERE id=?", (play_id,))


def import_entries(store, entries, source=SOURCE):
    """記録に足して、件数を返す。何度実行しても、同じ再生は 1 回しか入らない。"""
    result = collections.Counter()
    live = Spans(
        (row[0] - LIVE_PADDING, row[1] + LIVE_PADDING)
        for row in store.db.execute(
            "SELECT started_at, updated_at FROM plays WHERE seconds > 0 "
            "AND id NOT IN (SELECT play_id FROM imports)"
        )
    )
    # 情報の多い拡張の履歴を先に入れ、同じ再生がアカウントデータにもあれば、後のほうを捨てる
    # Apple の履歴で同じ再生の記録が重なるときは、長いほうを残す
    ordered = sorted(
        entries, key=lambda e: (e.format != "extended", e.start - e.end if e.format == APPLE else 0, e.end))
    for first in range(0, len(ordered), BATCH):
        store.db.execute("BEGIN IMMEDIATE")
        try:
            for entry in ordered[first:first + BATCH]:
                result[_import_one(store, live, entry, result, source)] += 1
            store.db.execute("COMMIT")
        except BaseException:
            store.db.execute("ROLLBACK")
            raise
    return result


def _import_one(store, live, entry, result, source):
    length = entry.end - entry.start
    key = entry_key(entry)
    if store.db.execute("SELECT 1 FROM imports WHERE key=?", (key,)).fetchone():
        return "already_imported"
    if live.overlap(entry.start, entry.end) > length / 2:
        return "already_recorded"
    # 定期取得の推定は、ほかの取り込みと同じ時間なら足さない。時間で比べるので、曲名の表記が違ってもよい
    if entry.format in ESTIMATES and overlapping_imports(store, entry):
        return "already_imported"
    if entry.format == SOUNDCLOUD and overlapping_imports(store, entry, BEFORE_SOUNDCLOUD):
        return "overlaps"
    row = store.db.execute(
        "SELECT id, duration FROM tracks WHERE key=?", (track_key(entry.title, entry.artist),)
    ).fetchone()
    if entry.format == APPLE and row and overlapping_imports(store, entry, (APPLE,), row["id"]):
        return "duplicate"
    if row and store.db.execute(
        "SELECT 1 FROM plays p JOIN imports i ON i.play_id = p.id WHERE p.track_id=? AND i.format<>? "
        "AND ABS(p.updated_at - ?) <= ? AND ABS(p.seconds - ?) <= ?",
        (row[0], entry.format, entry.end, SAME_PLAY_END, length, SAME_PLAY_LENGTH),
    ).fetchone():
        return "already_imported"
    if entry.format not in (*ESTIMATES, SOUNDCLOUD):
        # 取り寄せた履歴は実際の長さなので、同じ時間の推定と入れ替える。
        # 推定は Spotify の分なので、Apple の履歴は、同じ曲の推定とだけ入れ替える
        same_track = (row["id"] if row else 0) if entry.format == APPLE else None
        for play_id in overlapping_imports(store, entry, ESTIMATES, same_track):
            delete_imported(store, play_id)
            result["replaced"] += 1
    # 曲の長さは、まだ分からない曲にだけ入れる
    duration = 0 if row and row["duration"] else entry.duration
    track_id = store.upsert_track(entry.title, entry.artist, entry.album, duration, entry.end)
    play_id = store.new_play(track_id, SOURCES.get(entry.format, source), entry.start)
    store.add_listen_rows(play_id, entry.start, entry.end)
    store.db.execute("INSERT INTO imports (key, play_id, format) VALUES (?,?,?)", (key, play_id, entry.format))
    result["seconds"] += length
    return "imported"


def read_files(paths, include_private=False, stdin=None):
    entries, skipped, used = [], collections.Counter(), []
    history = apple.History()
    clouds = soundcloud.History()
    for path in paths:
        if path == "-":
            data = (stdin or sys.stdin.buffer).read()
        else:
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                raise ImportFailed(f"{path}: 開けません ({e.strerror})") from e
        try:
            if data[:4] == ZIP_MAGIC:
                history.add_zip(data, path)
                clouds.add_zip(data, path)
            elif soundcloud.is_history(data):
                clouds.add_csv(path, data)
                continue
            elif history.add_file(path, data):
                continue
        except (apple.Unreadable, soundcloud.Unreadable) as e:
            raise ImportFailed(str(e)) from e
        for name, items in documents(path, data):
            used.append((name, len(items)))
            for item in items:
                entry, reason = parse(item, include_private)
                if entry:
                    entries.append(entry)
                else:
                    skipped[reason] += 1
    # Apple のファイルは、全部を読んでからアーティストを調べる (別々のファイルに分かれているため)
    try:
        plays = history.plays()
    except apple.Unreadable as e:
        raise ImportFailed(str(e)) from e
    for play in plays:
        entry, reason = apple_entry(play)
        if entry:
            entries.append(entry)
        else:
            skipped[reason] += 1
    # SoundCloud は、全部を読んでから長さを決める (次の再生の時刻を使うため)
    for play in clouds.plays():
        entry, reason = soundcloud_entry(play)
        if entry:
            entries.append(entry)
        else:
            skipped[reason] += 1
    return entries, skipped + history.skipped + clouds.skipped, used + history.used + clouds.used


LABELS = {
    "imported": "取り込む", "already_imported": "すでに取り込み済み", "already_recorded": "Agent の記録と重なる",
    "not_music": "曲でない (曲名なし)", "too_short": "1 秒未満", "private": "プライベートセッション",
    "invalid": "内容が正しくない", "unknown": "知らない形式",
    "event": "再生の終わり以外の記録", "no_artist": "アーティストが分からない", "duplicate": "同じ再生の重複",
    "overlaps": "ほかの取り込みと時間が重なる",
}


def set_covers(store, entries, found):
    """画像の無い曲に、SoundCloud の画像の URL を入れる。画像は、サーバが後から順に取りに行く。"""
    for entry in entries:
        artwork = found.get(entry.ref, {}).get("artwork")
        if artwork:
            store.db.execute(
                "UPDATE tracks SET cover_url=?, cover_tries=0 WHERE key=? AND cover='' AND cover_url=''",
                (artwork, track_key(entry.title, entry.artist)),
            )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Spotify、Apple Music、SoundCloud の再生履歴を取り込む")
    parser.add_argument("files", nargs="+", help="ZIP、JSON、CSV。- は標準入力")
    parser.add_argument("--data", default=os.environ.get("DATA_DIR", "/data"), help="データのフォルダ")
    parser.add_argument("--dry-run", action="store_true", help="件数を調べるだけで、何も変えない")
    parser.add_argument("--include-private", action="store_true", help="プライベートセッションの再生も取り込む")
    parser.add_argument("--no-lookup", action="store_true", help="SoundCloud の投稿者名を問い合わせない")
    args = parser.parse_args(argv)
    database = os.path.join(args.data, "nowplaying.db")
    if not os.path.isfile(database):
        print(f"記録がありません: {database}", file=sys.stderr)
        return 1
    offset = int(os.environ.get("TZ_OFFSET_HOURS", "9")) * 3600
    try:
        entries, skipped, used = read_files(args.files, args.include_private)
    except ImportFailed as e:
        print(e, file=sys.stderr)
        return 1
    if not entries:
        print("取り込める再生履歴がありませんでした。読んだファイル:", used or "なし", file=sys.stderr)
        for reason, label in LABELS.items():
            if skipped[reason]:
                print(f"  {label}: {skipped[reason]} 件", file=sys.stderr)
        return 1
    found = {}
    urls = [e.ref for e in entries if e.format == SOUNDCLOUD]
    if urls:
        offline = args.dry_run or args.no_lookup
        try:
            found = soundcloud.look_up(
                urls, os.path.join(args.data, "soundcloud-tracks.json"), offline,
                progress=lambda done, total: print(f"  投稿者名を調べています {done}/{total}", flush=True))
        except soundcloud.LookupFailed as e:
            print(f"{e}。何も取り込んでいません。時間をおいて、もう一度実行してください。", file=sys.stderr)
            return 1
        except OSError as e:
            print(f"調べた結果を保存できません: {e}", file=sys.stderr)
            return 1
        entries = [e._replace(artist=found[e.ref]["artist"]) if e.ref else e for e in entries]
    if args.dry_run:
        # 本物は読むだけにして、写しに取り込んで数える
        store = Store(":memory:", offset_seconds=offset)
        source = sqlite3.connect(database)
        try:
            source.backup(store.db)
        finally:
            source.close()
        store.db.executescript(SCHEMA)  # 写しが古い形でも読めるようにする
    else:
        store = Store(database, offset_seconds=offset)
    try:
        result = import_entries(store, entries) + skipped
        if found and not args.dry_run:
            set_covers(store, entries, found)
    finally:
        store.close()
    seconds = result.pop("seconds", 0)
    replaced = result.pop("replaced", 0)
    day = lambda t: dt.datetime.fromtimestamp(t + offset, dt.timezone.utc).date()  # noqa: E731
    print(f"ファイル {len(used)} 個、{sum(n for _, n in used)} 件を読みました")
    print(f"曲の再生: {day(min(e.end for e in entries))} 〜 {day(max(e.end for e in entries))}")
    for reason, label in LABELS.items():
        if result[reason]:
            print(f"  {label}: {result[reason]} 件")
    if replaced:
        print(f"  定期取得の推定と入れ替える: {replaced} 件")
    print(f"{'取り込める' if args.dry_run else '取り込んだ'}時間: {seconds / 3600:.1f} 時間")
    if found:
        named = sum(info["found"] for info in found.values())
        if args.dry_run and not args.no_lookup and named < len(found):
            print(f"SoundCloud の {len(found)} 曲の投稿者名は、取り込むときに問い合わせます。")
        else:
            print(f"投稿者名: SoundCloud の公開情報 {named} 曲、URL のアカウント名 {len(found) - named} 曲")
    if args.dry_run:
        print("確認だけなので、何も変えていません。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
