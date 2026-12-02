"""期間ごとの集計。

期間の種類と指定の形:
  all     (指定なし)
  year    2026
  season  2026-spring / summer / autumn / winter  (春 3〜5月、夏 6〜8月、秋 9〜11月、冬 12〜翌2月。
          冬は、12 月がある年の冬として数える)
  month   2026-11
  week    2026-W48  (月曜はじまり。ISO 8601)
  day     2026-11-26
"""
import datetime as dt
import re
from collections import defaultdict

from store import normalize_key

EPOCH = dt.date(1970, 1, 1)
KINDS = ("all", "year", "season", "month", "week", "day")
SEASONS = ("spring", "summer", "autumn", "winter")
SEASON_JA = {"spring": "春", "summer": "夏", "autumn": "秋", "winter": "冬"}
SEASON_START = {"spring": 3, "summer": 6, "autumn": 9, "winter": 12}
WEEKDAY_JA = "月火水木金土日"
MIN_PLAY_SECONDS = 30


class BadPeriod(ValueError):
    pass


def add_months(date, months):
    index = date.year * 12 + date.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


def period_key(kind, date):
    if kind == "all":
        return "all"
    if kind == "year":
        return f"{date.year:04d}"
    if kind == "season":
        if date.month <= 2:
            return f"{date.year - 1:04d}-winter"
        return f"{date.year:04d}-{SEASONS[(date.month - 3) // 3]}"
    if kind == "month":
        return f"{date.year:04d}-{date.month:02d}"
    if kind == "week":
        year, week, _ = date.isocalendar()
        return f"{year:04d}-W{week:02d}"
    if kind == "day":
        return date.isoformat()
    raise BadPeriod(kind)


def period_dates(kind, key):
    """(初日, 最終日の次の日) を返す。"""
    try:
        if kind == "year" and re.fullmatch(r"\d{4}", key):
            year = int(key)
            return dt.date(year, 1, 1), dt.date(year + 1, 1, 1)
        if kind == "season":
            m = re.fullmatch(r"(\d{4})-(spring|summer|autumn|winter)", key)
            if m:
                start = dt.date(int(m[1]), SEASON_START[m[2]], 1)
                return start, add_months(start, 3)
        if kind == "month":
            m = re.fullmatch(r"(\d{4})-(\d{2})", key)
            if m:
                start = dt.date(int(m[1]), int(m[2]), 1)
                return start, add_months(start, 1)
        if kind == "week":
            m = re.fullmatch(r"(\d{4})-W(\d{2})", key)
            if m:
                start = dt.date.fromisocalendar(int(m[1]), int(m[2]), 1)
                return start, start + dt.timedelta(days=7)
        if kind == "day" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", key):
            start = dt.date.fromisoformat(key)
            return start, start + dt.timedelta(days=1)
    except (ValueError, OverflowError) as e:
        raise BadPeriod(f"{kind} {key}") from e
    raise BadPeriod(f"{kind} {key}")


def period_label(kind, key, start=None, end=None):
    """(見出し, 日付の範囲) を返す。"""
    if kind == "all":
        return "全期間", _range_text(start, end)
    if kind == "year":
        label = f"{start.year}年"
    elif kind == "season":
        season = key.split("-")[1]
        label = f"{start.year}年 {SEASON_JA[season]}"
    elif kind == "month":
        label = f"{start.year}年{start.month}月"
    elif kind == "week":
        label = f"{int(key[:4])}年 第{int(key[-2:])}週"
    else:
        label = f"{start.year}年{start.month}月{start.day}日 ({WEEKDAY_JA[start.weekday()]})"
    return label, _range_text(start, end)


def _range_text(start, end):
    if start is None:
        return ""
    last = end - dt.timedelta(days=1)
    if start == last:
        return f"{start:%Y.%m.%d}"
    return f"{start:%Y.%m.%d} – {last:%Y.%m.%d}"


def _hours(date):
    return (date - EPOCH).days * 24


