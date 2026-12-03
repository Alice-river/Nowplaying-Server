# Nowplaying-Server

[Nowplaying-Agent](https://github.com/Alice-river/Nowplaying-Agent) (Windows) が送る再生中の曲を記録して、統計ページを作るサーバです。

## できること

- **記録する項目**: アーティスト、ジャンル、曲名、アルバム、ジャケット画像、累計再生時間、再生回数、ソース (Spotify、YouTube Music など)
- **期間ごとの統計**: 全期間 / 年 / 季節 / 月 / 週 / 日。前の期間との比較、推移、曲・アーティスト・ジャンル・ソース・アルバムの順位、曜日と時間帯、はじめて聴いた曲の数、連続で聴いた日数
- **PC の操作** (任意): 統計ページやサーバのコマンドから、停止 / 再生、次へ / 戻る、再生中のアプリの音量の上下
- **再生中の表示**: 画面の下に固定したプレーヤーに、ジャケット、曲名、進み具合と、操作ボタンを出します
- **アクセントカラー**: ページ右上で、8 色か好きな色を選べます。グラフや書き出す画像・動画の色も変わり、選んだ色はブラウザごとに覚えます。画面の下のプレーヤーは、この色ではなく、端末の明るい / 暗いの設定に合わせます
- **SNS 向けの書き出し**: 画像 (PNG) と動画 (MP4 / H.264) を、ストーリーズ・リール (1080×1920)、フィード (1080×1350、1080×1080) の大きさで作ります。内容は「まとめ」「サービス」「アーティスト」「曲」「ジャンル」「アルバム」「ジャケット」「時間帯」「曜日」「推移」「記録」から選びます。画像は 1 つ、動画は複数を選べて、選んだ順に流れます (1 つあたり 4 / 5 / 7 / 10 秒)。「曜日」と「推移」は、日の統計では選べません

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
| 8000 | 受信用 | `WS /ws` (Agent が送る)、`WS /sub` (今の状態を受け取る)、`POST /api/control` (操作) | **LAN や VPN の内側だけ**。認証はありません |
| 8001 | 閲覧用 | 読み取り (GET / HEAD) と、Access で確かめた `POST /api/control` だけ。WebSocket は断る | リバースプロキシやトンネルから公開できる |

- 受信用に届く人は、誰でも記録を書き込めて、操作を受け付けている PC を操作できます。インターネットには出さないでください。ブラウザの普通の Web ページからの WebSocket 接続は断ります。
- 閲覧用のページには、聴いた曲の履歴がすべて出ます。自分だけで見る場合は、プロキシ側で認証 (Cloudflare Access など) をかけてください。
- `compose.override.example.yml` は、VPN の経路がある Docker ネットワークに参加させる例です。

## PC の操作

Agent の「サーバや Web からの操作を受け付ける」がオンの PC に、次の指示を送れます。

`play` (再生) / `pause` (停止) / `next` (次へ) / `previous` (戻る) / `volume_up` / `volume_down` (再生中のアプリの音量)

### サーバから

受信用の受け口に送ります。ブラウザからの送信 (`Origin` ヘッダーがあるもの) は断ります。

```bash
curl -X POST http://127.0.0.1:8000/api/control   -H 'Content-Type: application/json' -H 'X-NowPlaying-Control: 1' -d '{"command":"pause"}'
# または
NP_CONTROL_URL=http://127.0.0.1:8000/api/control ./band/np-control next
```

### 統計ページから (Cloudflare Access が必要)

閲覧用の受け口は、[Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/) がリクエストに付ける署名 (`Cf-Access-Jwt-Assertion`) を検証できたときだけ、操作を受け付けます。`.env` に次の 2 つを入れて、`docker compose up -d` を実行します。

```
CF_ACCESS_TEAM_DOMAIN=your-team.cloudflareaccess.com
CF_ACCESS_AUD=Access アプリケーションの Application Audience (AUD) タグ
```

- どちらかが空なら、ページに操作ボタンは出ず、閲覧用の受け口は操作をすべて断ります。
- **Access のポリシーでログインできる人は、全員が操作できます。** 閲覧だけを許したい人がいる場合は、この設定を使わないでください。
- 別のサイトのページから勝手に送られないように、独自のヘッダーと送り元の一致も確かめます。
- 操作はコンテナのログに残ります。

応答は `{"ok": true}`、`{"ok": true, "volume": 60}`、`{"ok": false, "error": "no_session"}` などです。操作を受け付ける PC が無いときは HTTP 409 です。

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

## Spotify の再生履歴の取り込み

Spotify の[アカウントのプライバシー設定](https://www.spotify.com/account/privacy/)から取り寄せた再生履歴 (ZIP) を、記録に足せます。「拡張ストリーミング履歴」(全期間) と「アカウントデータ」の両方に対応します。

```bash
# 件数を調べるだけ (何も変えない)
docker run --rm -i --network none --memory 1g -v "$PWD/data":/data nowplaying-app python importer.py --dry-run - < my_spotify_data.zip
# 取り込む (先に data をバックアップする)
docker run --rm -i --network none --memory 1g -v "$PWD/data":/data nowplaying-app python importer.py - < my_spotify_data.zip
```

- 記録するのは、曲名、アーティスト、アルバム、時刻、聴いた長さだけです。IP アドレスなどは保存しません。
- ポッドキャストなど曲でないもの、1 秒未満、プライベートセッション (`--include-private` で含められます) は取り込みません。
- 同じファイルを何度取り込んでも、同じ再生は 1 回だけです。Agent が記録した時間と半分より多く重なる再生も取り込みません。
- 曲の長さは履歴に無いので、取り込んだ再生は 30 秒以上を 1 回と数えます。ジャンルとジャケットは後から順に調べます (1 曲 4 秒ほど)。
- 取り込んだあとも Spotify を二重に数えないように、Agent の「Spotify は統計に記録しない」をオンにしてください (Agent は `record: false` を付けて送り、サーバは表示と操作にだけ使います)。以後の Spotify の分は、新しい履歴を取り寄せて取り込みます。

## SoundCloud の再生履歴の取り込み

SoundCloud に個人データの開示を請求 (`dataprotection@soundcloud.com`) すると届く ZIP の、`play-history.csv` を記録に足せます。

```bash
# 件数を調べるだけ (何も変えない)
docker run --rm -i --network none --memory 1g -v "$PWD/data":/data nowplaying-app python importer.py --dry-run - < play-history.csv
# 取り込む (先に data をバックアップする。SoundCloud に問い合わせるので、ネットワークが必要)
docker run --rm -i --memory 1g -v "$PWD/data":/data nowplaying-app python importer.py - < play-history.csv
```

- ファイルにあるのは、再生した時刻、曲名、曲の URL だけです。**聴いた長さは推定**で、次の再生が始まるまで (長くても 4 分) にします。
- アーティストは、曲の公開情報にある**投稿者名**です。原曲のアーティストとは違うことがあります。**曲の URL が SoundCloud に送られます。** 削除や非公開で分からない曲は、URL にあるアカウント名にします。問い合わせない場合は `--no-lookup` を付けます。
- 調べた結果は `data/soundcloud-tracks.json` に残します。途中で失敗しても何も取り込まず、もう一度実行すると続きから調べます。
- SoundCloud が渡すのは、直近の約 1000 件だけです。同じ再生は 1 回だけなので、期間が重なるファイルを何度取り込んでも大丈夫です。
- ほかの取り込みや Agent の記録と、時間が半分より多く重なる再生は取り込みません。

## Apple Music の再生履歴の取り込み

[Apple のデータとプライバシー](https://privacy.apple.com/)で「Apple Media Services 情報」のコピーを取り寄せると、届く ZIP を記録に足せます。

```bash
# 件数を調べるだけ (何も変えない)。取り込むときは --dry-run を外す
docker run --rm -i --network none --memory 1g -v "$PWD/data":/data nowplaying-app python importer.py --dry-run - < Apple_Media_Services.zip
```

- Apple は列の説明を公開していないので、公開されている解析プログラムに合わせています。実際に取り寄せたファイル 1 件 (日本のアカウント、2026 年) で取り込めることを確認しました。形式は変わることがあります。必要な列が無いときは、ファイルにある列の名前を出して止まります。先に `--dry-run` で件数を確かめてください。
- 再生は `Apple Music Play Activity.csv` の、再生の終わり (`PLAY_END`) の記録を数えます。ソースは「Apple Music」です。
- このファイルにアーティスト名が無い場合は、同じ取り寄せの中のライブラリと再生の一覧から調べます。1 人に決まらない再生は取り込まず、件数を「アーティストが分からない」に出します。
- 記録するのは、曲名、アーティスト、アルバム、時刻、聴いた長さ、曲の長さだけです。
- 同じ再生は 1 回だけです。Agent が記録した時間と半分より多く重なる再生も取り込みません。

## Spotify の API から定期的に取り込む (任意)

Spotify の「最近再生した曲」(直近 50 曲まで) を 5 分ごとに取りに行きます。どの端末で聴いた曲も記録できます。

> **使う前に:** Spotify の [Developer Policy](https://developer.spotify.com/policy) (III.13) は、Spotify の内容を分析して利用統計や指標を作ることを禁じています。[規約](https://developer.spotify.com/terms)には、保存の期間などの制限もあります。この機能はそれに反すると読める使い方なので、アプリを停止されるなどの可能性を理解したうえで、自分の判断と責任で使ってください。一般公開するページには使わないでください。

必要なもの: Spotify Premium、ブラウザと Python のある PC。

1. [Spotify の開発者ページ](https://developer.spotify.com/dashboard)でアプリを作る (使う API は「Web API」)。**Redirect URI** に `http://127.0.0.1:8898/callback` を登録する。
2. PC で認可する。Client ID を聞かれ、ブラウザが開きます。Client secret は使いません。`--` の後ろは、サーバに結果を渡すコマンドです。

```bash
python tools/spotify_auth.py -- ssh user@server docker exec -i nowplaying python spotify.py --set-token
```

サーバの操作は次のとおりです。

```bash
docker compose exec app python spotify.py --check        # 読めるかを確かめる (何も記録しない)
docker compose exec app python spotify.py --disconnect   # 認可を消して、取得をやめる
```

- **認可は 6 か月で切れます。** 期限はページの下に出ます。切れたら 2. をもう一度実行します。
- 認可の内容は `data/spotify.json` に保存します。`data` のバックアップにも含まれるので、扱いに注意してください。
- **聴いた長さは推定です。** API の再生した時刻を、聴き終わった時刻とみなし (Spotify の説明には明記がありません)、曲の長さ (前の曲の時刻からの間隔が短ければ、そこまで) を聴いたことにします。ポッドキャストは含まれません。
- 一度に取れるのは直近 50 曲までです。サーバを長く止めていた分は、上の履歴の取り込みを使ってください。
- **二重に数えないために**、Agent が記録した時間、取り込み済みの履歴と重なる分は取り込みません。あとから Spotify の履歴を取り込むと、同じ時間の推定は実際の長さに入れ替わります。同じ曲を Agent でも記録する場合は、Agent の「Spotify は統計に記録しない」をオンにしてください。
- 以前の版の Last.fm からの取り込みは、Last.fm の API の有料化に伴って廃止しました。取り込み済みの記録は残り、出典も表示します。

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
| `GET /api/spotify` | Spotify からの取得の状況 (認可していなければ `enabled: false`) |
| `GET /api/control` | この相手が操作できるか (`allowed`)、受け付ける PC があるか (`available`) |
| `POST /api/control` | PC の操作 ([詳しく](#pc-の操作)) |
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
