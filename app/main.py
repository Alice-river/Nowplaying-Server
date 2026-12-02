"""NowPlaying サーバ。

Windows の Agent から再生中の情報を受け取り、聴いた時間を記録して、統計ページを出す。

受け口は 2 つ (run.py)。
  8000 受信用 (内側のネットワークだけに出す)
       WS  /ws     Agent が送る (JSON)。操作の指示は、この接続で Agent へ返す
       WS  /sub    受け取る側。接続時に今の状態を 1 回送り、変化のたびに送る
       POST /api/control   サーバ側からの操作。ブラウザからは受け付けない
  8001 閲覧用 (公開してよい。書き込みは受け付けない。例外は、下の操作だけ)
       /           統計ページ
       /api/…      集計結果
       /covers/…   ジャケット画像
       POST /api/control   統計ページからの操作。Cloudflare Access の署名を確かめられた場合だけ
  両方  GET /state, GET /healthz, GET /api/control
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time
import urllib.parse
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import spotify
import stats
from access import AccessVerifier, Denied
from clean import EMPTY, clean_state, clean_text
from enrich import COVER_NAME_RE, Enricher, decode_data_uri, save_cover
from remote import COMMANDS, Busy, NoAgent, Remote
from store import Store
from tracker import Tracker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

INGEST_PORT = int(os.environ.get("INGEST_PORT", "8000"))
MAX_MESSAGE_BYTES = 256 * 1024
STALE_SEC = int(os.environ.get("STALE_SEC", "30"))
SUB_QUEUE = 8
MAX_SUBSCRIBERS = 16
DATA_DIR = os.environ.get("DATA_DIR", "/data")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

SECURITY_HEADERS = [
    (b"content-security-policy",
     b"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
     b"media-src blob:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; "
     b"frame-ancestors 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
]


class State:
    """起動中に持つもの。今の状態は 1 件だけで、記録はデータベースに残す。"""

    def __init__(self):
        self.current = dict(EMPTY, coverPath="", updated=0.0)
        self.owner = None
        self.subscribers: set[asyncio.Queue] = set()
        self.store = None
        self.tracker = None
        self.cover_dir = ""
        self.remote = Remote()
        self.spotify = None  # Spotify の API からの取得 (認可があるときだけ動く)
        self.access = AccessVerifier(
            os.environ.get("CF_ACCESS_TEAM_DOMAIN", ""), os.environ.get("CF_ACCESS_AUD", "")
        )

    def open(self, data_dir, offset_hours):
        self.cover_dir = os.path.join(data_dir, "covers")
        os.makedirs(self.cover_dir, exist_ok=True)
        self.store = Store(os.path.join(data_dir, "nowplaying.db"), offset_seconds=offset_hours * 3600)
        self.tracker = Tracker(self.store)


S = State()


def snapshot():
    """今の状態。再生中なら、受け取ってからの経過を足した位置を入れる。"""
    out = dict(S.current)
    if out["playing"] and out["duration"] > 0:
        out["position"] = min(out["duration"], out["position"] + int(time.time() - out["updated"]))
    out["serverTime"] = int(time.time() * 1000)
    return out


def sub_message():
    """/sub に配る内容。画像そのもの (data URI) は大きく、受け取る側は URL しか使わないので省く。"""
    out = snapshot()
    if out["cover"].startswith("data:"):
        out["cover"] = ""
    return json.dumps({"type": "state", **out}, ensure_ascii=False)


def publish():
    message = sub_message()
    for q in list(S.subscribers):
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(message)


def clear():
    S.current = dict(EMPTY, coverPath="", updated=time.time())
    S.owner = None
    publish()


class Connection:
    """Agent との接続 1 本。画像は曲が変わったときだけ届くので、直前のものを覚えておく。"""

    def __init__(self):
        self.cover_for = None
        self.cover = ""
        self.cover_file = None
        self.control = False  # この PC が操作を受け付けるか
        self.updated = 0.0


def receive(conn, msg, now):
    conn.control = msg.get("control") is True
    conn.updated = now
    state = clean_state(msg)
    song = (state["title"], state["artist"])
    fresh_cover = bool(state["cover"])
    if not fresh_cover and msg.get("keepCover") is True and conn.cover_for == song:
        state["cover"] = conn.cover
    elif fresh_cover and (state["cover"] != conn.cover or conn.cover_for != song):
        conn.cover_file = None
        if state["cover"].startswith("data:"):
            try:
                conn.cover_file = save_cover(S.cover_dir, decode_data_uri(state["cover"]))
            except OSError:
                logging.getLogger("nowplaying").exception("cannot save cover")
            if conn.cover_file is None:
                state["cover"] = ""
    if state["cover"]:
        conn.cover_for, conn.cover = song, state["cover"]
    elif conn.cover_for != song:
        conn.cover_for, conn.cover, conn.cover_file = None, "", None

    # Agent が記録しないように指定した曲 (record: false) は、聴いた時間に数えない。表示と操作はそのまま
    record = msg.get("record") is not False
    track_id = S.tracker.update(conn, state if record else {**state, "state": 1, "playing": False}, now)
    cover_path = ""
    if track_id is not None:
        if state["cover"].startswith("data:") and conn.cover_file:
            S.store.set_cover(track_id, *conn.cover_file)
        elif state["cover"].startswith("https://"):
            S.store.set_cover_url(track_id, state["cover"])
        row = S.store.track(track_id)
        cover_path = stats.cover_url(row["cover"])
    if not cover_path and conn.cover_file:
        cover_path = stats.cover_url(conn.cover_file[0])

    # 別の PC が再生中のあいだは、再生していない PC の状態で上書きしない
    other_playing = (
        S.owner is not None and S.owner is not conn and S.current["playing"]
        and now - S.current["updated"] <= STALE_SEC
    )
    if other_playing and not state["playing"]:
        return
    S.owner = conn
    # cover は届いた形 (https の URL か data URI) のまま。coverPath は、このサーバに保存した画像の場所
    S.current = {**state, "coverPath": cover_path, "updated": now}
    publish()


async def expire_loop():
    # Agent が黙ったまま (落ちた、ネットワークが切れた) のときは、古い表示を残さない
    while True:
        await asyncio.sleep(5)
        if S.owner is not None and S.current["playing"] and time.time() - S.current["updated"] > STALE_SEC:
            S.current["playing"] = False
            S.current["state"] = 2
            publish()


@asynccontextmanager
async def lifespan(_app):
    S.open(DATA_DIR, int(os.environ.get("TZ_OFFSET_HOURS", "9")))
    enricher = Enricher(
        S.store, S.cover_dir,
        lookup=os.environ.get("GENRE_LOOKUP", "itunes").lower() == "itunes",
        country=os.environ.get("ITUNES_COUNTRY", "JP"),
        lang=os.environ.get("ITUNES_LANG", "ja_jp"),
        clean=clean_text,
    )
    tasks = [asyncio.create_task(expire_loop()), asyncio.create_task(enricher.run())]
    S.spotify = spotify.Sync(S.store, spotify.Spotify(spotify.token_path(DATA_DIR)), clean=clean_text)
    tasks.append(asyncio.create_task(S.spotify.run()))
    yield
    for task in tasks:
        task.cancel()
    S.store.close()


class Guard:
    """閲覧用の受け口では、読み取り以外を断る (操作の /api/control は、そこで相手を確かめる)。
    あわせて、守りのヘッダーを付ける。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive_, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive_, send)
        server = scope.get("server")
        ingest = bool(server) and server[1] == INGEST_PORT
        if scope["type"] == "websocket":
            origin = dict(scope.get("headers") or []).get(b"origin", b"").lower()
            # 受信用だけで受け付ける。普通の Web ページ (http/https) からの接続は断る
            if not ingest or origin.startswith((b"http:", b"https:")):
                await receive_()
                return await send({"type": "websocket.close", "code": 1008})
            return await self.app(scope, receive_, send)
        control = scope["method"] == "POST" and scope["path"] == "/api/control"
        if not ingest and scope["method"] not in ("GET", "HEAD") and not control:
            return await JSONResponse({"detail": "read only"}, status_code=405)(scope, receive_, send)

        path = scope["path"]

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(SECURITY_HEADERS)
                if not any(k.lower() == b"cache-control" for k, _ in headers):
                    if path.startswith("/covers/") and message["status"] == 200:
                        headers.append((b"cache-control", b"private, max-age=31536000, immutable"))
                    elif path.startswith("/static/") or path == "/":
                        headers.append((b"cache-control", b"no-cache"))
                    else:
                        headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        return await self.app(scope, receive_, with_headers)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(Guard)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/state")
