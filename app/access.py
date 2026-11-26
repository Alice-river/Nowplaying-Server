"""Cloudflare Access のログインを確かめる。

閲覧用の受け口で操作 (PC の再生の停止など) を受け付けるときは、Access がリクエストに付ける
署名つきのトークン (Cf-Access-Jwt-Assertion) を検証する。Access を通らずに受け口へ届いた
リクエストには正しい署名が無いので、断れる。

署名の方式は RS256 (RSASSA-PKCS1-v1_5 と SHA-256)。標準ライブラリだけで、正しい署名の形を
組み立てて、丸ごと比べる。
"""
import asyncio
import base64
import hashlib
import hmac
import json
import re
import time

from enrich import FetchError, fetch

# DigestInfo (SHA-256) の決まった前置き
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
MAX_TOKEN = 16 * 1024
CACHE_SECONDS = 3600
RETRY_SECONDS = 60
LEEWAY = 30


class Denied(Exception):
    pass


def _decode(part):
    if not re.fullmatch(r"[A-Za-z0-9_-]*", part):
        raise Denied("bad encoding")
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except ValueError as e:
        raise Denied("bad encoding") from e


def _object(part):
    try:
        value = json.loads(_decode(part))
    except (ValueError, RecursionError) as e:
        raise Denied("bad token") from e
    if not isinstance(value, dict):
        raise Denied("bad token")
    return value


def verify_rs256(message, signature, n, e):
    size = (n.bit_length() + 7) // 8
    if n.bit_length() < 2048 or e < 3 or len(signature) != size:
        return False
    value = int.from_bytes(signature, "big")
    if value >= n:
        return False
    digest = SHA256_PREFIX + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return hmac.compare_digest(pow(value, e, n).to_bytes(size, "big"), expected)


class AccessVerifier:
    def __init__(self, team_domain, audience, fetcher=fetch, clock=time.time):
        self.team = (team_domain or "").strip().lower().removeprefix("https://").rstrip("/")
        self.audience = (audience or "").strip()
        self.fetcher = fetcher
        self.clock = clock
        self.keys = {}
        self.fetched_at = None  # 最後に取得した時刻 (成功)
        self.tried_at = None  # 最後に取得を試みた時刻
        self.loading = asyncio.Lock()  # 鍵を取りに行くのは、同時に 1 つだけ。ほかは終わるのを待つ

    @property
    def enabled(self):
        return bool(self.audience) and bool(re.fullmatch(r"[a-z0-9-]+\.cloudflareaccess\.com", self.team))

    async def _refresh(self):
        self.tried_at = self.clock()
        try:
            data = await asyncio.to_thread(
                self.fetcher, f"https://{self.team}/cdn-cgi/access/certs", 256 * 1024
            )
            keys = {}
            for item in json.loads(data)["keys"]:
                if item.get("kty") == "RSA":
                    keys[str(item["kid"])] = (
                        int.from_bytes(_decode(item["n"]), "big"), int.from_bytes(_decode(item["e"]), "big")
                    )
        except (FetchError, OSError, ValueError, KeyError, TypeError, AttributeError, Denied) as e:
            raise Denied("cannot load the signing keys") from e
        self.keys, self.fetched_at = keys, self.tried_at

    def _outdated(self, kid):
        return kid not in self.keys or self.fetched_at is None or self.clock() - self.fetched_at > CACHE_SECONDS

    async def _key(self, kid):
        if self._outdated(kid):
            async with self.loading:
                # 待っているあいだに取れていれば、取り直さない。
                # 知らない鍵のトークンを送りつけられても、取得は 1 分に 1 回まで
                now = self.clock()
                if self._outdated(kid) and (self.tried_at is None or now - self.tried_at >= RETRY_SECONDS):
                    await self._refresh()
        if kid not in self.keys or self.fetched_at is None or self.clock() - self.fetched_at > 24 * 3600:
            raise Denied("unknown signing key")
        return self.keys[kid]

    async def verify(self, token):
        """正しいトークンなら中身を返す。それ以外は Denied。"""
        if not self.enabled:
            raise Denied("access verification is not configured")
        if not token or len(token) > MAX_TOKEN or token.count(".") != 2:
            raise Denied("no token")
        head, body, signature = token.split(".")
        header = _object(head)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise Denied("unsupported token")
        n, e = await self._key(header["kid"])
        if not verify_rs256(f"{head}.{body}".encode("ascii"), _decode(signature), n, e):
            raise Denied("bad signature")
        claims = _object(body)
        now = self.clock()
        audience = claims.get("aud")
        audience = audience if isinstance(audience, list) else [audience]
        if claims.get("iss") != f"https://{self.team}" or self.audience not in audience:
            raise Denied("token is for another application")
        expires, starts = claims.get("exp"), claims.get("nbf", 0)
        if not isinstance(expires, (int, float)) or now > expires + LEEWAY:
            raise Denied("token expired")
        if not isinstance(starts, (int, float)) or now < starts - LEEWAY:
            raise Denied("token not yet valid")
        return claims
