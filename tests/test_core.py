"""記録・集計・照合の確認。標準ライブラリだけで動く: python -m unittest discover -s tests"""
import asyncio
import datetime as dt
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import enrich  # noqa: E402
import stats  # noqa: E402
from clean import clean_cover, clean_state  # noqa: E402
from store import Store  # noqa: E402
from tracker import Tracker  # noqa: E402

JST = dt.timezone(dt.timedelta(hours=9))


def ts(*args):
    return dt.datetime(*args, tzinfo=JST).timestamp()


def png(width, height):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\x00" + b"\x80\x40\xc0" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def state(title="Song", artist="Artist", playing=True, position=0, duration=200, source="Spotify", album="Album"):
    return {
        "state": 0 if playing else 1, "title": title, "artist": artist, "album": album, "source": source,
        "cover": "", "position": position, "duration": duration,
    }


def play(tracker, owner, start, seconds, **kw):
    """Agent と同じように、5 秒ごとに状態を送る。"""
    first = kw.pop("position", 0)
    for offset in list(range(0, seconds, 5)) + [seconds]:
        tracker.update(owner, state(position=first + offset, **kw), start + offset)


def stop(tracker, owner, at, **kw):
    tracker.update(owner, state(playing=False, **kw), at)


def totals(store):
    row = store.db.execute("SELECT COUNT(*), COALESCE(SUM(seconds), 0) FROM plays").fetchone()
    return row[0], round(row[1])


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.tracker = Tracker(self.store)
        self.pc = object()
        self.t0 = ts(2026, 11, 26, 12, 0, 0)

    def test_accumulates_until_pause(self):
        play(self.tracker, self.pc, self.t0, 60)
        stop(self.tracker, self.pc, self.t0 + 62)
        self.assertEqual(totals(self.store), (1, 62))

    def test_paused_time_is_not_counted_and_resume_is_same_play(self):
        play(self.tracker, self.pc, self.t0, 40)
        stop(self.tracker, self.pc, self.t0 + 40)
        for offset in range(45, 600, 5):
            stop(self.tracker, self.pc, self.t0 + offset)
        play(self.tracker, self.pc, self.t0 + 600, 20, position=40)
        self.assertEqual(totals(self.store), (1, 60))

    def test_long_pause_starts_new_play(self):
        play(self.tracker, self.pc, self.t0, 40)
        stop(self.tracker, self.pc, self.t0 + 40)
        play(self.tracker, self.pc, self.t0 + 7200, 40, position=40)
        self.assertEqual(totals(self.store), (2, 80))

    def test_gap_is_not_counted(self):
        play(self.tracker, self.pc, self.t0, 20)
        play(self.tracker, self.pc, self.t0 + 500, 20, position=25)
        self.assertEqual(totals(self.store)[1], 40)

    def test_track_change_credits_time_to_previous_track(self):
        play(self.tracker, self.pc, self.t0, 30)
        self.tracker.update(self.pc, state(title="Next"), self.t0 + 33)
        rows = self.store.db.execute("SELECT t.title, p.seconds FROM plays p JOIN tracks t ON t.id=p.track_id").fetchall()
        self.assertEqual([(r[0], round(r[1])) for r in rows], [("Song", 33)])

    def test_repeat_counts_as_new_play(self):
        play(self.tracker, self.pc, self.t0, 60, duration=60)
        play(self.tracker, self.pc, self.t0 + 61, 60, duration=60)
        self.assertEqual(totals(self.store)[0], 2)

    def test_seek_to_start_in_middle_is_same_play(self):
        play(self.tracker, self.pc, self.t0, 60)
        play(self.tracker, self.pc, self.t0 + 61, 30)
        self.assertEqual(totals(self.store)[0], 1)

    def test_second_device_does_not_double_count(self):
        other = object()
        for offset in range(0, 65, 5):
            self.tracker.update(self.pc, state(position=offset), self.t0 + offset)
            self.tracker.update(other, state(position=offset, source="YouTube"), self.t0 + offset + 1)
            self.tracker.update(object(), state(playing=False), self.t0 + offset + 2)
        self.assertEqual(totals(self.store), (1, 60))

    def test_second_device_takes_over_after_first_stops(self):
        other = object()
        play(self.tracker, self.pc, self.t0, 30)
        stop(self.tracker, self.pc, self.t0 + 30)
        play(self.tracker, other, self.t0 + 31, 30, title="Other")
        self.assertEqual(totals(self.store), (2, 60))

    def test_disconnect_and_reconnect(self):
        play(self.tracker, self.pc, self.t0, 30)
        self.tracker.disconnect(self.pc)
        again = object()
        play(self.tracker, again, self.t0 + 100, 30, position=30)
        self.assertEqual(totals(self.store), (1, 60))

    def test_empty_title_is_ignored(self):
        play(self.tracker, self.pc, self.t0, 30, title="")
        self.assertEqual(totals(self.store), (0, 0))

    def test_hour_boundary_is_split(self):
        start = ts(2026, 11, 30, 23, 59, 30)
        play(self.tracker, self.pc, start, 60)
        rows = self.store.db.execute("SELECT lhour, seconds FROM listens ORDER BY lhour").fetchall()
        self.assertEqual([round(r[1]) for r in rows], [30, 30])
        now = ts(2026, 12, 1, 1)
        self.assertEqual(stats.report(self.store, "month", "2026-11", now)["totals"]["seconds"], 30)
        december = stats.report(self.store, "month", "2026-12", now)["totals"]
        self.assertEqual((december["seconds"], december["plays"]), (30, 0))


