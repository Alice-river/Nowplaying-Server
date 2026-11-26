"""Apple から取り寄せた Apple Music の再生履歴の取り込みの確認。データはすべて架空。"""
import contextlib
import csv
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
from test_importer import extended, totals, utc  # noqa: E402

PLAY = "Apple_Media_Services/Apple Music Activity/Apple Music Play Activity.csv"
DAILY = "Apple_Media_Services/Apple Music Activity/Apple Music - Play History Daily Tracks.csv"
HEADER = ["Album Name", "Client IP Address", "Container Artist Name", "End Reason Type", "Event End Timestamp",
          "Event Start Timestamp", "Event Type", "Media Duration In Milliseconds", "Media Type",
          "Play Duration Milliseconds", "Song Name", "UTC Offset In Seconds"]
T = ts(2025, 3, 5, 21, 10, 30)


def row(start, seconds, title="Song", **kw):
    values = {"Album Name": "Album", "Client IP Address": "203.0.113.9", "Event Type": "PLAY_END",
              "Event Start Timestamp": utc(start, "%Y-%m-%dT%H:%M:%S.000Z"),
              "Event End Timestamp": utc(start + seconds, "%Y-%m-%dT%H:%M:%S.000Z"),
              "Media Duration In Milliseconds": "200000", "Media Type": "AUDIO",
              "Play Duration Milliseconds": str(int(seconds * 1000)), "Song Name": title,
              "UTC Offset In Seconds": "32400", **kw}
    return [values.get(name, "") for name in HEADER]


