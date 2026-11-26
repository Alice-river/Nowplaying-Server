#!/bin/sh
# Last.fm の設定を .env に書いて反映し、読めるかを確かめる。
# 使い方: sudo sh set-lastfm.sh [compose.yml のあるフォルダ]
# ユーザー名と API キーは、画面の質問に答える (または標準入力に 2 行で渡す)。引数には書かない。
set -eu
cd "${1:-$(dirname "$0")/..}"
test -f compose.yml || { echo "compose.yml がありません: $(pwd)" >&2; exit 2; }
trap 'if [ -t 0 ]; then stty echo; fi' EXIT

if [ -t 0 ]; then printf 'Last.fm のユーザー名: '; fi
IFS= read -r user
if [ -t 0 ]; then printf 'API キー (入力は表示されません): '; stty -echo; fi
IFS= read -r key
if [ -t 0 ]; then stty echo; echo; fi
# 改行コードと、前後の空白だけを除く
user=$(printf '%s' "$user" | tr -d '\r' | sed 's/^ *//; s/ *$//')
key=$(printf '%s' "$key" | tr -d '\r' | sed 's/^ *//; s/ *$//')
printf '%s' "$user" | grep -Eq '^[A-Za-z][A-Za-z0-9_-]{1,14}$' || { echo 'ユーザー名の形が違います。' >&2; exit 2; }
printf '%s' "$key" | grep -Eq '^[0-9a-fA-F]{32}$' || { echo 'API キーは 32 文字の英数字です (Shared secret ではありません)。' >&2; exit 2; }

# キーを書くので、.env は管理者だけが読めるようにする
touch .env
temp=$(mktemp .env.XXXXXX)
grep -Ev '^LASTFM_(USER|API_KEY)=' .env > "$temp" || true
printf 'LASTFM_USER=%s\nLASTFM_API_KEY=%s\n' "$user" "$key" >> "$temp"
chmod 600 "$temp"
mv "$temp" .env

docker compose up -d
sleep 5
docker compose exec -T app python lastfm.py --check
