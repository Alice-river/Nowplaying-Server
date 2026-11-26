# Nowplaying-Server

[Nowplaying-Agent](https://github.com/Alice-river/Nowplaying-Agent) (Windows) が送る再生中の曲を記録して、統計ページを作るサーバです。

## できること

- **記録する項目**: アーティスト、ジャンル、曲名、アルバム、ジャケット画像、累計再生時間、再生回数、ソース (Spotify、YouTube Music など)
- **期間ごとの統計**: 全期間 / 年 / 季節 / 月 / 週 / 日。前の期間との比較、推移、曲・アーティスト・ジャンル・ソース・アルバムの順位、曜日と時間帯、はじめて聴いた曲の数、連続で聴いた日数
- **SNS 向けの書き出し**: 画像 (PNG) と動画 (MP4 / H.264) を、ストーリーズ・リール (1080×1920)、フィード (1080×1350、1080×1080) の大きさで作ります。内容は「まとめ」「曲」「アーティスト」「ジャンル」「ジャケット」から選びます

書き出しは、見ている人のブラウザの中で行うので、サーバに動画の変換ソフトは要りません。

## 動かし方

Docker と Docker Compose が必要です。

```bash
cp .env.example .env          # INGEST_BIND を、Agent から届くアドレスにする
mkdir -p data && sudo chown 10001:10001 data
docker compose up -d --build
```

Agent の設定画面の「サーバへの送信」で、宛先に `INGEST_BIND` の IP アドレス (とポート) を入れて、オンにします。
統計ページは `PUBLIC_BIND` (既定 `127.0.0.1:8190`) で開けます。

## 2 つの受け口

| ポート (コンテナ内) | 用途 | 受け付けるもの | 出してよい範囲 |
| --- | --- | --- | --- |
| 8000 | 受信用 | `WS /ws` (Agent が送る)、`WS /sub` (今の状態を受け取る) | **LAN や VPN の内側だけ**。認証はありません |
| 8001 | 閲覧用 | 読み取り (GET / HEAD) だけ。WebSocket は断る | リバースプロキシやトンネルから公開できる |

- 受信用に届く人は、誰でも記録を書き込めます。インターネットには出さないでください。ブラウザの普通の Web ページからの WebSocket 接続は断ります。
- 閲覧用のページには、聴いた曲の履歴がすべて出ます。自分だけで見る場合は、プロキシ側で認証 (Cloudflare Access など) をかけてください。
- `compose.override.example.yml` は、VPN の経路がある Docker ネットワークに参加させる例です。

## 数え方

- Agent は 5 秒ごとと、曲や状態が変わるたびに送ります。再生中の状態から次の状態までの時間を「聴いた時間」にします。15 秒より長い空白 (スリープ、通信の切れ目) は数えません。
- **再生回数**は、30 秒以上、または曲の半分以上を聴いたものを 1 回と数えます。30 分以内に同じ曲を再開した場合は、同じ 1 回です。曲の終わりから先頭に戻るとリピートとして数えます。
- 複数の PC が同時に再生しても、時間は二重に数えません。
- **季節**は、春 3〜5 月、夏 6〜8 月、秋 9〜11 月、冬 12〜翌 2 月です。冬は 12 月がある年の冬です。
- 時刻の区切りは `TZ_OFFSET_HOURS` (既定 9 = 日本時間) です。

## ジャンルとジャケット画像

再生ソフトはジャンルを教えないので、[iTunes Search API](https://performance-partners.apple.com/search-api) で曲名とアーティスト名を調べます。**曲名とアーティスト名が Apple に送られます。** 止める場合は `GENRE_LOOKUP=off` にします (ジャンルは「未分類」になります)。

- 曲名とアーティストの両方が合うものが無い場合は「未分類」です。一般の動画などは見つかりません。
- 10 秒未満しか聴いていない曲は調べません。
- ジャケット画像は、Agent が送ったものを `data/covers` に保存します。URL で届いた画像は、サーバがインターネットから取得します (内側のアドレスには接続しません)。画像が無いか小さい場合は、iTunes の画像を使います。

## データ

`data/nowplaying.db` (SQLite) と `data/covers/` だけです。バックアップは、止めてからフォルダごとコピーします。

```bash
docker compose stop && sudo cp -a data data.bak && docker compose start
```

## API

| 道筋 | 内容 |
| --- | --- |
| `GET /state` | 今の再生状態。`cover` は届いた画像 (https の URL か data URI)、`coverPath` はサーバに保存した画像の場所 |
| `GET /api/periods` | 記録がある期間の一覧 |
| `GET /api/stats?kind=month&key=2026-11&limit=20` | 期間の集計。`kind` は `all` `year` `season` `month` `week` `day` |
| `GET /api/recent?limit=30` | 最近の再生 |
| `GET /healthz` | 動作確認 |

`band/np-line` は、`/state` を読んで tmux の下の行に曲名を出すスクリプトです。

## 開発

テストは標準ライブラリだけで動きます。

```bash
python -m unittest discover -s tests
```

表示の確認用に、架空の記録を作れます (本番のデータとは別のフォルダを指定します)。

```bash
python tools/seed_demo.py ./demo-data
```

## ライセンス

MIT
