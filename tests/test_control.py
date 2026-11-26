"""操作の受け付け (Access の署名の確認、Agent への指示) の確認。"""
import asyncio
import base64
import hashlib
import json
import os
import random
import sys
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "app"))

from access import SHA256_PREFIX, AccessVerifier, Denied  # noqa: E402
from enrich import FetchError  # noqa: E402
from remote import Busy, NoAgent, Remote  # noqa: E402

# ---- 試験用の鍵とトークン (その場で作る) ----
def is_prime(n, rounds=24):
    if n % 2 == 0:
        return False
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(rounds):
        x = pow(random.randrange(2, n - 1), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def prime(bits):
    small = [3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47]
    while True:
        n = random.getrandbits(bits) | (3 << (bits - 2)) | 1
        if all(n % p for p in small) and (n - 1) % 65537 and is_prime(n):
            return n


def make_key():
    p, q = prime(1024), prime(1024)
    return p * q, pow(65537, -1, (p - 1) * (q - 1))


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def number(n):
    return b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


N, D = make_key()
OTHER_N, OTHER_D = make_key()
TEAM, AUD, NOW = "team.cloudflareaccess.com", "a" * 64, 1_800_000_000


def token(claims=None, n=N, d=D, kid="k1", alg="RS256"):
    body = {"iss": f"https://{TEAM}", "aud": [AUD], "exp": NOW + 600, "nbf": NOW - 60, **(claims or {})}
    signing = f"{b64(json.dumps({'alg': alg, 'kid': kid}).encode())}.{b64(json.dumps(body).encode())}"
    size = (n.bit_length() + 7) // 8
    digest = SHA256_PREFIX + hashlib.sha256(signing.encode()).digest()
    block = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return f"{signing}.{b64(pow(int.from_bytes(block, 'big'), d, n).to_bytes(size, 'big'))}"


def certs(calls=None):
    def fetch(url, limit):
        if calls is not None:
            calls.append(url)
        return json.dumps({"keys": [{"kid": "k1", "kty": "RSA", "n": number(N), "e": number(65537)}]}).encode()

    return fetch


class AccessTest(unittest.TestCase):
    def check(self, value, verifier=None):
        verifier = verifier or AccessVerifier(TEAM, AUD, fetcher=certs(), clock=lambda: NOW)
        return asyncio.run(verifier.verify(value))

    def test_valid(self):
        self.assertEqual(self.check(token())["iss"], f"https://{TEAM}")

    def test_rejected(self):
        good = token()
        head, body, signature = good.split(".")
        forged = b64(json.dumps({"iss": f"https://{TEAM}", "aud": [AUD], "exp": NOW + 999}).encode())
        unsigned = f"{b64(json.dumps({'alg': 'none', 'kid': 'k1'}).encode())}.{body}."
        cases = {
            "empty": "", "junk": "a.b.c", "two parts": "a.b", "alg none": unsigned,
            "hs256": token(alg="HS256"), "other key": token(n=OTHER_N, d=OTHER_D),
            "unknown kid": token(kid="k2"), "changed body": f"{head}.{forged}.{signature}",
            "short signature": f"{head}.{body}.{signature[:-8]}", "wrong audience": token({"aud": ["b" * 64]}),
            "wrong issuer": token({"iss": "https://evil.cloudflareaccess.com"}),
            "expired": token({"exp": NOW - 120}), "not yet": token({"nbf": NOW + 600}),
            "no expiry": token({"exp": None}), "too long": "a" * 20000 + ".b.c", "bad chars": "a!.b.c",
        }
        for name, value in cases.items():
            with self.assertRaises(Denied, msg=name):
                self.check(value)

    def test_not_configured(self):
        for team, aud in [("", ""), (TEAM, ""), ("", AUD), ("evil.example.com", AUD), ("127.0.0.1", AUD)]:
            verifier = AccessVerifier(team, aud, fetcher=certs())
            self.assertFalse(verifier.enabled, (team, aud))
            with self.assertRaises(Denied):
                self.check(token(), verifier)

    def test_keys_are_cached_and_refetch_is_limited(self):
        calls, now = [], [NOW]
        verifier = AccessVerifier(TEAM, AUD, fetcher=certs(calls), clock=lambda: now[0])
        self.check(token(), verifier)
        self.check(token(), verifier)
        for _ in range(3):
            with self.assertRaises(Denied):
                self.check(token(kid="zzz"), verifier)
        self.assertEqual(len(calls), 1)
        now[0] += 61
        with self.assertRaises(Denied):
            self.check(token(kid="zzz"), verifier)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], f"https://{TEAM}/cdn-cgi/access/certs")

    def test_requests_arriving_while_keys_are_loading_wait_for_them(self):
        # 起動直後は、鍵を取りに行っているあいだに次の確認が届く。それも断らずに、鍵を待つ
        calls = []

        def slow(url, limit):
            time.sleep(0.2)
            return certs(calls)(url, limit)

        verifier = AccessVerifier(TEAM, AUD, fetcher=slow, clock=lambda: NOW)

        async def go():
            return await asyncio.gather(*[verifier.verify(token()) for _ in range(5)], return_exceptions=True)

        results = asyncio.run(go())
        self.assertEqual([r for r in results if isinstance(r, Exception)], [])
        self.assertEqual(len(calls), 1)

    def test_waiting_requests_do_not_repeat_a_failed_load(self):
        calls = []

        def broken(url, limit):
            calls.append(url)
            time.sleep(0.1)
            raise FetchError("HTTP 500")

        verifier = AccessVerifier(TEAM, AUD, fetcher=broken, clock=lambda: NOW)

        async def go():
            return await asyncio.gather(*[verifier.verify(token()) for _ in range(4)], return_exceptions=True)

        results = asyncio.run(go())
        self.assertTrue(all(isinstance(r, Denied) for r in results), results)
        self.assertEqual(len(calls), 1)