def table(header, rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def daily(*items):
    """(日付, 「アーティスト - 曲名」) の一覧。"""
    return table(["Date Played", "Play Duration Milliseconds", "Track Description"],
                 [[day, "1000", text] for day, text in items])


def bundle(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def load(data):
    entries, skipped, used = importer.read_files(["-"], stdin=io.BytesIO(data))
    return entries, skipped, used


class ReadTest(unittest.TestCase):
    def test_nested_zip_and_artist_from_daily_tracks(self):
        inner = bundle({PLAY: table(HEADER, [row(T, 180)]),
                        DAILY: daily(("20250305", "Luna - Song"))})
        entries, skipped, used = load(bundle({"Apple_Media_Services.zip": inner, "readme.txt": "x"}))
        self.assertEqual(len(entries), 1, skipped)
        entry = entries[0]
        self.assertEqual((entry.start, entry.end, entry.title, entry.artist, entry.album, entry.format, entry.duration),
                         (T, T + 180, "Song", "Luna", "Album", "apple", 200))
        self.assertEqual(len(used), 2)

    def test_only_finished_audio_plays_are_counted(self):
        rows = [
            row(T, 100),
            row(T + 200, 0, **{"Event Type": "PLAY_START"}),
            row(T + 300, 50, **{"Event Type": "LYRIC_DISPLAY"}),
            row(T + 400, 50, **{"Media Type": "VIDEO"}),
            row(T + 500, 50, title=""),
            row(T + 600, 0.5),
            row(T + 700, 50, **{"Play Duration Milliseconds": "-5000"}),
            row(T + 800, 50, **{"Play Duration Milliseconds": "abc"}),
            row(T + 900, 50, **{"Event Start Timestamp": "yesterday", "Event End Timestamp": ""}),
            row(T + 1000, 9000),  # 曲より大幅に長い値は、曲の長さにする
            row(T + 2000, 60, **{"Event Start Timestamp": ""}),  # 開始が無ければ、終了から求める
        ]
        entries, skipped, _ = load(bundle({PLAY: table(HEADER, rows), DAILY: daily(("20250305", "A - Song"))}))
        self.assertEqual(sorted((e.start, round(e.end - e.start)) for e in entries),
                         [(T, 100), (T + 1000, 200), (T + 2000, 60)])
        self.assertEqual((skipped["event"], skipped["not_music"], skipped["too_short"], skipped["invalid"]),
                         (2, 2, 1, 3))

    def test_artist_is_not_guessed(self):
        library = json.dumps([{"Title": "Intro", "Artist": "Library Band", "Album": "First"}]).encode()
        files = {
            PLAY: table(HEADER, [
                row(T, 60, "Intro", **{"Album Name": "First"}),              # アルバムで決まる
                row(T + 100, 60, "Intro", **{"Album Name": "Other"}),        # 2 人いて、決められない
                row(T + 200, 60, "Intro", **{"Album Name": "", "Container Artist Name": "Day Band"}),
                row(T + 86400, 60, "Intro", **{"Album Name": ""}),           # 次の日は 1 人
                row(T + 300, 60, "Nobody Knows"),
            ]),
            DAILY: daily(("20250305", "Day Band - Intro"), ("20250305", "Library Band - Intro"),
                         ("20250306", "Day Band - Intro")),
            "Apple Music Activity/Apple Music Library Tracks.json.zip":
                bundle({"Apple Music Library Tracks.json": library}),
        }
        entries, skipped, _ = load(bundle(files))
        self.assertEqual(sorted((e.start - T, e.artist) for e in entries),
                         [(0, "Library Band"), (200, "Day Band"), (86400, "Day Band")])
        self.assertEqual(skipped["no_artist"], 2)

    def test_artist_column_and_separate_csv_files(self):
        header = HEADER + ["Artist Name"]
        data = table(header, [row(T, 60) + ["Column Artist"]])
        entries, _, _ = load(data)
        self.assertEqual(entries[0].artist, "Column Artist")
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for name, content in (("Apple Music Play Activity.csv", table(HEADER, [row(T, 60, "A - B Side")])),
                                  ("Apple Music - Play History Daily Tracks.csv",
                                   daily(("2025-03-05", "Band - A - B Side")))):
                paths.append(os.path.join(folder, name))
                with open(paths[-1], "wb") as f:
                    f.write(content)
            entries, _, _ = importer.read_files(paths)
        self.assertEqual([(e.artist, e.title) for e in entries], [("Band", "A - B Side")])

    def test_unexpected_files_explain_what_is_wrong(self):
        with self.assertRaises(importer.ImportFailed) as caught:
            load(bundle({PLAY: b"Song,Played\r\nx,1\r\n"}))
        self.assertIn("このファイルにある列: Song, Played", str(caught.exception))
        with self.assertRaises(importer.ImportFailed) as caught:
            load(bundle({DAILY: daily(("20250305", "A - B"))}))
        self.assertIn("Apple Music Play Activity.csv", str(caught.exception))


class ImportTest(unittest.TestCase):
    def entries(self, *rows, artist="Luna"):
        titles = {r[HEADER.index("Song Name")] for r in rows}
        files = {PLAY: table(HEADER, list(rows)),
                 DAILY: daily(*[("19990101", f"{artist} - {title}") for title in titles])}
        return load(bundle(files))[0]

    def test_source_length_and_no_extra_data(self):
        store = Store()
        entries = self.entries(row(T, 180), row(T + 300, 20, "Short", **{"Media Duration In Milliseconds": "30000"}))
        result = importer.import_entries(store, entries)
        self.assertEqual(result["imported"], 2)
        report = stats.report(store, "month", "2025-03", ts(2026, 1, 1))
        self.assertEqual(report["sources"][0]["name"], "Apple Music")
        # 曲の長さが分かるので、短い曲は半分より長く聴けば 1 回と数える
        self.assertEqual((report["totals"]["seconds"], report["totals"]["plays"]), (200, 2))
        self.assertNotIn("203.0.113.9", "\n".join(store.db.iterdump()))

    def test_repeated_records_count_once(self):
        store = Store()
        entries = self.entries(row(T, 60), row(T, 150), row(T, 150), row(T + 10, 100), row(T + 150, 150))
        result = importer.import_entries(store, entries)
        self.assertEqual(totals(store), (2, 300))
        self.assertEqual((result["duplicate"], result["already_imported"]), (2, 1))
        again = importer.import_entries(store, entries)
        self.assertEqual((again["imported"], totals(store)), (0, (2, 300)))

    def test_running_again_with_another_artist_name_adds_nothing(self):
        store = Store()
        importer.import_entries(store, self.entries(row(T, 150)))
        result = importer.import_entries(store, self.entries(row(T, 150), artist="ルナ"))
        self.assertEqual((result["imported"], totals(store)), (0, (1, 150)))

    def test_agent_records_are_not_added_again(self):
        store = Store()
        tracker = Tracker(store)
        start = ts(2025, 3, 5, 20, 0)
        play(tracker, "pc", start, 180, title="Song", artist="Luna")
        stop(tracker, "pc", start + 180, title="Song", artist="Luna")
        result = importer.import_entries(store, self.entries(row(start + 1, 179), row(start + 900, 100)))
        self.assertEqual((result["imported"], result["already_recorded"]), (1, 1))

    def test_estimates_of_other_songs_are_kept(self):
        store = Store()
        spotify = [importer.Entry(T, T + 200, "Other", "Spotify Band", "", importer.ESTIMATE),
                   importer.Entry(T + 400, T + 600, "Song", "Luna", "", importer.ESTIMATE)]
        importer.import_entries(store, spotify)
        result = importer.import_entries(store, self.entries(row(T + 10, 150), row(T + 420, 150)))
        self.assertEqual((result["imported"], result["replaced"]), (2, 1))
        self.assertEqual(totals(store), (3, 200 + 150 + 150))

    def test_same_play_in_spotify_history_counts_once(self):
        store = Store()
        importer.import_entries(store, [importer.parse(extended(T + 150, 150, artist="Luna"))[0]])
        result = importer.import_entries(store, self.entries(row(T, 150)))
        self.assertEqual((result["imported"], totals(store)), (0, (1, 150)))


class CommandTest(unittest.TestCase):
    def test_dry_run_reports_what_was_left_out(self):
        with tempfile.TemporaryDirectory() as folder:
            Store(os.path.join(folder, "nowplaying.db")).close()
            path = os.path.join(folder, "apple.zip")
            with open(path, "wb") as f:
                f.write(bundle({PLAY: table(HEADER, [row(T, 150), row(T + 300, 60, "Unknown")]),
                                DAILY: daily(("20250305", "Luna - Song"))}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = importer.main(["--data", folder, "--dry-run", path])
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("取り込む: 1 件", out.getvalue())
            self.assertIn("アーティストが分からない: 1 件", out.getvalue())
            check = Store(os.path.join(folder, "nowplaying.db"))
            self.assertEqual(totals(check), (0, 0))
            check.close()


if __name__ == "__main__":
    unittest.main()
