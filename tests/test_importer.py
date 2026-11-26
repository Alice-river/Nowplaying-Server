"""Spotify の再生履歴の取り込みと、「記録しない」指定の確認。"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))
sys.path.insert(1, here)

import importer  # noqa: E402
import stats  # noqa: E402
from store import Store  # noqa: E402
from tracker import Tracker  # noqa: E402
from test_core import play, stop, ts  # noqa: E402


def utc(timestamp, form="%Y-%m-%dT%H:%M:%SZ"):
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).strftime(form)


def extended(end, seconds, title="Song", artist="Artist", **kw):
    return {"ts": utc(end), "ms_played": int(seconds * 1000), "master_metadata_track_name": title,
            "master_metadata_album_artist_name": artist, "master_metadata_album_album_name": "Album",
            "ip_addr": "203.0.113.9", "platform": "ios", "incognito_mode": False, **kw}


def basic(end, seconds, title="Song", artist="Artist"):
    return {"endTime": utc(end, "%Y-%m-%d %H:%M"), "artistName": artist, "trackName": title,
            "msPlayed": int(seconds * 1000)}


def archive(**members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, items in members.items():
            z.writestr(name.replace("__", "/") + ".json", json.dumps(items, ensure_ascii=False))
    return out.getvalue()


def load(data, **kw):
    entries, skipped, used = importer.read_files(["-"], stdin=io.BytesIO(data), **kw)
    return entries, skipped, used


def totals(store):
    row = store.db.execute("SELECT COUNT(*), COALESCE(SUM(seconds),0) FROM plays").fetchone()
    return row[0], round(row[1])


T = ts(2025, 3, 5, 21, 10, 30)


class ParseTest(unittest.TestCase):
    def test_formats_and_reasons(self):
        entry, reason = importer.parse(extended(T, 200))
        self.assertEqual((reason, entry.start, entry.end, entry.album), (None, T - 200, T, "Album"))
        entry, _ = importer.parse(basic(T, 200))
        self.assertEqual((entry.end, entry.format), (T - 30, "basic"))  # 分まで
        cases = [
            (extended(T, 200, master_metadata_track_name=None, episode_name="x"), "not_music"),
            (extended(T, 0.4), "too_short"), (extended(T, 200, incognito_mode=True), "private"),
            (extended(T, 200, ts="yesterday"), "invalid"), (extended(T, 200, ms_played="100"), "invalid"),
            (extended(T, 200, ts="1999-01-01T00:00:00Z"), "invalid"), ({"a": 1}, "unknown"), (3, "unknown"),
        ]
        for item, expected in cases:
            self.assertEqual(importer.parse(item), (None, expected), item)
        self.assertIsNotNone(importer.parse(extended(T, 200, incognito_mode=True), include_private=True)[0])

    def test_zip_reads_only_music_history(self):
        data = archive(**{
            "Spotify Extended Streaming History__Streaming_History_Audio_2025_0": [extended(T, 100)],
            "Spotify Extended Streaming History__Streaming_History_Video_2025": [extended(T, 100, title="v")],
            "Spotify Account Data__StreamingHistory_music_0": [basic(T + 600, 100, title="b")],
            "Spotify Account Data__StreamingHistory_podcast_0": [{"podcastName": "p"}],
            "Spotify Account Data__Userdata": [{"email": "x"}],
        })
        entries, _, used = load(data)
        self.assertEqual(sorted(e.title for e in entries), ["Song", "b"])
        self.assertEqual(len(used), 2)

    def test_broken_input(self):
        for data in [b"", b"{", b'{"a":1}', b"PK\x03\x04broken"]:
            with self.assertRaises(importer.ImportFailed, msg=data):
                load(data)


class ImportTest(unittest.TestCase):
    def test_import_report_and_no_extra_data(self):
        store = Store()
        entries, _, _ = load(json.dumps([extended(T, 200), extended(T + 200, 20, title="Skip"),
                                         extended(ts(2025, 4, 1, 0, 1), 120, title="Night")]).encode())
        result = importer.import_entries(store, entries)
        self.assertEqual((result["imported"], round(result["seconds"])), (3, 340))
        now = ts(2026, 1, 1)
        march = stats.report(store, "month", "2025-03", now)
        # 4 月 1 日 0:01 に終わった 120 秒は、60 秒ずつ 3 月と 4 月に分かれる
        self.assertEqual((march["totals"]["seconds"], march["totals"]["plays"]), (280, 2))
        self.assertEqual(march["sources"][0]["name"], "Spotify")
        self.assertEqual(stats.report(store, "month", "2025-04", now)["totals"]["seconds"], 60)
        dump = "\n".join(store.db.iterdump())
        self.assertNotIn("203.0.113.9", dump)

    def test_running_twice_changes_nothing(self):
        store = Store()
        entries, _, _ = load(json.dumps([extended(T, 200), extended(T + 300, 90, title="B")]).encode())
        importer.import_entries(store, entries)
        before = totals(store)
        again = importer.import_entries(store, entries)
        self.assertEqual((again["imported"], again["already_imported"], totals(store)), (0, 2, before))

    def test_both_formats_count_once(self):
        for order in (("extended", "basic"), ("basic", "extended")):
            store = Store()
            files = {"extended": [extended(T, 200), extended(T + 200, 200)],
                     "basic": [basic(T, 200), basic(T + 200, 200)]}
            for name in order:
                entries, _, _ = load(json.dumps(files[name]).encode())
                importer.import_entries(store, entries)
            self.assertEqual(totals(store), (2, 400), order)
        store = Store()
        entries = [importer.parse(x)[0] for x in (extended(T, 200), basic(T, 200))]
        importer.import_entries(store, entries)
        self.assertEqual(totals(store), (1, 200))

    def test_short_repeats_in_one_format_are_kept(self):
        store = Store()
        entries = [importer.parse(extended(T + i * 20, 10))[0] for i in range(3)]
        self.assertEqual(importer.import_entries(store, entries)["imported"], 3)

    def test_time_recorded_by_the_agent_is_not_added_again(self):
        store = Store()
        tracker = Tracker(store)
        start = ts(2026, 11, 26, 20, 0)
        play(tracker, "pc", start, 180, title="The Nights", artist="アヴィーチー")
        stop(tracker, "pc", start + 180, title="The Nights", artist="アヴィーチー")
        entries = [importer.parse(x, now=ts(2027, 1, 1))[0] for x in (
            extended(start + 182, 181, title="The Nights", artist="Avicii"),   # 同じ再生 (表記が違う)
            basic(start + 180, 178, title="The Nights", artist="Avicii"),
            extended(start + 900, 200, title="Later", artist="Phone"),          # 別の時間
            extended(start - 100, 120, title="Before", artist="Phone"),         # 少しだけ重なる
        )]
        result = importer.import_entries(store, entries)
        self.assertEqual((result["imported"], result["already_recorded"]), (2, 2))
        self.assertEqual(totals(store), (3, 180 + 200 + 120))

    def test_imported_history_does_not_block_other_imports(self):
        store = Store()
        importer.import_entries(store, [importer.parse(extended(T, 200))[0]])
        result = importer.import_entries(store, [importer.parse(extended(T + 60, 200, title="Other"))[0]])
        self.assertEqual(result["imported"], 1)


class CommandTest(unittest.TestCase):
    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = importer.main(list(args))
        return code, out.getvalue() + err.getvalue()

    def test_dry_run_then_import(self):
        with tempfile.TemporaryDirectory() as folder:
            Store(os.path.join(folder, "nowplaying.db")).close()
            path = os.path.join(folder, "my_spotify_data.zip")
            with open(path, "wb") as f:
                f.write(archive(**{"x__Streaming_History_Audio_2025_0": [extended(T, 200)] * 2}))
            code, text = self.run_main("--data", folder, "--dry-run", path)
            self.assertEqual(code, 0, text)
            self.assertIn("取り込む: 1 件", text)
            check = Store(os.path.join(folder, "nowplaying.db"))
            self.assertEqual(totals(check), (0, 0))
            check.close()
            code, text = self.run_main("--data", folder, path)
            self.assertIn("取り込んだ時間: 0.1 時間", text)
            check = Store(os.path.join(folder, "nowplaying.db"))
            self.assertEqual(totals(check), (1, 200))
            check.close()

    def test_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_main("--data", folder, "nothing.zip")[0], 1)
            Store(os.path.join(folder, "nowplaying.db")).close()
            self.assertEqual(self.run_main("--data", folder, "nothing.zip")[0], 1)


if __name__ == "__main__":
    unittest.main()
