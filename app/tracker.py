"""届いた再生状態から、実際に聴いた時間を積み上げる。

- Agent は 5 秒ごとと、変化のたびに状態を送る。直前の「再生中」から次の状態までの時間を、聴いた時間とする。
- 間隔が GAP 秒より長いとき (スリープ、通信の切れ目) は、その間を数えない。
- 複数の PC が同時に送ってきても、時間は二重に数えない (先に再生していた方を数える)。
- 一時停止して RESUME 秒以内に同じ曲を再開した場合は、同じ 1 回の再生にまとめる。
- 曲の終わりから先頭へ戻ったときは、リピート再生として新しい 1 回にする。
"""
from dataclasses import dataclass

from store import track_key

GAP = 15.0
RESUME = 30 * 60
EDGE = 15  # 曲の先頭・末尾とみなす秒数


@dataclass
class Session:
    owner: object
    key: str
    source: str
    track_id: int
    last_ts: float
    position: int
    duration: int
    playing: bool = True
    play_id: int | None = None


class Tracker:
    def __init__(self, store, gap=GAP, resume=RESUME):
        self.store = store
        self.gap = gap
        self.resume = resume
        self.current: Session | None = None

    def update(self, owner, state, now):
        """状態を 1 件受け取る。数える対象になった曲の id を返す (対象外なら None)。"""
        cur = self.current
        # 別の送り手が再生中のあいだは、こちらは数えない
        if cur and cur.playing and cur.owner is not owner and now - cur.last_ts <= self.gap:
            return None

        # 直前まで再生中だったなら、今までの時間はその曲のもの
        if cur and cur.playing and cur.owner is owner:
            self._credit(cur, now)

        playing = state["state"] == 0 and bool(state["title"])
        if not playing:
            if cur and cur.owner is owner:
                cur.playing = False
            return None

        key = track_key(state["title"], state["artist"])
        position, duration = state["position"], state["duration"]
        same = (
            cur is not None and cur.key == key and cur.source == state["source"]
            and now - cur.last_ts <= self.resume
        )
        if same and duration > 0 and position <= EDGE and cur.position >= max(2 * EDGE, duration - EDGE):
            same = False  # 先頭に戻った: リピート

        if same:
            cur.owner = owner
            cur.playing = True
            cur.last_ts = now
            cur.position = position
            cur.duration = duration
            self.store.upsert_track(state["title"], state["artist"], state["album"], duration, now)
        else:
            track_id = self.store.upsert_track(state["title"], state["artist"], state["album"], duration, now)
            cur = self.current = Session(owner, key, state["source"], track_id, now, position, duration)
        return cur.track_id

    def disconnect(self, owner):
        # 切れたあとの時間は数えない
        if self.current and self.current.owner is owner:
            self.current.playing = False

    def _credit(self, session, now):
        elapsed = now - session.last_ts
        if 0 < elapsed <= self.gap:
            if session.play_id is None:
                session.play_id = self.store.new_play(session.track_id, session.source, session.last_ts)
            self.store.add_listen(session.play_id, session.last_ts, now)
        session.last_ts = now
