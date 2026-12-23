#!/usr/bin/env bash
# Mac で作った解析結果（data/style/style_stats.json と fewshot.jsonl）をラズパイへ送る。
#   deploy/scripts/push_style.sh <ユーザー>@<ラズパイ>
# ラズパイ側は ~/elf-elysia/data/style/ に置く。bot はファイルの更新を検知し、再起動なしで次の発言から使う。
# 解析結果は Git に入れない（data/ は .gitignore）ので、/update では届かない。このスクリプトで送る。
set -euo pipefail

TARGET="${1:?usage: $0 user@host}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
STYLE="${ELF_STYLE_DIR:-$ROOT/data/style}"
REMOTE_DIR="${ELF_REMOTE_DIR:-elf-elysia}"

# 空ファイルや壊れた JSON でラズパイの設定を上書きしない
# 統計（style_stats.json）は台詞が少ないうちは作らないので、ある場合だけ送る
FILES=("$STYLE/fewshot.jsonl")
if [[ -e "$STYLE/style_stats.json" ]]; then
  python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$STYLE/style_stats.json"
  FILES+=("$STYLE/style_stats.json")
fi
if [[ ! -s "$STYLE/fewshot.jsonl" ]]; then
  echo "$STYLE/fewshot.jsonl が空のため送らない" >&2
  exit 1
fi

ssh "$TARGET" "mkdir -p $REMOTE_DIR/data/style"
# rsync は一時ファイルに書いてから名前を変えるため、bot が途中の状態を読むことはない
rsync -t "${FILES[@]}" "$TARGET:$REMOTE_DIR/data/style/"
echo "送信した: $TARGET:$REMOTE_DIR/data/style/"