async def get_state():
    return snapshot()


@app.get("/api/periods")
async def api_periods():
    return stats.available(S.store, time.time())


@app.get("/api/stats")
async def api_stats(
    kind: str = Query("month", max_length=10),
    key: str = Query("", max_length=20),
    limit: int = Query(20, ge=1, le=100),
):
    try:
        return stats.report(S.store, kind, key, time.time(), limit)
    except stats.BadPeriod:
        raise HTTPException(status_code=400, detail="bad period") from None


@app.get("/api/spotify")
async def api_spotify():
    """Spotify からの取得の状況。認可の中身は返さない。"""
    return S.spotify.status() if S.spotify else {"enabled": False}


@app.get("/api/recent")
async def api_recent(limit: int = Query(30, ge=1, le=100)):
    return stats.recent(S.store, limit)


async def caller(request):
    """操作してよい相手なら、どこからの操作かを返す。だめなら None。"""
    server = request.scope.get("server")
    if server and server[1] == INGEST_PORT:
        # 内側のネットワークからの操作。ブラウザは、開いたページ次第でここへ送れてしまうので受けない
        return None if "origin" in request.headers else "local"
    try:
        await S.access.verify(request.headers.get("cf-access-jwt-assertion", ""))
    except Denied as e:
        if "cf-access-jwt-assertion" in request.headers:
            logging.getLogger("nowplaying").warning("control refused: %s", e)
        return None
    return "web"


