"""受け口の確認。FastAPI が入っている環境 (コンテナの中など) でだけ動く。"""
import asyncio
import base64
import json
import os
import sys
import tempfile
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))
sys.path.insert(1, here)

try:
    import main
except ImportError:  # FastAPI が無い
    main = None

from test_core import png  # noqa: E402


@unittest.skipIf(main is None, "fastapi is not installed")
class ReceiveTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        main.S = main.State()
        main.S.open(self.folder.name, 9)
        self.cover = "data:image/png;base64," + base64.b64encode(png(64, 64)).decode()

    def tearDown(self):
        main.S.store.close()
        self.folder.cleanup()

    def message(self, **kw):
        return {"type": "state", "state": 0, "title": "t", "artist": "a", "album": "", "source": "s",
                "cover": "", "position": 0, "duration": 100, **kw}

    def test_state_keeps_cover_format_and_adds_path(self):
        conn = main.Connection()
        now = time.time()
        main.receive(conn, self.message(cover=self.cover), now)
        state = main.snapshot()
        self.assertEqual(state["cover"], self.cover)
        self.assertRegex(state["coverPath"], r"^/covers/[0-9a-f]{32}\.png$")
        # 画像を省いたメッセージは、直前の画像を引き継ぐ
        main.receive(conn, self.message(keepCover=True, position=5), now + 5)
        self.assertEqual(main.snapshot()["cover"], self.cover)
        row = main.S.store.db.execute("SELECT cover, cover_px FROM tracks").fetchone()
        self.assertEqual((f"/covers/{row[0]}", row[1]), (state["coverPath"], 64))
        # /sub には data URI を配らない
        self.assertEqual(json.loads(main.sub_message())["cover"], "")

    def test_cover_is_not_carried_to_another_song(self):
        conn = main.Connection()
        main.receive(conn, self.message(cover=self.cover), time.time())
        main.receive(conn, self.message(title="other", keepCover=True), time.time())
        self.assertEqual((main.snapshot()["cover"], main.snapshot()["coverPath"]), ("", ""))

    def test_song_marked_not_to_record_is_shown_but_not_counted(self):
        conn = main.Connection()
        now = time.time()
        main.receive(conn, self.message(title="yt", source="YouTube Music"), now)
        for offset in (5, 10, 15, 20):
            main.receive(conn, self.message(title="sp", source="Spotify", record=False), now + offset)
        self.assertEqual((main.snapshot()["title"], main.snapshot()["playing"]), ("sp", True))
        rows = main.S.store.db.execute(
            "SELECT t.title, p.seconds FROM plays p JOIN tracks t ON t.id = p.track_id").fetchall()
        self.assertEqual([(r[0], round(r[1])) for r in rows], [("yt", 5)])
        self.assertEqual(main.S.store.db.execute("SELECT COUNT(*) FROM tracks WHERE title='sp'").fetchone()[0], 0)

    def test_broken_cover_is_dropped(self):
        main.receive(main.Connection(), self.message(cover="data:image/png;base64,AAAA"), time.time())
        self.assertEqual(main.snapshot()["cover"], "")

    def test_paused_device_does_not_hide_playing_one(self):
        playing, paused = main.Connection(), main.Connection()
        now = time.time()
        main.receive(playing, self.message(), now)
        main.receive(paused, self.message(title="x", state=1), now + 1)
        self.assertEqual(main.snapshot()["title"], "t")


@unittest.skipIf(main is None, "fastapi is not installed")
class IndexTest(unittest.TestCase):
    def test_static_urls_change_with_content(self):
        with tempfile.TemporaryDirectory() as folder:
            def put(name, text):
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write(text)

            put("index.html", '<link href="/static/style.css"><script src="/static/app.js"></script>')
            put("style.css", "a{}")
            put("app.js", "1")
            first = main.versioned_index(folder)
            self.assertRegex(first, r'href="/static/style\.css\?v=[0-9a-f]{12}"')
            self.assertRegex(first, r'src="/static/app\.js\?v=[0-9a-f]{12}"')
            put("app.js", "2")
            second = main.versioned_index(folder)
            self.assertEqual(first.split("<script")[0], second.split("<script")[0])
            self.assertNotEqual(first, second)

    def test_every_asset_of_the_real_page_is_versioned(self):
        page = main.versioned_index()
        self.assertNotRegex(page, r'/static/[A-Za-z0-9_-]+\.(?:js|css)"')
        self.assertEqual(page.count("?v="), 4)


class Request:
    def __init__(self, port, headers):
        self.scope = {"server": ("172.0.0.2", port)}
        self.headers = headers


@unittest.skipIf(main is None, "fastapi is not installed")
class ControlCallerTest(unittest.TestCase):
    def caller(self, port, **headers):
        main.S = main.State()
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        return asyncio.run(main.caller(Request(port, headers)))

    def test_internal_port_accepts_programs_but_not_browsers(self):
        self.assertEqual(self.caller(main.INGEST_PORT), "local")
        for origin in ["http://evil.example", "http://172.30.0.40:8000", "null"]:
            self.assertIsNone(self.caller(main.INGEST_PORT, origin=origin), origin)

    def test_public_port_needs_access(self):
        self.assertIsNone(self.caller(8001))
        self.assertIsNone(self.caller(8001, cf_access_jwt_assertion="a.b.c"))

    def test_same_site(self):
        check = lambda **h: main.same_site(Request(8001, {k.replace("_", "-"): v for k, v in h.items()}))
        self.assertTrue(check(host="np.example"))
        self.assertTrue(check(host="np.example", origin="https://np.example", sec_fetch_site="same-origin"))
        self.assertFalse(check(host="np.example", origin="https://evil.example"))
        self.assertFalse(check(host="np.example", origin="null"))
        self.assertFalse(check(host="np.example", sec_fetch_site="cross-site"))
        self.assertFalse(check(host="np.example", sec_fetch_site="same-site"))


if __name__ == "__main__":
    unittest.main()
