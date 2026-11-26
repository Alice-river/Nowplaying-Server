"""受信用と閲覧用の 2 つの受け口を、1 つのプロセスで開く (どちらで受けたかは main.Guard が見分ける)。"""
import os
import socket

import uvicorn

from main import INGEST_PORT, MAX_MESSAGE_BYTES, app

PUBLIC_PORT = int(os.environ.get("PUBLIC_PORT", "8001"))
HOST = os.environ.get("HOST", "0.0.0.0")


def listen_socket(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, port))
    sock.set_inheritable(True)
    return sock


if __name__ == "__main__":
    if PUBLIC_PORT == INGEST_PORT:
        raise SystemExit("PUBLIC_PORT and INGEST_PORT must differ")
    config = uvicorn.Config(
        app, access_log=False, proxy_headers=False, server_header=False,
        ws_max_size=MAX_MESSAGE_BYTES * 4,
    )
    uvicorn.Server(config).run(sockets=[listen_socket(INGEST_PORT), listen_socket(PUBLIC_PORT)])
