"""Last.fm からの定期的な取り込みの確認。通信は偽物にする。"""
import asyncio
import json
import os
import sys
import unittest
import urllib.parse

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))
sys.path.insert(1, here)

import importer  # noqa: E402
import lastfm  # noqa: E402
import stats  # noqa: E402
from enrich import FetchError  # noqa: E402
from store import Store  # noqa: E402
from tracker import Tracker  # noqa: E402
from test_core import play, stop, ts  # noqa: E402
from test_importer import extended, totals  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
ENV = {"LASTFM_USER": "listener", "LASTFM_API_KEY": KEY}
T = ts(2026, 11, 26, 10, 0)
NOW = ts(2026, 11, 26, 12, 0)
lastfm.LOOKUP_GAP = 0


def scrobble(start, title="Song", artist="Artist", album="Album"):
    return {"name": title, "artist": {"#text": artist, "mbid": ""}, "album": {"#text": album},
            "date": {"uts": str(int(start)), "#text": "x"}}


class Fake:
    """Last.fm の API のまね。曲の長さは秒で指定する。"""

    def __init__(self, tracks=(), lengths=None, page_size=200, error=None):
        self.tracks, self.lengths, self.page_size, self.error = list(tracks), lengths or {}, page_size, error
        self.calls = []

    def __call__(self, url, limit):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert url.startswith("https://ws.audioscrobbler.com/2.0/?") and q["api_key"] == KEY
        self.calls.append(q)
        if self.error:
            raise FetchError(self.error)
        if q["method"] == "track.getInfo":
            return json.dumps({"track": {"duration": str(self.lengths.get(q["track"], 0) * 1000)}}).encode()
        chosen = [t for t in self.tracks if "date" not in t or int(t["date"]["uts"]) >= int(q["from"])]
        chosen.sort(key=lambda t: -int(t.get("date", {}).get("uts", 10**12)))
        page = int(q["page"])
        part = chosen[(page - 1) * self.page_size:page * self.page_size]
        pages = max(1, -(-len(chosen) // self.page_size))
        body = part[0] if len(part) == 1 else part  # 1 件だけのときは配列にならない
        return json.dumps({"recenttracks": {"track": body, "@attr": {"totalPages": str(pages)}}}).encode()


def sync(store, fake):
    return lastfm.Sync(store, lastfm.LastFm("listener", KEY, fetcher=fake))


class LastFmTest(unittest.TestCase):
    def rows(self, store):
        return [(r["title"], round(r["seconds"])) for r in store.db.execute(
            "SELECT t.title, p.seconds FROM plays p JOIN tracks t ON t.id=p.track_id ORDER BY p.started_at")]

    def test_lengths_are_estimated(self):
        playing = {"name": "Now", "artist": {"#text": "A"}, "@attr": {"nowplaying": "true"}}
        fake = Fake([
            scrobble(T, "Full"), scrobble(T + 400, "Skipped"), scrobble(T + 490, "Unknown"),
            scrobble(NOW - 60, "TooNew"), playing,
        ], lengths={"Full": 200, "Skipped": 240})
        store = Store()
        self.assertEqual(asyncio.run(sync(store, fake).step(NOW)), 3)
        # 次の曲が早く始まった曲はそこまで。長さが分からない曲は 210 秒
        self.assertEqual(self.rows(store), [("Full", 200), ("Skipped", 90), ("Unknown", 210)])
        self.assertEqual(store.db.execute("SELECT duration FROM tracks WHERE title='Full'").fetchone()[0], 200)
        report = stats.report(store, "day", "2026-11-26", NOW)
        # 90 秒しか聴いていない曲も、30 秒以上なので 1 回と数える
        self.assertEqual((report["totals"]["seconds"], report["totals"]["plays"], report["credits"]), (500, 3, ["Last.fm"]))
        self.assertEqual(report["sources"][0]["name"], "Spotify")
        self.assertEqual(stats.report(store, "day", "2026-11-25", NOW)["credits"], [])

    def test_repeated_polls_add_nothing_and_pick_up_new_plays(self):
        fake = Fake([scrobble(T, "One"), scrobble(T + 300, "Two")], lengths={"One": 200, "Two": 200}, page_size=1)
        store = Store()
        worker = sync(store, fake)
        self.assertEqual(asyncio.run(worker.step(NOW)), 2)
        self.assertEqual(asyncio.run(worker.step(NOW + 300)), 0)
        fake.tracks.append(scrobble(NOW - 400, "Three"))
        self.assertEqual(asyncio.run(worker.step(NOW + 600)), 1)
        self.assertEqual(len(self.rows(store)), 3)
        # 起動し直しても増えない
        self.assertEqual(asyncio.run(sync(store, fake).step(NOW + 900)), 0)
        status = worker.status()
        self.assertEqual((status["enabled"], status["imported"], status["error"]), (True, 3, ""))
        self.assertNotIn(KEY, json.dumps(status))

    def test_late_scrobbles_are_found_by_the_daily_rescan(self):
        fake = Fake([scrobble(NOW - 3600, "Recent")])
        store = Store()
        worker = sync(store, fake)
        asyncio.run(worker.step(NOW))
        fake.tracks.append(scrobble(NOW - 3 * 86400, "Offline"))
        self.assertEqual(asyncio.run(worker.step(NOW + 300)), 0)
        self.assertEqual(asyncio.run(worker.step(NOW + 86400)), 1)

    def test_time_recorded_by_the_agent_is_not_added(self):
        store = Store()
        tracker = Tracker(store)
        play(tracker, "pc", T, 180, title="YouTube", artist="X", source="YouTube")
        stop(tracker, "pc", T + 180, title="YouTube", artist="X", source="YouTube")
        fake = Fake([scrobble(T + 5, "Same time"), scrobble(T + 1000, "Phone")])
        self.assertEqual(asyncio.run(sync(store, fake).step(NOW)), 1)
        self.assertEqual(totals(store), (2, 180 + 210))

    def test_downloaded_history_replaces_estimates_and_is_not_added_twice(self):
        store = Store()
        fake = Fake([scrobble(T, "The Nights", "アヴィーチー"), scrobble(T + 600, "Only lastfm")],
                    lengths={"The Nights": 200})
        asyncio.run(sync(store, fake).step(NOW))
        history = [importer.parse(extended(T + 120, 118, title="The Nights", artist="Avicii"), now=NOW)[0],
                   importer.parse(extended(T + 5000, 100, title="Old", artist="Avicii"), now=NOW)[0]]
        result = importer.import_entries(store, history)
        self.assertEqual((result["imported"], result["replaced"]), (2, 1))
        self.assertEqual(self.rows(store), [("The Nights", 118), ("Only lastfm", 210), ("Old", 100)])
        # そのあと取り直しても、履歴と同じ時間の推定は戻らない
        self.assertEqual(asyncio.run(sync(store, fake).step(NOW + 600)), 0)
        self.assertEqual(totals(store), (3, 118 + 210 + 100))
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM listens WHERE play_id NOT IN (SELECT id FROM plays)").fetchone()[0], 0)

    def test_errors_do_not_leak_the_key(self):
        for fake in (Fake(error="HTTP 403"), Fake(error=f"cannot open {KEY}"),
                     lambda url, limit: b'{"error": 6, "message": "User not found"}', lambda url, limit: b"<html>",
                     lambda url, limit: b'{"recenttracks": []}'):
            with self.assertRaises(lastfm.LastFmError) as caught:
                asyncio.run(sync(Store(), fake).step(NOW))
            self.assertNotIn(KEY, str(caught.exception))

    def test_settings_and_check(self):
        self.assertIsNone(lastfm.from_environment(Store(), {}))
        for bad in ({"LASTFM_USER": "listener"}, {**ENV, "LASTFM_USER": "a b"}, {**ENV, "LASTFM_API_KEY": "short"},
                    {**ENV, "LASTFM_USER": "x;rm"}):
            self.assertIsNone(lastfm.from_environment(Store(), bad), bad)
        self.assertEqual(lastfm.from_environment(Store(), ENV).source, "Spotify")
        lines = []
        self.assertEqual(lastfm.check(ENV, Fake([scrobble(NOW)]), lines.append), 0)
        self.assertIn("接続できました。直近 14 日の再生: ", lines[0])
        self.assertEqual(lastfm.check(ENV, Fake(error="HTTP 403"), lines.append), 1)
        self.assertIn("API キー", lines[-1])
        self.assertEqual(lastfm.check({}, Fake(), lines.append), 1)


if __name__ == "__main__":
    unittest.main()
