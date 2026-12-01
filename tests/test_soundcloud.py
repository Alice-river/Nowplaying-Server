"""SoundCloud から取り寄せた再生履歴の取り込みの確認。データはすべて架空。"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))
sys.path.insert(1, here)

import importer  # noqa: E402
import soundcloud  # noqa: E402
from enrich import FetchError  # noqa: E402
from store import Store  # noqa: E402
from tracker import Tracker  # noqa: E402
from test_core import play, stop, ts  # noqa: E402
from test_importer import extended, load as load_spotify, totals, utc  # noqa: E402

T = ts(2026, 7, 6, 12, 0, 0)
A = "https://soundcloud.com/luna/first-song"
B = "https://soundcloud.com/sora/second-song"


def history(*rows):
    """(開始時刻, 曲名, URL) の一覧。"""
    lines = ["play_time,track_title,track_url"]
    lines += [f'{utc(start, "%Y-%m-%d %H:%M:%S UTC")},"{title}",{url}' for start, title, url in rows]
    return ("\n".join(lines) + "\n").encode("utf-8")


def bundle(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def load(data):
    return importer.read_files(["-"], stdin=io.BytesIO(data))


def answer(name="Luna", artwork="https://i1.sndcdn.com/artworks-x-t500x500.jpg"):
    return json.dumps({"author_name": name, "thumbnail_url": artwork}).encode()


class ReadTest(unittest.TestCase):
    def test_length_is_the_gap_to_the_next_play_up_to_four_minutes(self):
        entries, skipped, used = load(history((T + 100, "Two", B), (T, "One", A), (T + 1000, "Three", A)))
        self.assertEqual([(e.title, e.start, e.end - e.start) for e in entries],
                         [("One", T, 100), ("Two", T + 100, 240), ("Three", T + 1000, 240)])
        first = entries[0]
        self.assertEqual((first.artist, first.album, first.format, first.duration, first.ref),
                         ("luna", "", "soundcloud", 0, A))
        self.assertEqual((sum(skipped.values()), used), (0, [("-", 3)]))

    def test_reasons(self):
        data = history((T, "One", A), (T, "One", A), (T + 300, "Same time", A), (T + 300, "Next", B),
                       (T + 600, "", A), (T + 900, "Elsewhere", "https://example.com/a/b"))
        data += b"yesterday,Bad,https://soundcloud.com/a/b\n"
        entries, skipped, _ = load(data)
        self.assertEqual([e.title for e in entries], ["One", "Next"])
        self.assertEqual(dict(skipped), {"duplicate": 1, "too_short": 1, "not_music": 1, "invalid": 2})

    def test_zip_reads_only_the_play_history(self):
        data = bundle({"play-history.csv": history((T, "One", A)), "sign-ins.csv": "ip\n203.0.113.9\n",
                       "track-likes.csv": history((T, "Liked", B))})
        entries, _, used = load(data)
        self.assertEqual([e.title for e in entries], ["One"])
        self.assertEqual(used, [("play-history.csv", 1)])

    def test_missing_column_is_reported(self):
        with self.assertRaisesRegex(importer.ImportFailed, "必要な列"):
            load(bundle({"play-history.csv": "play_time,title\n"}))


class ImportTest(unittest.TestCase):
    def entries(self, *rows):
        return load(history(*rows))[0]

    def test_import_and_run_again_with_other_names(self):
        store = Store()
        entries = self.entries((T, "One", A), (T + 200, "Two", B))
        self.assertEqual(importer.import_entries(store, entries)["imported"], 2)
        self.assertEqual({r[0] for r in store.db.execute("SELECT source FROM plays")}, {"SoundCloud"})
        before = totals(store)
        renamed = [e._replace(artist="Other") for e in entries]
        self.assertEqual(importer.import_entries(store, renamed)["already_imported"], 2)
        self.assertEqual(totals(store), before)

    def test_longer_export_adds_only_new_plays(self):
        store = Store()
        importer.import_entries(store, self.entries((T, "One", A)))
        result = importer.import_entries(store, self.entries((T, "One", A), (T + 500, "Two", B)))
        self.assertEqual((result["imported"], result["already_imported"]), (1, 1))

    def test_overlap_with_other_imports_and_agent(self):
        store = Store()
        spotify = json.dumps([extended(T + 200, 200)]).encode()
        importer.import_entries(store, load_spotify(spotify)[0])
        result = importer.import_entries(store, self.entries((T, "One", A), (T + 3600, "Two", B)))
        self.assertEqual((result["overlaps"], result["imported"]), (1, 1))

        agent = Store()
        tracker = Tracker(agent)
        play(tracker, "pc", T, 180)
        stop(tracker, "pc", T + 181)
        self.assertEqual(importer.import_entries(agent, self.entries((T, "One", A)))["already_recorded"], 1)

    def test_does_not_remove_lastfm_estimates(self):
        store = Store()
        estimate = importer.Entry(T, T + 200, "Song", "Artist", "", importer.ESTIMATE)
        importer.import_entries(store, [estimate])
        result = importer.import_entries(store, self.entries((T, "One", A)))
        self.assertEqual((result["overlaps"], result["replaced"]), (1, 0))
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM plays").fetchone()[0], 1)


class LookupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = os.path.join(folder.name, "cache.json")
        self.asked = []

    def look_up(self, urls, replies, **kw):
        def fetcher(url, limit):
            self.asked.append(url)
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return soundcloud.look_up(urls, self.cache, fetcher=fetcher, sleep=lambda s: None, **kw)

    def test_names_are_saved_and_missing_tracks_use_the_account(self):
        found = self.look_up([A, B, A], [answer(), FetchError("HTTP 404")])
        self.assertEqual((found[A]["artist"], found[A]["found"]), ("Luna", True))
        self.assertEqual((found[B]["artist"], found[B]["found"], found[B]["artwork"]), ("sora", False, ""))
        self.assertTrue(self.asked[0].startswith("https://soundcloud.com/oembed?format=json&url=https%3A%2F%2F"))
        again = self.look_up([A, B], [])
        self.assertEqual(again, found)
        self.assertEqual(len(self.asked), 2)

    def test_artwork_from_elsewhere_is_ignored(self):
        found = self.look_up([A], [answer(artwork="https://example.com/x.jpg")])
        self.assertEqual(found[A]["artwork"], "")

    def test_temporary_failure_keeps_what_was_found(self):
        failure = FetchError("HTTP 500")
        with self.assertRaises(soundcloud.LookupFailed):
            self.look_up([A, B], [answer()] + [failure] * 4)
        found = self.look_up([A, B], [answer("Sora")])
        self.assertEqual(found[B]["artist"], "Sora")
        self.assertEqual(len(self.asked), 6)

    def test_retry_then_success(self):
        self.assertEqual(self.look_up([A], [FetchError("HTTP 429"), answer()])[A]["artist"], "Luna")

    def test_repeated_refusal_stops_and_saves_nothing(self):
        urls = [f"https://soundcloud.com/a/{n}" for n in range(12)]
        with self.assertRaises(soundcloud.LookupFailed):
            self.look_up(urls, [FetchError("HTTP 403")] * 12)
        self.assertEqual(self.look_up(urls, [], offline=True)[urls[0]]["found"], False)
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {})

    def test_offline_asks_nothing(self):
        found = self.look_up([A], [], offline=True)
        self.assertEqual(found[A]["artist"], "luna")
        self.assertFalse(os.path.exists(self.cache))


class MainTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.database = os.path.join(self.folder, "nowplaying.db")
        Store(self.database).close()
        self.source = os.path.join(self.folder, "play-history.csv")
        with open(self.source, "wb") as f:
            f.write(history((T, "One", A), (T + 200, "Two", B)))

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = importer.main(["--data", self.folder, *args, self.source])
        return code, out.getvalue()

    def rows(self, sql):
        store = Store(self.database)
        try:
            return [tuple(r) for r in store.db.execute(sql)]
        finally:
            store.close()

    def test_dry_run_asks_nothing_and_changes_nothing(self):
        with mock.patch.object(soundcloud, "_ask", side_effect=AssertionError("asked")):
            code, out = self.run_main("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("取り込む: 2 件", out)
        self.assertIn("取り込むときに問い合わせます", out)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM plays"), [(0,)])
        self.assertFalse(os.path.exists(os.path.join(self.folder, "soundcloud-tracks.json")))

    def test_import_uses_uploader_names_and_artwork(self):
        art = "https://i1.sndcdn.com/artworks-x-t500x500.jpg"
        replies = {A: ({"artist": "Luna", "artwork": art}, None), B: (None, "HTTP 404")}
        with mock.patch.object(soundcloud, "_ask", side_effect=lambda url, *a: replies[url]), \
                mock.patch.object(soundcloud, "LOOKUP_GAP", 0):
            code, out = self.run_main()
        self.assertEqual(code, 0, out)
        self.assertIn("公開情報 1 曲、URL のアカウント名 1 曲", out)
        self.assertEqual(self.rows("SELECT artist, cover_url FROM tracks ORDER BY id"), [("Luna", art), ("sora", "")])

    def test_failed_lookup_imports_nothing(self):
        with mock.patch.object(soundcloud, "_ask", return_value=(None, "HTTP 500")):
            code, out = self.run_main()
        self.assertEqual(code, 1, out)
        self.assertIn("何も取り込んでいません", out)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM plays"), [(0,)])


if __name__ == "__main__":
    unittest.main()
