"""Apple から取り寄せたデータ (Apple Media Services の情報) から、Apple Music の再生を読む。取り込むのは importer.py。

1 回ごとの再生は「Apple Music Play Activity.csv」にある。このファイルにはアーティスト名が無いことがあるので、
同じ取り寄せの中の、ライブラリと、再生の一覧 (「アーティスト - 曲名」の形) から調べる。
アーティストが 1 人に決まらない再生は取り込まない (違う人の曲として数えないため)。

列について Apple の公式な説明は無く、公開されている解析プログラムを参考にしている。
必要な列が無いときは、読んだファイルにある列の名前を出して止まる。
曲、アルバム、アーティスト、時刻、聴いた長さ、曲の長さ以外の項目 (端末の情報や IP アドレスなど) は使わない。
"""
import collections
import csv
import datetime as dt
import io
import json
import re
import unicodedata
import zipfile

from clean import clean_text

PLAY = "play"
# ファイル名の終わり (小文字) と、その中身
NAMES = (
    ("apple music play activity.csv", PLAY),
    ("apple music - play history daily tracks.csv", "daily"),
    ("apple music - track play history.csv", "history"),
    ("apple music - recently played tracks.csv", "recent"),
    ("apple music library tracks.json", "library"),
)
MAX_CSV_BYTES = 1024 * 1024 * 1024
MAX_NESTED_BYTES = 600 * 1024 * 1024
MAX_DEPTH = 3
DEFAULT_OFFSET = 9 * 3600
csv.field_size_limit(10 * 1024 * 1024)

# start は UTC の秒。ms は聴いた長さ、media_ms は曲の長さ (分からなければ 0)
Play = collections.namedtuple("Play", "title artist album hint start ms media_ms offset")


class Unreadable(Exception):
    pass


def kind_of(name):
    base = name.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    # macOS が ZIP に足す「._」で始まるファイルは、中身が別なので読まない
    if base.startswith("._"):
        return None
    return next((kind for ending, kind in NAMES if base.endswith(ending)), None)


def _column(name):
    return " ".join(str(name).split()).casefold()


def _kind_of_header(header):
    """名前で分からない CSV (標準入力など) を、列の名前で見分ける。"""
    columns = {_column(x) for x in header}
    if "play duration milliseconds" in columns and "song name" in columns:
        return PLAY
    if "track description" in columns:
        return "daily" if "date played" in columns else "recent"
    return None


def _norm(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _number(value):
    try:
        return int(float(value))
    except (ValueError, TypeError, OverflowError):
        return None


def _time(value):
    """ISO 8601 の時刻を、UTC の秒にする。読めなければ None。"""
    try:
        at = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=dt.timezone.utc)
        return at.timestamp()
    except (ValueError, OverflowError, AttributeError):
        return None