class PeriodTest(unittest.TestCase):
    def test_keys(self):
        cases = {
            dt.date(2026, 2, 28): "2025-winter", dt.date(2026, 3, 1): "2026-spring",
            dt.date(2026, 8, 31): "2026-summer", dt.date(2026, 11, 30): "2026-autumn",
            dt.date(2026, 12, 1): "2026-winter",
        }
        for date, key in cases.items():
            self.assertEqual(stats.period_key("season", date), key)
        self.assertEqual(stats.period_key("week", dt.date(2027, 1, 1)), "2026-W53")

    def test_ranges(self):
        self.assertEqual(stats.period_dates("season", "2026-winter"), (dt.date(2026, 12, 1), dt.date(2027, 3, 1)))
        self.assertEqual(stats.period_dates("month", "2026-12"), (dt.date(2026, 12, 1), dt.date(2027, 1, 1)))
        self.assertEqual(stats.period_dates("week", "2026-W48"), (dt.date(2026, 11, 23), dt.date(2026, 11, 30)))
        self.assertEqual(stats.period_dates("year", "2026")[1], dt.date(2027, 1, 1))

    def test_bad_input(self):
        for kind, key in [("month", "2026-13"), ("day", "2026-02-30"), ("year", "abc"), ("week", "2026-W60"),
                          ("season", "2026-fall"), ("day", "../.."), ("year", "9999"), ("nope", "1")]:
            with self.assertRaises(stats.BadPeriod, msg=(kind, key)):
                stats.report(Store(), kind, key, ts(2026, 11, 26))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        tracker = Tracker(self.store)
        pc = object()
        sessions = [
            (ts(2026, 8, 10, 9), 120, "Summer", "A", "Spotify"),
            (ts(2026, 11, 2, 8), 100, "Alpha", "A", "Spotify"),
            (ts(2026, 11, 3, 22), 180, "Beta", "B", "YouTube"),
            (ts(2026, 11, 4, 22), 90, "Alpha", "a", "YouTube"),
            (ts(2026, 11, 4, 23), 10, "Skipped", "C", "YouTube"),
        ]
        for start, seconds, title, artist, source in sessions:
            play(tracker, pc, start, seconds, title=title, artist=artist, source=source)
            stop(tracker, pc, start + seconds, title=title, artist=artist, source=source)
        alpha = self.store.db.execute("SELECT id FROM tracks WHERE title='Alpha'").fetchone()[0]
        self.store.lookup_finished(alpha, 0, genre="J-Pop", cover=("a" * 32 + ".jpg", 600))
        self.now = ts(2026, 11, 26, 12)

    def test_month(self):
        r = stats.report(self.store, "month", "", self.now)
        self.assertEqual(r["period"]["label"], "2026年11月")
        self.assertEqual(r["totals"], {
            "seconds": 380, "plays": 3, "tracks": 3, "artists": 3, "genres": 1, "activeDays": 3,
            "newTracks": 3, "newArtists": 2,
        })
        self.assertEqual([(t["name"], t["seconds"], t["plays"]) for t in r["tracks"]],
                         [("Alpha", 190, 2), ("Beta", 180, 1), ("Skipped", 10, 0)])
        self.assertEqual(r["tracks"][0]["sources"], ["Spotify", "YouTube"])
        self.assertEqual(r["tracks"][0]["cover"], "/covers/" + "a" * 32 + ".jpg")
        self.assertEqual((r["artists"][0]["name"], r["artists"][0]["tracks"]), ("A", 1))
        self.assertEqual({g["name"]: g["seconds"] for g in r["genres"]}, {"J-Pop": 190, "未分類": 190})
        self.assertEqual({s["name"]: s["seconds"] for s in r["sources"]}, {"YouTube": 280, "Spotify": 100})
        self.assertEqual(r["records"], {"busiestDay": {"date": "2026-11-03", "seconds": 180}, "longestStreak": 3})
        self.assertEqual(len(r["timeline"]["buckets"]), 30)
        self.assertEqual(r["hours"][22], 270)
        self.assertEqual(r["heatmap"][1][22], 180)  # 2026-11-03 は火曜日
        self.assertEqual(r["previous"]["key"], "2026-10")
        self.assertEqual(r["previous"]["seconds"], 0)

    def test_other_kinds(self):
        season = stats.report(self.store, "season", "2026-autumn", self.now)
        self.assertEqual(season["totals"]["seconds"], 380)
        self.assertEqual(season["previous"]["seconds"], 120)
        self.assertEqual(season["timeline"]["unit"], "week")
        self.assertEqual(sum(b["seconds"] for b in season["timeline"]["buckets"]), 380)
        year = stats.report(self.store, "year", "2026", self.now)
        self.assertEqual((year["totals"]["seconds"], len(year["timeline"]["buckets"])), (500, 12))
        everything = stats.report(self.store, "all", "", self.now)
        self.assertEqual(everything["totals"]["seconds"], 500)
        self.assertEqual(sum(b["seconds"] for b in everything["timeline"]["buckets"]), 500)
        self.assertIsNone(everything["previous"])
        week = stats.report(self.store, "week", "2026-W45", self.now)
        self.assertEqual((week["totals"]["seconds"], week["timeline"]["unit"]), (380, "day"))
        day = stats.report(self.store, "day", "2026-11-04", self.now)
        self.assertEqual((day["totals"]["seconds"], len(day["timeline"]["buckets"])), (100, 24))
        empty = stats.report(self.store, "day", "2026-01-01", self.now)
        self.assertEqual((empty["totals"]["seconds"], empty["tracks"], empty["records"]["busiestDay"]), (0, [], None))

    def test_available_and_recent(self):
        periods = stats.available(self.store, self.now)
        self.assertEqual([p["key"] for p in periods["month"]], ["2026-11", "2026-08"])
        self.assertEqual([p["key"] for p in periods["season"]], ["2026-autumn", "2026-summer"])
        self.assertEqual(periods["day"][0]["key"], "2026-11-26")
        self.assertEqual([r["title"] for r in stats.recent(self.store)], ["Alpha", "Beta", "Alpha", "Summer"])

    def test_empty_database(self):
        r = stats.report(Store(), "all", "", self.now)
        self.assertEqual(r["totals"]["seconds"], 0)


