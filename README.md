# elf-elysia

崩壊3rdの武装人形「妖精エリ」（英名 Elf Elysia。エリシアを原型にした人形）の口調で話す、個人用のマルチモーダルDiscord botのプロトタイプ。

- LLM: 会話エンジンを3種類から `ELF_BACKEND` で選ぶ。
  - `meta`: [Meta Model API](https://dev.meta.ai/docs)（`muse-ember-1.1`）。OpenAI 互換の API を `openai` ライブラリで呼ぶ。Raspberry Pi 3 でも動く。2026-12-23 から使っている。
  - `genai`（設定を省略したときの既定）: 公式の Python ライブラリ `google-genai` で Gemini API を直接呼ぶ。Raspberry Pi 3 でも動く。
  - `antigravity`: [Google Antigravity SDK](https://antigravity.google/docs/sdk/overview/)。SDK のハーネスが ARMv8.1 以上の CPU を要するため、Pi 3・Pi 4 では動かない（Mac では動く）。
- 常時起動の仲介サーバー: Raspberry Pi 3（64bit OS、メモリ1GB。systemd のユニットを役割ごとに分ける）
- 録画の解析（文字起こし・話者判定・頻度解析）: Mac。ユーザーが自分でプレイして録画した動画を使う
- 音声合成の学習: GPUサーバー（推論の置き場所は未定。[docs/roadmap.md](docs/roadmap.md) の段階4を参照）
- 入力: 文字、画像、ボイスメッセージ（音声）、動画、PDF
- 出力: 文字、ボイスチャンネルでの読み上げ（音声合成サーバーを用意した場合）

外部に公開しない、個人利用のためのbotである。収集したデータ・音声モデルも再配布しない。

ボトルネックの一覧は [docs/bottlenecks.md](docs/bottlenecks.md)、今後の進め方は [docs/roadmap.md](docs/roadmap.md) にまとめた。

## 構成

```text
             Discord
                │（Gateway: ラズパイから外向きに接続。ポート開放は不要）
┌───────────────▼──────────────────────────────┐
│ Raspberry Pi 3（64bit OS, 1GB）               │
│  elf-bot.service        Discord bot 本体      │──── Meta Model API（または Gemini API）
│  elf-notify@.service    失敗時に Discord 通知  │
└───────▲───────────────────────┬──────────────┘
        │ git push → /update     │ HTTP /tts（読み上げ。使う場合のみ）
        │（style_stats.json,     │
        │  fewshot.jsonl）       ▼
┌───────┴──────────────┐  ┌──────────────────────────────┐
│ Mac                   │  │ 音声合成の推論（GPU サーバー │
│  録画 → 文字起こし →   │  │ または Mac。未定）           │
│  話者判定 → 頻度解析 → │  │  elf-tts.service（中継）     │
│  例文選定 → 学習データ │  └──────────────────────────────┘
└───────┬──────────────┘
        │ 学習データ（wavs/, esd.list）を手動で送る
┌───────▼──────────────┐
│ GPU サーバー（学習）   │
└──────────────────────┘
```

### ディレクトリ

| パス | 内容 |
| --- | --- |
| `src/elf_elysia/bot/` | Discord の受信・送信、スラッシュコマンド、ボイスチャンネル再生 |
| `src/elf_elysia/engine.py` | 会話の管理（チャンネルごとの会話、同時数の上限、費用の上限）と Antigravity 版 |
| `src/elf_elysia/genai_backend.py` | Gemini API を直接呼ぶ版と、meta 版と共通の処理（履歴の保存、要約、再試行、予備のモデル） |
| `src/elf_elysia/meta_backend.py` | Meta Model API（Muse Ember）を呼ぶ版 |
| `src/elf_elysia/bot/attention.py` | 会話の流れを見て参加するかを決めるための記録と質問 |
| `src/elf_elysia/memory.py` | 長期記憶の保存と、覚えることを選ぶ指示 |
| `src/elf_elysia/updater.py` | `/update` の中身（GitHub から更新、失敗したら元に戻す） |
| `src/elf_elysia/persona.py` | `config/persona.yaml` と解析結果から system instructions を組み立てる |
| `src/elf_elysia/usage.py` | トークン使用量の記録、1日・1か月の推定費用の上限 |
| `src/elf_elysia/corpus/` | 話し言葉の取得・文字起こし・話者判定・頻度解析・例文選定・学習データ書き出し |
| `src/elf_elysia/tts/` | 音声合成の中継サーバーと、そのクライアント |
| `config/persona.yaml` | 人物像・口調の規則（手書き） |
| `config/sources.yaml` | 話し言葉の取得元 |
| `deploy/systemd/pi/`, `deploy/systemd/gpu/` | systemd のユニット |
| `deploy/scripts/` | ラズパイへの配置、導入、解析結果の送信、失敗通知 |

### 会話の扱い

- チャンネル（DMはユーザー）ごとに1つの会話を持ち、bot を再起動しても続きから話せる。
- 直接呼ぶ版（`ELF_BACKEND=meta` と `genai` で共通）:
  - 発言を `data/state/history.sqlite3` に保存し、毎回それまでの発言を付けて送る。
  - 画像・音声などの中身は送ったその回だけモデルに渡し、履歴には「[画像: a.png]」のような文字だけを残す。過去の画像を毎回送り直さないため、入力トークンが増えにくい。その代わり、後の発言で同じ画像を見直すことはできない。
  - 直前の入力が `ELF_COMPACTION_TOKENS`（既定16,000）を超えたら、直近の数往復を残して古い発言を要約し、system instructions の末尾に付ける。
  - 混雑（503 など）のときは待って再試行し、それでも失敗したら `ELF_FALLBACK_MODELS` のモデルを順に試す。回数制限（429）は再試行しない。
  - 思考の量（thinking level）は、`ELF_THINKING_LEVEL=auto`（既定）ならメッセージごとに決める。短いあいさつは minimal、雑談は low、添付や相談は medium、計算・コード・理由の説明・長文は high（`ELF_THINKING_MAX` が上限）。規則は `src/elf_elysia/thinking.py`。モデルが受け付けない値は近い値に寄せる（flash-lite 系は xhigh 不可、hydrogen は minimal 不可）。
  - モデルに関数呼び出しは渡さない。使えるツールは、Meta 版のネット検索だけ。
  - 返事に、意味の通らない外国語の切れ端（「それ eas と」など）が混ざっていたら、送る前に1回だけ直させる。
- Meta 版（`ELF_BACKEND=meta`）だけの違い:
  - ボイスメッセージ（ogg）は API が受け付けないため、ffmpeg で mp3 に変換して送る。HEIC の画像は使えないので、その旨を返す。
  - 思考の量を必ず指定する（省略すると最大の `max` になり、遅く高くなる）。思考のトークンも出力の上限に数えられるため、`ELF_MAX_OUTPUT_TOKENS` に思考の分を足した値を上限として送る。
  - ネット検索（`ELF_WEB_SEARCH=true`）: 検索するかどうかはモデルが決め、1つの返事で最大 `ELF_SEARCH_MAX_CALLS` 回。参考にしたページを返事の下に付ける。1,000回で $2.50 かかり、推定費用と月の上限に含める。添付があるときと短いあいさつでは使わない。検索が失敗したら、検索なしで返事をする。
  - 有料（無料枠は無い）。API 側には使用量を止める上限が無いため、`ELF_MONTHLY_BUDGET_USD` を必ず設定する。残り（上限 − 今月の推定費用）は、bot のステータス欄に `Balance: $2.98` の形で出る。1分ごとと返事のたびに計算し直す。
- Antigravity 版（`ELF_BACKEND=antigravity`）: 会話の保存・要約・再試行を SDK とハーネスが行う。1会話につきハーネスが1プロセス動く（macOS arm64 で約116MB）。組み込みツールは全て無効にし、ポリシーでも拒否している。
- 同時に開く会話は `ELF_MAX_AGENTS`（既定1）まで。古い会話から閉じ、次に話しかけられたら保存から再開する。
- `data/style/` の解析結果や `config/persona.yaml` を更新すると、次の発言から新しい設定で会話を開き直す（履歴は引き継ぐ）。

## 使い方（Mac で試す）

### 1. 準備

無料枠で始める場合の詳しい手順（プロジェクトとAPIキーの作成から Discord での会話まで）は [docs/setup_free_tier.md](docs/setup_free_tier.md) にまとめた。

1. [Discord Developer Portal](https://discord.com/developers/applications) でアプリケーションを作り、Bot のトークンを発行する。
2. Bot の設定で **Message Content Intent** を有効にする。
3. OAuth2 の URL Generator で `bot` と `applications.commands` を選び、権限は「チャンネルを見る」「メッセージを送信」「スレッドでメッセージを送信」「メッセージ履歴を読む」を付けて、自分だけのサーバーに招待する。
4. [Google AI Studio](https://aistudio.google.com/) で Gemini API キーを作る。無料枠の利用規約ではデータの扱いが有料枠と異なるため、規約を確認したうえで有料枠を推奨する。
5. 有料枠は前払い（Prepay）にし、毎月決まった額（例: $10）だけ入金する。残高が0になると API が止まる（HTTP 402）ため、それ以上は請求されない。AI Studio の Spend ページでプロジェクトの月の上限も設定する。bot 側でも `ELF_MONTHLY_BUDGET_USD` で同じ額を上限にする。

### 2. 設定

```bash
cp .env.example .env
```

`.env` に `ELF_DISCORD_TOKEN`、`GEMINI_API_KEY`、`ELF_ALLOWED_USER_IDS`（自分のDiscordユーザーID）を入れる。

### 3. 動作確認

```bash
uv sync
```

```bash
uv run elf-bot --check
```

`--check` は API を呼ばずに、設定と system instructions を表示する。

```bash
uv run elf-bot --cli
```

`--cli` は Discord を使わずに端末で会話する（Gemini API を呼ぶ）。

```bash
uv run elf-bot
```

Discord bot として起動する。bot にメンションするか、DM を送るか、`ELF_CHANNEL_IDS` のチャンネルで話しかける。

### 返事をするかどうか

| 発言 | 動き |
| --- | --- |
| メンション、エリへの返信、DM | 必ず返事をする。メンションだけなら、同じ人の直前の発言（10分以内で、まだ返事をしていないもの）に答える |
| 会話用のチャンネル（`ELF_CHANNEL_IDS` とその中のスレッド）で、名前（エリ）を呼ぶ | 必ず返事をする |
| 会話用のチャンネルで、エリが最後に返事をした人の続きの発言（10分以内で、間にほかの人や bot が話していないとき） | 必ず返事をする |
| 会話用のチャンネルで、ほかの人や bot へのメンション | 返事をしない（名前が入っていても同じ） |
| 会話用のチャンネルで、ほかの人や bot の発言への返信 | エリと話している最中か、名前かエリへのメンションが関わるときだけ、参加するかを決める。それ以外は返事をしない |
| 会話用のチャンネルの、そのほかの発言 | 直前の会話をモデルに見せて、参加するかを決める |
| ほかの bot の発言 | 会話用のチャンネルでメンションされたときだけ、短く返事をする。続けて2回まで。人が発言すると、また返事をする |
| 会話用でないチャンネルの発言 | メンションか返信がなければ、読まない |

返事をしなかった発言も、チャンネルごとに直近の12件まで覚えておき、次に返事をするときに一緒に渡す。判定と返事のために、許可したユーザーとほかの bot の発言が API に送られる。許可していない人の発言は送らない。ただし、許可したユーザーがその発言に直接返信してエリに話しかけたときは、返信先として送る。

返事は、返信の形にせず、ふつうの発言として送る。相手が返信で話しかけたときは、返信先を5件までさかのぼって読む（同じチャンネルの中だけ）。直接の返信先の画像なども読むが、URL があるときは、ネット検索を使えるように添付を読まない。

判定の基準は `src/elf_elysia/bot/attention.py` の `JUDGE_INSTRUCTION` にある。判定をやめるときは、`config/bot.env` の `ELF_JOIN_BY_CONTEXT` を false にする。

会話できる場所を限定するときは、`.env` の `ELF_ONLY_CHANNEL_IDS` にチャンネルかスレッドの ID を書く。ほかの場所（DM、親のチャンネル、隣のスレッドを含む）では、メンションされても返事をしない。書いた場所は、会話用のチャンネルとして扱う。スラッシュコマンドは、どの場所でも使える。

### 長期記憶

チャンネルの会話（短期）とは別に、相手について長く役立つことを覚え、どのチャンネルでも使う（`src/elf_elysia/memory.py`）。

| | 短期（会話の履歴） | 長期 |
| --- | --- | --- |
| 中身 | その場のやり取り | 呼び方、好み、研究の内容、日付の決まった予定、約束 |
| 範囲 | チャンネルごと | 相手ごと。すべてのチャンネル |
| `/elf reset` | 忘れる | 残る |
| 保存場所 | `data/state/history.sqlite3` | `data/state/memory.sqlite3` |

- 覚えるとき: 「覚えておいて」「忘れて」と頼まれたとき、最後の返事から10分たったとき、調べていない発言が20件たまったとき。モデルを1回呼ぶ。エリが返事をした、文字の発言だけを調べる（声と画像の中身は調べない）。
- 予定は、日付を過ぎると消える。件数の上限は `ELF_MEMORY_MAX_ITEMS`。
- 鍵・長い数字・メールアドレスなどに見えるものは、プログラムが書き込みを断る。住所などの文章は、モデルへの指示で避けているだけで、必ず防げるわけではない。
- 覚えた内容は、その人に返事をするたびに API に送られる。やめるときは、`config/bot.env` の `ELF_LONG_TERM_MEMORY` を false にする。

### スラッシュコマンド

名前と説明は `src/elf_elysia/bot/command_names.py` で変えられる。処理は `src/elf_elysia/bot/client.py` にある。

| コマンド | 内容 |
| --- | --- |
| `/elf reset` | 使ったチャンネル（スレッド・DM）の会話を忘れて、新しく始める。「はい」を押すまで何もしない。ほかのチャンネルの会話・長期記憶・人格は変わらない |
| `/elf memory` | 自分について覚えていること（長期記憶）を見る。メニューで1つ選び、「はい」を押すと忘れる |
| `/elf mute` / `/elf unmute` | 黙らせる / また話してもらう。すべてのチャンネルと DM に効き、再起動や `/update` のあとも `/elf unmute` まで続く。黙っている間の発言は API に送らず、会話履歴にも残らない |
| `/update` | GitHub から更新して再起動する（管理者のみ） |

使用量と費用はダッシュボードで見る。ボイスチャンネルの操作（join・leave・speak・say）と、usage・prompt は使わないので外した（2027-01-01）。戻すときは、コミット `920db99` の `client.py` を参照する。

## 話し言葉の収集と解析

```bash
uv sync --extra collect --extra nlp
```

手作業で集めた台詞（1行1台詞）がある場合。`相手の言葉<タブ>台詞` と書くと、相手の言葉も例文に入る:

```bash
uv run elf-corpus import-lines lines.txt --source manual
```

```bash
uv run elf-corpus analyze
```

```bash
uv run elf-corpus fewshot -n 40
```

`data/style/style_stats.json`（語尾・一人称・記号などの頻度）と `data/style/fewshot.jsonl`（例文）ができ、bot は次の発言からこれを使う。プロンプトに入れる話し方の例は、`fewshot.jsonl` の台詞だけである。台詞が数十件たまるまでは、頻度が偏るので `analyze` を省く。

録画から集める手順（Mac で行う。`uv sync --extra collect --extra nlp --extra asr --extra speaker` が必要）:

1. ゲームの設定で BGM と効果音の音量を0にし、ボイスだけを出して録画する（声の分離を省けて、精度も上がる）。
2. 録画ファイルを `data/recordings/` に置く。
3. `data/corpus/reference/` に、妖精エリだけが話している区間の音声を数本（合計1分程度）置く（話者判定の基準になる）。
4. `uv run elf-corpus fetch` で取り込む（複製せず、リンクを張る）。
5. `uv run elf-corpus run-all --skip-separate --device cpu` で、文字起こし → 話者判定 → 頻度解析 → 例文選定を順に行う。BGM が入った録画は `--skip-separate` を外す。
6. `uv run elf-corpus status` で各段階の件数を確認する。
7. `data/style/` を commit して push し、Discord で `/update` を実行すると、ラズパイに届く。
8. 音声合成を学習する場合は、`uv run elf-corpus export-tts` で学習データ（`wavs/` と `esd.list`）を書き出し、GPUサーバーへ送る。

取得元の利用規約と権利については [docs/bottlenecks.md の「権利・規約」](docs/bottlenecks.md#g-権利規約) を先に読む。

## ラズパイへの配置と更新

oniya-bot と同じ形にしている。ラズパイのホームに GitHub から取得したフォルダ（`~/elf-elysia`）を置き、ふだん使うユーザーとして systemd で動かす。更新は Discord の `/update` で行う。

前提: 64bit の OS（`uname -m` が `aarch64`）。ラズパイでは `ELF_BACKEND=genai`（既定）で使う。Raspberry Pi 3（メモリ1GB）では `ELF_MAX_AGENTS=1` のまま使い、swap（zram）を有効にしておく。

### 初回

ラズパイに ssh で入り、次を実行する（リポジトリを非公開にした場合は、先に読み取り専用の鍵（deploy key）を登録しておく）。

```bash
git clone <リポジトリのURL> ~/elf-elysia
```

```bash
cd ~/elf-elysia && sudo ./deploy/scripts/install_pi.sh
```

導入スクリプトは次を行う。何度実行してもよい。

1. ffmpeg が無ければ入れる。
2. uv が無ければ、ふだん使うユーザーに入れる。
3. `uv sync --frozen --no-dev` で依存を入れる（解析用の追加分は入れない）。
4. `~/elf-elysia/.env` が無ければ `.env.example` から作る（権限 600）。
5. `deploy/systemd/pi/` のユニット（`elf-bot.service`、`elf-notify@.service`）を、ユーザー名とフォルダを埋めて登録し、起動する。

`.env` には Mac と同じ値を入れる（モデルなどの設定は `config/bot.env` にあるので、書かなくてよい）。データ（会話の保存、使用量）は `~/elf-elysia/data/` に置かれる。

```bash
journalctl -u elf-bot -f
```

### 設定の置き場所

| ファイル | 内容 | 変え方 |
| --- | --- | --- |
| `config/bot.env`（Git で管理） | モデル、思考の量、費用の上限、単価など、秘密でない設定 | push して `/update` |
| `.env`（Git に入れない） | トークン、API キー、Discord の ID、ダッシュボードの認証 | ラズパイの `~/elf-elysia/.env` を ssh で直接変える |

同じ項目が両方にあると `.env` が優先される。`.env` には秘密情報とその機械だけの設定だけを書く。ssh が必要なのは、新しい API キーを足すときと、systemd のユニットを変えたとき（`install_pi.sh` を実行し直す）だけ。

### 更新（`/update`）

作業は「GitHub の `main` に push する → Discord で `/update` を実行する」の2つだけで、ラズパイへの ssh（Tailscale）は要らない。

1. Mac で変更を commit し、GitHub の `main` に push する。
2. Discord で `/update` を実行する（使えるのは Discord のアプリの持ち主と `ELF_ADMIN_USER_IDS` の人だけ）。
3. bot が次を順に行う。どこかで失敗したら元のコミットに戻し、古いコードのまま動き続ける。
   1. `git fetch` で GitHub の最新を取得する。
   2. ラズパイ側に手で変更したファイルが無いことを確かめ、`git merge --ff-only` で最新にする。
   3. `uv sync --frozen --no-dev` で依存をそろえる。
   4. 新しいコードを読み込めるか（import できるか）と、設定に足りないもの（API キーなど）が無いかを別のプロセスで確かめる。
4. 成功したら bot が自分で終了し、systemd（`Restart=always`）が新しいコードで起動し直す。戻ったら、`/update` を打った人にだけ見える返事で知らせる。

すでに最新のときは何もしない（再起動もしない）。`.env` だけを変えたときは、ラズパイで `sudo systemctl restart elf-bot` を実行する。解析結果（`data/style/`）も Git に入っているので、push と `/update` で届く。`data/` のほかの場所は Git に入れない。

## ダッシュボード（elysia.genchan-omega.dev）

oniya-bot と同じ形の、読み取り専用の Web ページ。bot と同じプロセスで動き、ラズパイの中の `127.0.0.1:8788` だけで待ち受ける。外からは Cloudflare Tunnel を通して開き、Cloudflare Access でログインした人だけが見られる。

| ページ | 内容 |
| --- | --- |
| 概要 | コードの版、起動してからの時間、今日と今月の使用量、直近24時間の警告とエラーの数、メモリ、設定 |
| 使用量 | 日ごとのトークン数と推定額 |
| ログ | bot のログ（警告以上・エラーのみに絞る、文字で探す）。`data/state/logs.sqlite3` に `ELF_LOG_DAYS` 日分残す |
| 会話 | チャンネルごとの発言と、要約（覚え書き）。添付ファイルの中身は保存していない |
| 設定 | 人物設定（system instructions）と、秘密情報を除いた設定 |

認証: bot は Access が付ける JWT（`Cf-Access-Jwt-Assertion`）を、チームの公開鍵で検証する。`ELF_CF_ACCESS_TEAM_DOMAIN` と `ELF_CF_ACCESS_AUD` が無ければ全て拒否するので、Access の設定を間違えて公開しても中身は見えない。手元で試すときだけ `ELF_DASHBOARD_INSECURE=true`。

Cloudflare の設定（2026-12-09 に設定済み）:

1. Zero Trust → Access コントロール → アプリケーションに、セルフホスト型のアプリ `elysia`（宛先 `elysia.genchan-omega.dev`）を作り、oniya-bot と同じポリシー（持ち主だけ許可）を付ける。
2. アプリの AUD タグを `.env` の `ELF_CF_ACCESS_AUD` に、チームのドメイン（`<チーム名>.cloudflareaccess.com`）を `ELF_CF_ACCESS_TEAM_DOMAIN` に書く。
3. ラズパイのトンネル（oniya-bot と共用）に、公開アプリケーション `elysia.genchan-omega.dev` → `http://localhost:8788` を足す。
4. `.env` に `ELF_DASHBOARD_PORT=8788` を書いて bot を起動し直す。

## 音声合成（学習と推論）

1. 学習は GPU サーバーで、GPT-SoVITS または Style-Bert-VITS2 のリポジトリの手順で行う。
2. 推論（読み上げ）を動かすマシンに、このリポジトリを置き、`deploy/env/tts.env.example` を `/etc/elf-elysia/tts.env` にコピーして値を入れる。
3. `deploy/systemd/gpu/` のユニットを `/etc/systemd/system/` に置き、`elf-tts.service` を有効にする。合成エンジン本体は別に動かす。

音声合成のモデルができるまでは `ELF_TTS_BACKEND=dummy` でビープ音を返し、配線だけを確認できる。

## テスト

```bash
uv run pytest
```

Discord・Gemini API・GPU を使わずに、会話管理（偽のAgent）、プロンプトの組み立て、頻度解析、例文選定、話者判定の判定処理、音声合成サーバーとクライアントの通信を確認する。

## 開発環境

Antigravity（IDE）・Claude Code・Codex のどれで作業しても同じ規則になるよう、作業規則を [AGENTS.md](AGENTS.md) にまとめた。