def same_site(request):
    """別のサイトのページが、利用者のログインを使って操作を送ることを防ぐ。"""
    origin = request.headers.get("origin")
    if origin is not None and urllib.parse.urlsplit(origin).netloc != request.headers.get("host"):
        return False
    return request.headers.get("sec-fetch-site") in (None, "same-origin", "none")


@app.get("/api/control")
async def control_status(request: Request):
    allowed = await caller(request) is not None
    return {"allowed": allowed, "available": allowed and S.remote.target(S.owner) is not None}


@app.post("/api/control")
async def control(request: Request):
    # 独自のヘッダーと JSON を必須にする。別のサイトからこれを付けて送ると、ブラウザの事前確認で止まる
    if (request.headers.get("x-nowplaying-control") != "1"
            or not request.headers.get("content-type", "").startswith("application/json")
            or not same_site(request)):
        raise HTTPException(status_code=403, detail="forbidden")
    who = await caller(request)
    if who is None:
        raise HTTPException(status_code=403, detail="forbidden")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > 1024:
            raise HTTPException(status_code=413, detail="too large")
    try:
        command = json.loads(body)["command"]
        if command not in COMMANDS:
            raise ValueError(command)
    except (ValueError, KeyError, TypeError, RecursionError):
        raise HTTPException(status_code=400, detail="bad command") from None
    try:
        result = await S.remote.send(command, S.owner)
    except NoAgent:
        raise HTTPException(status_code=409, detail="no agent") from None
    except Busy:
        raise HTTPException(status_code=429, detail="busy") from None
    logging.getLogger("nowplaying").info("control from %s: %s -> %s", who, command, result)
    return result


@app.api_route("/covers/{name}", methods=["GET", "HEAD"])
async def cover(name: str):
    if not COVER_NAME_RE.match(name):
        raise HTTPException(status_code=404)
    path = os.path.join(S.cover_dir, name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404)
    kind = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[name.rsplit(".", 1)[1]]
    return FileResponse(path, media_type=kind)


def versioned_index(folder=STATIC_DIR):
    """index.html の JS と CSS の URL に、中身から作った版を付ける。

    CDN (Cloudflare) やブラウザが古い JS や CSS を何時間も持ち続けても、中身が変われば URL が変わるので、
    新しいページに古いファイルが組み合わさらない。
    """
    def stamp(match):
        with open(os.path.join(folder, match[1]), "rb") as f:
            return f"/static/{match[1]}?v={hashlib.sha256(f.read()).hexdigest()[:12]}"

    with open(os.path.join(folder, "index.html"), encoding="utf-8") as f:
        return re.sub(r"/static/([A-Za-z0-9_-]+\.(?:js|css))", stamp, f.read())


@app.api_route("/", methods=["GET", "HEAD"])
async def index():
    return HTMLResponse(versioned_index())


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.websocket("/ws")
async def agent_socket(ws: WebSocket):
    await ws.accept()
    conn = Connection()
    S.remote.add(conn, ws.send_text)
    try:
        while True:
            raw = await ws.receive_text()
            if len(raw) > MAX_MESSAGE_BYTES:
                await ws.close(code=1009)
                return
            try:
                msg = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "result":
                S.remote.result(conn, msg)
                continue
            if msg.get("type") != "state":
                continue
            try:
                receive(conn, msg, time.time())
            except Exception:  # 記録に失敗しても、接続は保つ
                logging.getLogger("nowplaying").exception("cannot record state")
    except WebSocketDisconnect:
        pass
    finally:
        S.remote.remove(conn)
        S.tracker.disconnect(conn)
        if S.owner is conn:
            clear()


@app.websocket("/sub")
async def subscriber_socket(ws: WebSocket):
    if len(S.subscribers) >= MAX_SUBSCRIBERS:
        await ws.close(code=1013)
        return
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=SUB_QUEUE)
    S.subscribers.add(q)
    try:
        await ws.send_text(sub_message())

        async def drain():
            # 受け取る側は何も送らない。切れたことに気づくためだけに読む
            try:
                while True:
                    await ws.receive_text()
            except WebSocketDisconnect:
                pass

        reader = asyncio.create_task(drain())
        while not reader.done():
            try:
                message = await asyncio.wait_for(q.get(), timeout=15)
            except asyncio.TimeoutError:
                message = json.dumps({"type": "ping"})
            await ws.send_text(message)
        reader.cancel()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        S.subscribers.discard(q)
