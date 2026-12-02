"""ブラウザで Spotify を認可して、結果をサーバに渡す。ブラウザのある PC で実行する (標準の Python だけで動く)。

  python spotify_auth.py [--client-id ID] -- <結果を標準入力で受け取るコマンド>
例
  python spotify_auth.py -- ssh user@server docker exec -i nowplaying python spotify.py --set-token

Spotify の開発者ページで作るアプリの Redirect URI に、http://127.0.0.1:8898/callback を登録しておく。
認可の結果 (更新用のトークン) は画面に出さず、この PC にも保存しない。
"""
import base64
import hashlib
import http.server
import json
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

PORT = 8898
REDIRECT = f"http://127.0.0.1:{PORT}/callback"
SCOPE = "user-read-recently-played"
WAIT = 300


def authorize_url(client_id, state, verifier):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPE,
        "state": state, "code_challenge_method": "S256", "code_challenge": challenge})


def wait_for_code(state, url):
    result = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args):  # 認可コードを画面に出さない
            pass

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(parts.query))
            if parts.path != "/callback" or query.get("state") != state:
                self.send_error(404)
                return
            result.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("受け取りました。このタブは閉じて、元の画面に戻ってください。".encode("utf-8"))

    with http.server.HTTPServer(("127.0.0.1", PORT), Callback) as server:
        server.timeout = 1
        print("ブラウザで Spotify の画面を開きます。開かない場合は、次の URL を開いてください。\n" + url, flush=True)
        webbrowser.open(url)
        until = time.time() + WAIT
        while not result and time.time() < until:
            server.handle_request()
    if "code" not in result:
        raise SystemExit(f"認可できませんでした ({result.get('error', '時間切れ')})。")
    return result["code"]


def exchange(client_id, code, verifier):
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "client_id": client_id, "code_verifier": verifier}).encode()
    try:
        with urllib.request.urlopen("https://accounts.spotify.com/api/token", body, timeout=20) as response:
            token = json.load(response)["refresh_token"]
    except urllib.error.HTTPError as e:
        raise SystemExit(f"認可できませんでした (HTTP {e.code})。Client ID と Redirect URI を確認してください。") from None
    except (OSError, ValueError, KeyError):
        raise SystemExit("認可できませんでした (Spotify の返事を読めません)。") from None
    return {"client_id": client_id, "refresh_token": token, "authorized_at": int(time.time())}


def main(argv):
    client_id = ""
    if argv[:1] == ["--client-id"] and len(argv) > 1:
        client_id, argv = argv[1], argv[2:]
    if argv[:1] != ["--"] or len(argv) < 2:
        raise SystemExit(__doc__)
    client_id = (client_id or input("Spotify の Client ID (Client secret ではありません): ")).strip()
    if not re.fullmatch(r"[0-9a-zA-Z]{32}", client_id):
        raise SystemExit("Client ID は 32 文字の英数字です。")
    state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(64)
    code = wait_for_code(state, authorize_url(client_id, state, verifier))
    token = exchange(client_id, code, verifier)
    print("認可できました。サーバに渡します。", flush=True)
    return subprocess.run(argv[1:], input=json.dumps(token).encode()).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
