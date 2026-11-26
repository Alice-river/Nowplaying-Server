"""Agent から届く JSON を、決まった形にそろえる。

曲名などは、他人が作った文字列。端末や Web ページに表示される前提で、制御文字を取り除いて扱う。
"""
import re

MAX_TEXT_LEN = 300
MAX_URL_LEN = 1000
MAX_COVER_DATA = 200_000

# 制御文字、行区切り、向きを変える文字 (表示の乗っ取りに使われる) を取り除く
UNSAFE_RE = re.compile(
    "[\x00-\x1f\x7f-\x9f  ‎‏‪-‮⁦-⁩﻿\ud800-\udfff]"
)
URL_RE = re.compile(r"^https://[^\s\x00-\x1f\"'<>\\]+$")
DATA_RE = re.compile(r"^data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/]+={0,2}$")

EMPTY = {
    "playing": False, "state": 2, "title": "", "artist": "", "album": "", "source": "",
    "cover": "", "position": 0, "duration": 0,
}


def clean_text(value, limit=MAX_TEXT_LEN):
    if not isinstance(value, str):
        return ""
    return UNSAFE_RE.sub("", value).strip()[:limit]


def clean_int(value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return lo
    return int(max(lo, min(hi, value)))


def clean_cover(value):
    """画像は、https の URL か、Agent が縮小した JPEG/PNG/WebP (data URI) だけ受け取る。"""
    if not isinstance(value, str):
        return ""
    if len(value) <= MAX_URL_LEN and URL_RE.match(value):
        return value
    if len(value) <= MAX_COVER_DATA and DATA_RE.match(value):
        return value
    return ""


def clean_state(msg):
    """Agent からの JSON を、決まった形にそろえる。足りない項目は空にする。"""
    state = clean_int(msg.get("state"), 0, 2) if "state" in msg else 2
    return {
        "playing": state == 0,
        "state": state,
        "title": clean_text(msg.get("title")),
        "artist": clean_text(msg.get("artist")),
        "album": clean_text(msg.get("album")),
        "source": clean_text(msg.get("source"), 60),
        "cover": clean_cover(msg.get("cover")),
        "position": clean_int(msg.get("position"), 0, 86400),
        "duration": clean_int(msg.get("duration"), 0, 86400),
    }