class Agent:
    def __init__(self, control=True, updated=0.0, answer=None):
        self.control, self.updated, self.answer, self.got = control, updated, answer, []


class RemoteTest(unittest.TestCase):
    def run_remote(self, body):
        now = [0.0]

        def clock():
            now[0] += 1
            return now[0]

        async def go():
            remote = Remote(timeout=0.2, clock=clock)

            def add(agent):
                async def send(text):
                    message = json.loads(text)
                    agent.got.append(message["command"])
                    if agent.answer is not None:
                        asyncio.get_running_loop().call_soon(
                            remote.result, agent, {"id": message["id"], **agent.answer})

                remote.add(agent, send)
                return agent

            await body(remote, add)

        asyncio.run(go())

    def test_choose_agent_and_return_result(self):
        async def body(remote, add):
            with self.assertRaises(NoAgent):
                await remote.send("pause")
            add(Agent(control=False, updated=9))
            with self.assertRaises(NoAgent):
                await remote.send("pause")
            old = add(Agent(updated=1, answer={"ok": True}))
            new = add(Agent(updated=2, answer={"ok": True, "volume": 70, "error": "<x>", "extra": 1}))
            self.assertEqual(await remote.send("volume_up"), {"ok": True, "volume": 70})
            self.assertEqual((old.got, new.got), ([], ["volume_up"]))
            self.assertEqual(await remote.send("next", owner=old), {"ok": True})
            self.assertEqual(old.got, ["next"])
            with self.assertRaises(ValueError):
                await remote.send("shutdown")

        self.run_remote(body)

    def test_timeout_disconnect_busy_and_foreign_result(self):
        async def body(remote, add):
            silent = add(Agent())
            self.assertEqual(await remote.send("pause"), {"ok": False, "error": "timeout"})
            waiting = asyncio.ensure_future(remote.send("pause"))
            await asyncio.sleep(0)
            number_ = next(iter(remote.waiting))
            remote.result(Agent(), {"id": number_, "ok": True})  # 別の接続からの結果は受け取らない
            self.assertFalse(waiting.done())
            remote.remove(silent)
            self.assertEqual(await waiting, {"ok": False, "error": "disconnected"})
            slow = add(Agent())
            tasks = [asyncio.ensure_future(remote.send("pause")) for _ in range(4)]
            await asyncio.sleep(0)
            with self.assertRaises(Busy):
                await remote.send("pause")
            remote.remove(slow)
            await asyncio.gather(*tasks)

        self.run_remote(body)

    def test_too_fast(self):
        async def go():
            remote = Remote(timeout=0.05, clock=lambda: 100.0)

            async def send(text):
                pass

            remote.add(Agent(), send)
            await remote.send("pause")
            with self.assertRaises(Busy):
                await remote.send("pause")

        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