class History:
    """読んだファイルをためて、再生の一覧にする。"""

    def __init__(self):
        self.used = []  # (ファイル名, 件数)
        self.found = False  # Apple のファイルが 1 つでもあったか
        self.rows = []
        self.skipped = collections.Counter()
        self._has_play = False
        # 曲名からアーティストを調べるための表。値は {比べる形: 表示する名前}
        self._by_album = collections.defaultdict(dict)
        self._by_day = collections.defaultdict(dict)
        self._by_title = collections.defaultdict(dict)

    # ---- 読み込み ----
    def add_zip(self, data, name, depth=0):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for member in sorted(archive.infolist(), key=lambda m: m.filename):
                    self._add_member(archive, member, depth)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as e:
            raise Unreadable(f"{name}: ZIP を読めません ({e})") from e

    def _add_member(self, archive, member, depth):
        base = member.filename.rsplit("/", 1)[-1].casefold()
        kind = kind_of(member.filename)
        if kind:
            if member.file_size > MAX_CSV_BYTES:
                raise Unreadable(f"{member.filename} が大きすぎます")
            if kind == "library":
                self._add_library(member.filename, archive.read(member))
            else:
                with archive.open(member) as raw:
                    self._add_csv(member.filename, raw, kind)
        elif base.endswith(".zip") and ("apple" in base or "media" in base) and not base.startswith("._"):
            # 取り寄せた ZIP の中に、さらに ZIP が入っていることがある
            if depth >= MAX_DEPTH or member.file_size > MAX_NESTED_BYTES:
                if "music" not in base and "media" not in base:
                    return
                raise Unreadable(f"{member.filename} を開けません (深すぎるか、大きすぎます)")
            self.add_zip(archive.read(member), member.filename, depth + 1)

    def add_file(self, name, data):
        """ZIP でないファイル。Apple のファイルなら読んで True を返す。"""
        kind = kind_of(name)
        if kind is None:
            first = data[:65536].split(b"\n", 1)[0].decode("utf-8-sig", "replace")
            if first.lstrip().startswith(("{", "[")):
                return False
            try:
                kind = _kind_of_header(next(csv.reader([first]), []))
            except csv.Error:
                return False
        if kind is None:
            return False
        if kind == "library":
            self._add_library(name, data)
        else:
            self._add_csv(name, io.BytesIO(data), kind)
        return True

    def _add_csv(self, name, raw, kind):
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
        try:
            reader = csv.reader(text)
            header = next(reader, [])
            columns = {_column(x): index for index, x in enumerate(header)}
            read = {PLAY: self._read_plays, "daily": self._read_descriptions,
                    "recent": self._read_descriptions, "history": self._read_descriptions}[kind]
            count = read(name, header, columns, reader)
        except csv.Error as e:
            raise Unreadable(f"{name}: CSV を読めません ({e})") from e
        finally:
            text.detach()
        self.found = True
        self.used.append((name, count))

    def _read_plays(self, name, header, columns, reader):
        times = [c for c in ("event start timestamp", "event end timestamp") if c in columns]
        missing = [c for c in ("song name", "play duration milliseconds") if c not in columns]
        if missing or not times:
            lack = missing + ([] if times else ["event start timestamp"])
            raise Unreadable(f"{name}: 必要な列がありません: {', '.join(lack)}\n"
                             f"このファイルにある列: {', '.join(header)}")
        self._has_play = True

        def value(row, *names):
            for column in names:
                index = columns.get(column)
                if index is not None and index < len(row) and row[index].strip():
                    return row[index].strip()
            return ""

        count = 0
        for row in reader:
            count += 1
            # 再生の始まりや歌詞の表示も 1 行になるので、終わりの記録だけを数える
            if "event type" in columns and value(row, "event type").upper() != "PLAY_END":
                self.skipped["event"] += 1
                continue
            title = clean_text(value(row, "song name"))
            if not title or value(row, "media type").upper() not in ("", "AUDIO"):
                self.skipped["not_music"] += 1
                continue
            ms = _number(value(row, "play duration milliseconds"))
            media = max(0, _number(value(row, "media duration in milliseconds")) or 0)
            if ms is None or ms < 0:
                self.skipped["invalid"] += 1
                continue
            if media and ms > media * 1.25:
                ms = media  # 曲より大幅に長い値は、曲の長さにする
            start = _time(value(row, "event start timestamp"))
            if start is None:
                end = _time(value(row, "event end timestamp"))
                start = None if end is None else end - ms / 1000
            if start is None:
                self.skipped["invalid"] += 1
                continue
            offset = _number(value(row, "utc offset in seconds"))
            self.rows.append(Play(
                title, clean_text(value(row, "artist name")),
                clean_text(value(row, "album name", "container album name")),
                clean_text(value(row, "container artist name")), start, ms, media,
                offset if offset is not None and abs(offset) <= 86400 else DEFAULT_OFFSET,
            ))
        return count

    def _read_descriptions(self, name, header, columns, reader):
        """「アーティスト - 曲名」の形の列を持つ一覧から、曲名とアーティストの組を覚える。"""
        described = columns.get("track description", columns.get("track name"))
        if described is None:
            return 0
        dated = columns.get("date played")
        count = 0
        for row in reader:
            count += 1
            if described >= len(row):
                continue
            artist, separator, title = row[described].partition(" - ")
            artist, title = clean_text(artist), clean_text(title)
            if not separator or not artist or not title:
                continue
            self._by_title[_norm(title)].setdefault(_norm(artist), artist)
            if dated is not None and dated < len(row):
                day = re.sub(r"\D", "", row[dated])
                if len(day) == 8:
                    self._by_day[(day, _norm(title))].setdefault(_norm(artist), artist)
        return count

    def _add_library(self, name, data):
        try:
            items = json.loads(data.decode("utf-8-sig"))
        except (ValueError, UnicodeError, RecursionError) as e:
            raise Unreadable(f"{name}: JSON を読めません") from e
        if not isinstance(items, list):
            raise Unreadable(f"{name}: ライブラリの形式ではありません")
        for item in items:
            if not isinstance(item, dict):
                continue
            title, artist = clean_text(item.get("Title")), clean_text(item.get("Artist"))
            if not title or not artist:
                continue
            self._by_title[_norm(title)].setdefault(_norm(artist), artist)
            album = clean_text(item.get("Album"))
            if album:
                self._by_album[(_norm(title), _norm(album))].setdefault(_norm(artist), artist)
        self.found = True
        self.used.append((name, len(items)))

    # ---- 再生の一覧 ----
    def _artist(self, play):
        if play.artist:
            return play.artist
        title = _norm(play.title)
        # 絞り込める順に調べる: 曲とアルバム、その日の再生、曲名だけ
        searches = []
        if play.album:
            searches.append(self._by_album.get((title, _norm(play.album))))
        days = {dt.datetime.fromtimestamp(play.start + shift, dt.timezone.utc).strftime("%Y%m%d")
                for shift in (0, play.offset)}
        same_day = {}
        for day in sorted(days):
            same_day.update(self._by_day.get((day, title), {}))
        searches.append(same_day)
        searches.append(self._by_title.get(title))
        for candidates in searches:
            if candidates and len(candidates) == 1:
                return next(iter(candidates.values()))
        # 同じ曲名の人が複数いるときは、再生した場所のアーティスト名と一致する人にする
        return (self._by_title.get(title) or {}).get(_norm(play.hint), "") if play.hint else ""

    def plays(self):
        """アーティストが分かった再生を返す。分からないものは skipped に数える。"""
        if self.found and not self._has_play:
            raise Unreadable("「Apple Music Play Activity.csv」がありません。取り寄せた ZIP をそのまま指定してください。")
        out = []
        for play in self.rows:
            try:
                artist = self._artist(play)
            except (OverflowError, OSError, ValueError):
                self.skipped["invalid"] += 1
                continue
            if artist:
                out.append(play._replace(artist=artist))
            else:
                self.skipped["no_artist"] += 1
        return out