class CleanTest(unittest.TestCase):
    def test_text_and_numbers(self):
        s = clean_state({"state": 0, "title": " a\x1b[31m‮b ", "artist": 5, "position": float("nan"),
                         "duration": 10**9})
        self.assertEqual((s["title"], s["artist"], s["position"], s["duration"]), ("a[31mb", "", 0, 86400))
        self.assertEqual(clean_state({})["state"], 2)

    def test_cover(self):
        self.assertTrue(clean_cover("https://example.com/a.jpg"))
        self.assertTrue(clean_cover("data:image/png;base64,AAAA"))
        for bad in ["http://example.com/a.jpg", "javascript:alert(1)", "data:text/html;base64,AAAA",
                    "https://a b", 'https://x/"><script>', None, 3]:
            self.assertEqual(clean_cover(bad), "", bad)


class EnrichTest(unittest.TestCase):
    def test_image_info(self):
        self.assertEqual(enrich.image_info(png(30, 20)), ("png", 30, 20))
        jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x40\x00\x30\x03" + b"\x00" * 12
        self.assertEqual(enrich.image_info(jpeg), ("jpg", 48, 64))
        for bad in [b"", b"<svg></svg>", b"\xff\xd8garbage", b"RIFF0000WEBPxxxx", b"\x89PNG\r\n\x1a\n"]:
            self.assertIsNone(enrich.image_info(bad), bad)

    def test_save_cover(self):
        with tempfile.TemporaryDirectory() as folder:
            name, px = enrich.save_cover(folder, png(40, 40))
            self.assertRegex(name, enrich.COVER_NAME_RE)
            self.assertEqual(px, 40)
            self.assertEqual(os.listdir(folder), [name])
            self.assertIsNone(enrich.save_cover(folder, b"not an image"))

    def test_fetch_refuses_internal_addresses(self):
        for url in ["http://example.com/", "https://127.0.0.1/", "https://localhost/", "https://10.0.0.1/x",
                    "https://172.30.0.40:8000/state", "https://169.254.169.254/", "https://[::1]/",
                    "file:///etc/passwd", "https://user@example.com/"]:
            with self.assertRaises(enrich.FetchError, msg=url):
                enrich.fetch(url, 100)

    def test_matching(self):
        self.assertTrue(enrich.titles_match("PRECIOUS NIGHT - Instrumental", "PRECIOUS NIGHT"))
        self.assertTrue(enrich.titles_match("夜に駆ける (Official Music Video)", "夜に駆ける"))
        self.assertFalse(enrich.titles_match("Night", "Nightmare"))
        self.assertTrue(enrich.artists_match("YOASOBI - Topic", "YOASOBI"))
        self.assertTrue(enrich.artists_match("米津玄師, 宇多田ヒカル", "米津玄師"))
        self.assertFalse(enrich.artists_match("Aimer", "Ado"))
        results = [
            {"trackName": "夜に駆ける", "artistName": "別の人", "primaryGenreName": "ロック"},
            {"trackName": "夜に駆ける", "artistName": "YOASOBI", "primaryGenreName": "J-Pop"},
        ]
        picked = enrich.pick_result(results, "YOASOBI「夜に駆ける」 Official Music Video", "Ayase / YOASOBI")
        self.assertEqual(picked["primaryGenreName"], "J-Pop")
        self.assertEqual(enrich.pick_result(results, "YOASOBI - 夜に駆ける", "YOASOBI")["primaryGenreName"], "J-Pop")
        self.assertIsNone(enrich.pick_result(results, "料理の作り方", "料理チャンネル"))

    def test_enricher(self):
        store = Store()
        tracker = Tracker(store)
        play(tracker, "pc", ts(2026, 11, 26), 60, title="夜に駆ける", artist="YOASOBI")
        track_id = store.db.execute("SELECT id FROM tracks").fetchone()[0]
        calls = []

        def fetcher(url, limit):
            calls.append(url)
            if "itunes.apple.com" in url:
                return ('{"results":[{"trackName":"夜に駆ける","artistName":"YOASOBI","primaryGenreName":"J-Pop",'
                        '"collectionName":"THE BOOK","artworkUrl100":"https://img.example/100x100bb.jpg"}]}').encode()
            return png(600, 600)

        with tempfile.TemporaryDirectory() as folder:
            worker = enrich.Enricher(store, folder, fetcher=fetcher)
            self.assertEqual(asyncio.run(worker.step()), "lookup")
            self.assertIsNone(asyncio.run(worker.step()))
        row = store.track(track_id)
        self.assertEqual((row["genre"], row["cover_px"], row["lookup_done"]), ("J-Pop", 600, 1))
        self.assertTrue(calls[1].endswith("600x600bb.jpg"))

    def test_enricher_retries_later_and_can_be_off(self):
        store = Store()
        play(Tracker(store), "pc", ts(2026, 11, 26), 60)

        def broken(url, limit):
            raise enrich.FetchError("HTTP 403")

        worker = enrich.Enricher(store, ".", fetcher=broken)
        self.assertEqual(asyncio.run(worker.step(1000.0)), "lookup")
        self.assertIsNone(asyncio.run(worker.step(1010.0)))
        self.assertEqual(asyncio.run(worker.step(1000.0 + 121)), "lookup")
        self.assertIsNone(asyncio.run(enrich.Enricher(store, ".", lookup=False, fetcher=broken).step(10**9)))

    def test_small_cover_does_not_replace_large(self):
        store = Store()
        track_id = store.upsert_track("t", "a", "", 0, 0)
        self.assertTrue(store.set_cover(track_id, "big.jpg", 600))
        self.assertFalse(store.set_cover(track_id, "small.jpg", 96))
        self.assertTrue(store.set_cover(track_id, "newer.jpg", 480))


if __name__ == "__main__":
    unittest.main()
