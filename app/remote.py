"""PC の操作 (再生の停止など) を、Agent に伝える。

操作を受け付けると知らせてきた Agent の接続にだけ指示を送り、結果を待つ。
"""
import asyncio
import json
import secrets
import time

COMMANDS = ("play", "pause", "next", "previous", "volume_up", "volume_down")
TIMEOUT = 10.0
MIN_INTERVAL = 0.2
MAX_WAITING = 4


class NoAgent(Exception):
    pass


class Busy(Exception):
    pass


class Remote:
    def __init__(self, timeout=TIMEOUT, clock=time.monotonic):
        self.timeout = timeout
        self.clock = clock
        self.agents = {}  # 接続 -> 指示を送る関数。接続は control と updated を持つ
        self.waiting = {}  # 指示の番号 -> (接続, 結果を待つもの)
        self.last_sent = None

    def add(self, conn, send):
        self.agents[conn] = send

    def remove(self, conn):
        self.agents.pop(conn, None)
        for sender, future in list(self.waiting.values()):
            if sender is conn and not future.done():
                future.set_result({"ok": False, "error": "disconnected"})

    def target(self, owner=None):
        """指示を送る相手。今の曲を送っている PC が受け付けていればその PC、でなければ最近の PC。"""
        accepting = [c for c in self.agents if c.control]
        if owner in accepting:
            return owner
        return max(accepting, key=lambda c: c.updated, default=None)

    async def send(self, command, owner=None):
        if command not in COMMANDS:
            raise ValueError(command)
        conn = self.target(owner)
        if conn is None:
            raise NoAgent()
        now = self.clock()
        if len(self.waiting) >= MAX_WAITING or (self.last_sent is not None and now - self.last_sent < MIN_INTERVAL):
            raise Busy()
        self.last_sent = now
        number = secrets.token_hex(8)
        future = asyncio.get_running_loop().create_future()
        self.waiting[number] = (conn, future)
        try:
            await self.agents[conn](json.dumps({"type": "command", "id": number, "command": command}))
            return await asyncio.wait_for(future, self.timeout)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timeout"}
        except (RuntimeError, OSError, KeyError):
            return {"ok": False, "error": "disconnected"}
        finally:
            self.waiting.pop(number, None)

    def result(self, conn, message):
        """Agent から届いた結果を、待っている側へ渡す。指示を送った相手からのものだけ受け取る。"""
        entry = self.waiting.get(str(message.get("id", "")))
        if entry is None or entry[0] is not conn or entry[1].done():
            return
        out = {"ok": message.get("ok") is True}
        error = message.get("error")
        if isinstance(error, str) and error.isascii() and error.replace("_", "").isalnum():
            out["error"] = error[:32]
        volume = message.get("volume")
        if isinstance(volume, int) and not isinstance(volume, bool) and 0 <= volume <= 100:
            out["volume"] = volume
        entry[1].set_result(out)
