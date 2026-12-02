"""Spotify の API からの定期的な取り込みの確認。通信は偽物にする。データはすべて架空。"""
import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))
sys.path.insert(1, here)

import importer  # noqa: E402
import spotify  # noqa: E402
import stats  # noqa: E402
from store import Store  # noqa: E402
from tracker import Tracker  # noqa: E402
from test_core import play, stop, ts  # noqa: E402
from test_importer import extended, totals, utc  # noqa: E402

CLIENT = "0123456789abcdef0123456789abcdef"
T = ts(2026, 11, 26, 10, 0)
NOW = ts(2026, 11, 26, 12, 0)


def item(end, title="Song", duration=200, artist="Artist", album="Album"):
    return {"played_at": utc(end, "%Y-%m-%dT%H:%M:%S.000Z"),
            "track": {"type": "track", "name": title, "duration_ms": duration * 1000,
                      "artists": [{"name": artist}, {"name": "Guest"}], "album": {"name": album}}}


class Fake:
    """Spotify のまね。"""

    def __init__(self, items=(), rotate="", token_reply=None, status=200, headers=None):
        self.items, self.rotate, self.token_reply = list(items), rotate, token_reply
        self.status, self.headers, self.calls = status, headers or {}, []

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url))
        if url == spotify.TOKEN_URL:
            form = dict(urllib.parse.parse_qsl(body))
            assert form["client_id"] == CLIENT and "client_secret" not in form
            if self.token_reply:
                return self.token_reply[0], {}, json.dumps(self.token_reply[1]).encode()
            reply = {"access_token": "access", "expires_in": 3600}
            if self.rotate:
                reply["refresh_token"] = self.rotate
            return 200, {}, json.dumps(reply).encode()
        assert url == spotify.RECENT_URL and headers["Authorization"] == "Bearer access"
        return self.status, self.headers, json.dumps({"items": list(reversed(self.items))}).encode()


class SpotifyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.path = spotify.token_path(self.folder)
        self.token = {"client_id": CLIENT, "refresh_token": "first", "authorized_at": NOW}
        spotify.save_token(self.path, self.token)

    def sync(self, store, fake):
        return spotify.Sync(store, spotify.Spotify(self.path, fake))

    def rows(self, store):
        return [(r["title"], round(r["seconds"])) for r in store.db.execute(
            "SELECT t.title, p.seconds FROM plays p JOIN tracks t ON t.id=p.track_id ORDER BY p.started_at")]

    def test_lengths_are_estimated_and_polls_add_nothing_twice(self):
        fake = Fake([item(T, "Full"), item(T + 90, "Skipped"), item(T + 1000, "Later", 180)])
        store = Store()
        worker = self.sync(store, fake)
        self.assertEqual(asyncio.run(worker.step(NOW)), 3)
        self.assertEqual(self.rows(store), [("Full", 200), ("Skipped", 90), ("Later", 180)])
        self.assertEqual(store.db.execute("SELECT artist, duration FROM tracks WHERE title='Full'").fetchone()[:],
                         ("Artist", 200))
        # 古い曲が一覧から落ちて、先頭の長さの推定が変わっても、増えない
        fake.items.pop(0)
        self.assertEqual(asyncio.run(worker.step(NOW + 300)), 0)
        fake.items.append(item(NOW, "New"))
        self.assertEqual(asyncio.run(worker.step(NOW + 600)), 1)
        self.assertEqual(asyncio.run(self.sync(store, fake).step(NOW + 900)), 0)
        report = stats.report(store, "day", "2026-11-26", NOW)
        self.assertEqual((report["credits"], report["sources"][0]["name"]), (["Spotify"], "Spotify"))

    def test_agent_time_and_older_lastfm_estimates_are_not_added_again(self):
        store = Store()
        tracker = Tracker(store)
        play(tracker, "pc", T, 180, title="Video", artist="X", source="YouTube")
        stop(tracker, "pc", T + 180, title="Video", artist="X", source="YouTube")
        old = importer.Entry(T + 1000, T + 1200, "Song", "Artist", "", importer.ESTIMATE)
        importer.import_entries(store, [old])
        fake = Fake([item(T + 190, "Same time"), item(T + 1203, "Song"), item(T + 3000, "Phone")])
        self.assertEqual(asyncio.run(self.sync(store, fake).step(NOW)), 1)

    def test_downloaded_history_replaces_estimates(self):
        store = Store()
        fake = Fake([item(T + 200, "The Nights", artist="アヴィーチー")])
        asyncio.run(self.sync(store, fake).step(NOW))
        history = [importer.parse(extended(T + 120, 118, title="The Nights", artist="Avicii"), now=NOW)[0]]
        result = importer.import_entries(store, history)
        self.assertEqual((result["imported"], result["replaced"]), (1, 1))
        self.assertEqual(asyncio.run(self.sync(store, fake).step(NOW + 300)), 0)
        self.assertEqual(totals(store), (1, 118))

    def test_new_refresh_token_is_saved_and_access_token_reused(self):
        fake = Fake([item(T)], rotate="second")
        worker = self.sync(Store(), fake)
        asyncio.run(worker.step(NOW))
        asyncio.run(worker.step(NOW + 300))
        self.assertEqual(spotify.load_token(self.path)["refresh_token"], "second")
        self.assertEqual([m for m, _ in fake.calls], ["POST", "GET", "GET"])
        self.assertNotIn("second", json.dumps(worker.status()))
        self.assertEqual(worker.status()["expiresAt"], int((NOW + spotify.LIFETIME) * 1000))

    def test_expired_authorization_stops_asking_until_authorized_again(self):
        fake = Fake([item(T)], token_reply=(400, {"error": "invalid_grant"}))
        worker = self.sync(Store(), fake)
        for _ in range(3):
            with self.assertRaisesRegex(spotify.SpotifyError, "認可し直して"):
                asyncio.run(worker.step(NOW))
        self.assertEqual(len(fake.calls), 1)
        spotify.save_token(self.path, {**self.token, "refresh_token": "again"})
        fake.token_reply = None
        self.assertEqual(asyncio.run(worker.step(NOW)), 1)

    def test_errors(self):
        with self.assertRaises(spotify.SpotifyError) as caught:
            asyncio.run(self.sync(Store(), Fake(status=429, headers={"retry-after": "900"})).step(NOW))
        self.assertEqual(caught.exception.retry_after, 900)
        with self.assertRaisesRegex(spotify.SpotifyError, "Premium"):
            asyncio.run(self.sync(Store(), Fake(status=403)).step(NOW))
        with self.assertRaisesRegex(spotify.SpotifyError, "形が違います"):
            asyncio.run(self.sync(Store(), Fake([{"played_at": "x"}])).step(NOW))
        with self.assertRaises(spotify.SpotifyError):
            spotify.send("GET", "https://example.com/", {})

    def test_commands(self):
        env, lines = {"DATA_DIR": self.folder}, []

        def run(argv, text=""):
            return spotify.main(argv, env, io.StringIO(text), Fake([item(T)]), lines.append)

        self.assertEqual(run(["--disconnect"]), 0)
        self.assertEqual(self.sync(Store(), Fake()).status(), {"enabled": False})
        self.assertEqual(asyncio.run(self.sync(Store(), Fake()).step(NOW)), 0)
        self.assertEqual(run(["--check"]), 1)
        self.assertEqual(run(["--set-token"], '{"client_id": "bad"}'), 1)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(run(["--set-token"], json.dumps(self.token)), 0)
        self.assertIn("認可の期限", lines[-1])
        self.assertNotIn("first", "".join(lines))


if __name__ == "__main__":
    unittest.main()
