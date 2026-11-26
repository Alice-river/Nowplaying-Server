"""受け口の確認。FastAPI が入っている環境 (コンテナの中など) でだけ動く。"""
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

    def test_broken_cover_is_dropped(self):
        main.receive(main.Connection(), self.message(cover="data:image/png;base64,AAAA"), time.time())
        self.assertEqual(main.snapshot()["cover"], "")

    def test_paused_device_does_not_hide_playing_one(self):
        playing, paused = main.Connection(), main.Connection()
        now = time.time()
        main.receive(playing, self.message(), now)
        main.receive(paused, self.message(title="x", state=1), now + 1)
        self.assertEqual(main.snapshot()["title"], "t")


if __name__ == "__main__":
    unittest.main()