def _date(lhour):
    return EPOCH + dt.timedelta(days=lhour // 24)


def cover_url(name):
    return f"/covers/{name}" if name else ""


def today(store, now):
    return _date(store.lhour(now))


def available(store, now):
    """記録がある期間の一覧 (新しい順)。今日を含む期間は、記録が無くても入れる。"""
    days = {_date(row[0]) for row in store.db.execute("SELECT DISTINCT lhour FROM listens")}
    days.add(today(store, now))
    out = {}
    for kind in KINDS[1:]:
        keys = sorted({period_key(kind, d) for d in days}, key=lambda k, kind=kind: period_dates(kind, k)[0], reverse=True)
        out[kind] = [
            {"key": k, "label": period_label(kind, k, *period_dates(kind, k))[0]} for k in keys
        ]
    return out


def _counted(seconds, duration):
    """再生 1 回と数える条件: 30 秒以上、または曲の半分以上を聴いた。"""
    return seconds >= MIN_PLAY_SECONDS or (duration > 0 and seconds >= max(5, duration * 0.5))


def _load(store, first, last):
    """期間内の (聴いた記録, 再生回数に数える再生) を返す。first, last は時の番号の範囲。"""
    listens = store.db.execute(
        "SELECT l.lhour AS lhour, l.seconds AS seconds, p.source AS source, p.track_id AS track_id "
        "FROM listens l JOIN plays p ON p.id = l.play_id WHERE l.lhour >= ? AND l.lhour < ?",
        (first, last),
    ).fetchall()
    plays = [
        row for row in store.db.execute(
            "SELECT p.lhour AS lhour, p.seconds AS seconds, p.source AS source, p.track_id AS track_id, "
            "t.duration AS duration FROM plays p JOIN tracks t ON t.id = p.track_id "
            "WHERE p.lhour >= ? AND p.lhour < ?",
            (first, last),
        )
        if _counted(row["seconds"], row["duration"])
    ]
    return listens, plays


def _ranked(table, limit):
    rows = sorted(table.values(), key=lambda r: (-r["seconds"], -r["plays"], r["name"]))
    return rows[:limit]


def _timeline(kind, start, end, listens, plays):
    span = (end - start).days
    if kind == "day":
        unit = "hour"
    elif kind in ("week", "month"):
        unit = "day"
    elif kind == "season":
        unit = "week"
    elif kind == "year" or span <= 31 * 36:
        unit = "month" if kind == "year" or span > 62 else "day"
    else:
        unit = "year"

    def bucket(lhour):
        date = _date(lhour)
        if unit == "hour":
            return lhour % 24
        if unit == "day":
            return date
        if unit == "week":
            return max(start, date - dt.timedelta(days=date.weekday()))
        if unit == "month":
            return dt.date(date.year, date.month, 1)
        return dt.date(date.year, 1, 1)

    keys = []
    if unit == "hour":
        keys = list(range(24))
    else:
        seen = set()
        date = start
        while date < end:
            key = bucket(_hours(date))
            if key not in seen:
                seen.add(key)
                keys.append(key)
            date += dt.timedelta(days=1)
    totals = {k: [0.0, 0] for k in keys}
    for row in listens:
        totals[bucket(row["lhour"])][0] += row["seconds"]
    for row in plays:
        key = bucket(row["lhour"])
        if key in totals:
            totals[key][1] += 1

    def names(key):
        """(軸の短い名前, 吹き出しの名前)"""
        if unit == "hour":
            return f"{key}", f"{key}時台"
        if unit == "day":
            if kind == "week":
                return WEEKDAY_JA[key.weekday()], f"{key.month}/{key.day} ({WEEKDAY_JA[key.weekday()]})"
            short = f"{key.day}" if kind == "month" else f"{key.month}/{key.day}"
            return short, f"{key.month}/{key.day} ({WEEKDAY_JA[key.weekday()]})"
        if unit == "week":
            return f"{key.month}/{key.day}", f"{key.month}/{key.day} の週"
        if unit == "month":
            return (f"{key.month}月" if kind == "year" else f"{key.year % 100}/{key.month}"), f"{key.year}年{key.month}月"
        return f"{key.year}", f"{key.year}年"

    buckets = []
    for key in keys:
        short, full = names(key)
        buckets.append({"label": short, "name": full, "seconds": round(totals[key][0]), "plays": totals[key][1]})
    return {"unit": unit, "buckets": buckets}


def report(store, kind, key, now, limit=20):
    if kind not in KINDS:
        raise BadPeriod(kind)
    now_date = today(store, now)
    if kind == "all":
        row = store.db.execute("SELECT MIN(lhour), MAX(lhour) FROM listens").fetchone()
        start = _date(row[0]) if row[0] is not None else now_date
        end = max(now_date, _date(row[1]) if row[1] is not None else now_date) + dt.timedelta(days=1)
        key = "all"
    else:
        key = key or period_key(kind, now_date)
        start, end = period_dates(kind, key)

    first, last = _hours(start), _hours(end)
    listens, plays = _load(store, first, last)
    meta = {row["id"]: row for row in store.db.execute("SELECT * FROM tracks")}

    tracks = {}
    artists = {}
    albums = {}
    genres = {}
    sources = {}
    hours = [0.0] * 24
    heatmap = [[0.0] * 24 for _ in range(7)]
    days = defaultdict(float)

    def entry(table, ident, **init):
        found = table.get(ident)
        if found is None:
            found = table[ident] = {**init, "seconds": 0.0, "plays": 0}
        return found

    def groups(track_id, source):
        t = meta[track_id]
        artist = t["artist"] or "不明なアーティスト"
        akey = normalize_key(artist)
        out = [
            entry(tracks, track_id, id=track_id, name=t["title"], artist=artist, album=t["album"],
                  genre=t["genre"], cover=cover_url(t["cover"]), sources=set()),
            entry(artists, akey, name=artist, cover="", tracks=set(), coverSeconds=0.0),
            entry(genres, t["genre"], name=t["genre"] or "未分類", tracks=set()),
            entry(sources, source, name=source or "不明"),
        ]
        if t["album"]:
            out.append(entry(albums, (normalize_key(t["album"]), akey), name=t["album"], artist=artist, cover="", coverSeconds=0.0))
        return out

    per_track_artist = defaultdict(float)
    for row in listens:
        seconds, track_id = row["seconds"], row["track_id"]
        for item in groups(track_id, row["source"]):
            item["seconds"] += seconds
            if "tracks" in item:
                item["tracks"].add(track_id)
            if "sources" in item:
                item["sources"].add(row["source"] or "不明")
        per_track_artist[track_id] += seconds
        hour = row["lhour"] % 24
        date = _date(row["lhour"])
        hours[hour] += seconds
        heatmap[date.weekday()][hour] += seconds
        days[date] += seconds
    for row in plays:
        for item in groups(row["track_id"], row["source"]):
            item["plays"] += 1

    # アーティストとアルバムの画像は、その中でいちばん聴いた曲の画像
    for track_id, seconds in per_track_artist.items():
        t = meta[track_id]
        if not t["cover"]:
            continue
        akey = normalize_key(t["artist"] or "不明なアーティスト")
        for item in (artists.get(akey), albums.get((normalize_key(t["album"]), akey))):
            if item is not None and seconds > item["coverSeconds"]:
                item["coverSeconds"] = seconds
                item["cover"] = cover_url(t["cover"])

    total = sum(row["seconds"] for row in listens)
    new_tracks, new_artists = _discoveries(store, first, last, meta)

    def finish(rows):
        out = []
        for r in rows:
            r = {k: v for k, v in r.items() if k != "coverSeconds"}
            r["seconds"] = round(r["seconds"])
            if isinstance(r.get("tracks"), set):
                r["tracks"] = len(r["tracks"])
            if isinstance(r.get("sources"), set):
                r["sources"] = sorted(r["sources"])
            out.append(r)
        return out

    label, range_text = period_label(kind, key, start, end)
    period = {
        "kind": kind, "key": key, "label": label, "range": range_text,
        "startDate": start.isoformat(), "endDate": (end - dt.timedelta(days=1)).isoformat(),
        "isCurrent": start <= now_date < end,
    }

    previous = None
    if kind != "all":
        prev_date = start - dt.timedelta(days=1)
        if prev_date >= EPOCH:
            prev_key = period_key(kind, prev_date)
            p_start, p_end = period_dates(kind, prev_key)
            p_listens, p_plays = _load(store, _hours(p_start), _hours(p_end))
            previous = {
                "key": prev_key, "label": period_label(kind, prev_key, p_start, p_end)[0],
                "seconds": round(sum(r["seconds"] for r in p_listens)), "plays": len(p_plays),
            }

    busiest = max(days.items(), key=lambda kv: kv[1], default=None)
    streak = best_streak = 0
    previous_day = None
    for day in sorted(d for d, s in days.items() if s >= MIN_PLAY_SECONDS):
        streak = streak + 1 if previous_day and (day - previous_day).days == 1 else 1
        best_streak = max(best_streak, streak)
        previous_day = day

    # 出典の表示が必要な取り込み元が、この期間に含まれるか
    credits = [
        name for form, name in (("lastfm", "Last.fm"), ("spotify-api", "Spotify"))
        if store.db.execute(
            "SELECT 1 FROM listens l JOIN imports i ON i.play_id = l.play_id "
            "WHERE i.format = ? AND l.lhour >= ? AND l.lhour < ? LIMIT 1", (form, first, last),
        ).fetchone()
    ]

    return {
        "credits": credits,
        "period": period,
        "totals": {
            "seconds": round(total), "plays": len(plays), "tracks": len(tracks), "artists": len(artists),
            "genres": sum(1 for k in genres if k), "activeDays": len(days),
            "newTracks": new_tracks, "newArtists": new_artists,
        },
        "previous": previous,
        "tracks": finish(_ranked(tracks, limit)),
        "artists": finish(_ranked(artists, limit)),
        "albums": finish(_ranked(albums, limit)),
        "genres": finish(_ranked(genres, 100)),
        "sources": finish(_ranked(sources, 100)),
        "covers": _cover_wall(tracks),
        "timeline": _timeline(kind, start, end, listens, plays),
        "hours": [round(v) for v in hours],
        "heatmap": [[round(v) for v in row] for row in heatmap],
        "records": {
            "busiestDay": {"date": busiest[0].isoformat(), "seconds": round(busiest[1])} if busiest else None,
            "longestStreak": best_streak,
        },
    }


def _cover_wall(tracks, limit=25):
    """よく聴いた順の、重ならないジャケット画像。"""
    seen = []
    for row in sorted(tracks.values(), key=lambda r: -r["seconds"]):
        if row["cover"] and row["cover"] not in seen:
            seen.append(row["cover"])
            if len(seen) >= limit:
                break
    return seen


def _discoveries(store, first, last, meta):
    """この期間にはじめて聴いた曲とアーティストの数。"""
    track_first = dict(store.db.execute(
        "SELECT p.track_id, MIN(l.lhour) FROM listens l JOIN plays p ON p.id = l.play_id GROUP BY p.track_id"
    ).fetchall())
    artist_first = {}
    for track_id, lhour in track_first.items():
        key = normalize_key(meta[track_id]["artist"] or "不明なアーティスト")
        artist_first[key] = min(lhour, artist_first.get(key, lhour))
    return (
        sum(1 for v in track_first.values() if first <= v < last),
        sum(1 for v in artist_first.values() if first <= v < last),
    )


def recent(store, limit=30):
    rows = store.db.execute(
        "SELECT p.started_at, p.seconds, p.source, t.title, t.artist, t.album, t.genre, t.cover, t.duration "
        "FROM plays p JOIN tracks t ON t.id = p.track_id ORDER BY p.started_at DESC LIMIT ?",
        (limit * 4,),
    ).fetchall()
    out = []
    for r in rows:
        if not _counted(r["seconds"], r["duration"]):
            continue
        out.append({
            "startedAt": int(r["started_at"] * 1000), "seconds": round(r["seconds"]), "source": r["source"],
            "title": r["title"], "artist": r["artist"], "album": r["album"], "genre": r["genre"],
            "cover": cover_url(r["cover"]),
        })
        if len(out) >= limit:
            break
    return out
