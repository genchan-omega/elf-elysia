# 無料枠で動かすまでの手順

Gemini API の無料枠で、このbotを Mac 上で動かすまでの手順。2026-12-03 時点の公式ページをもとに書いた。
画面の名前が公式ページに書かれていない手順には「（画面名は未確認）」と付けた。

## 全体の流れ

1. Gemini API 用に、新しいプロジェクトを作る
2. そのプロジェクトで API キーを作る
3. Discord の bot を作り、自分のサーバーに招待する
4. 自分のユーザーIDとサーバーIDを控える
5. `.env` に書く
6. Mac で動かす（設定の確認 → 端末で会話 → Discord で会話）
7. （後で）ラズパイに置く

| 手順 | 作業する場所 | できるもの |
| --- | --- | --- |
| 1・2 | Google Cloud コンソール、Google AI Studio | Gemini API キー |
| 3 | Discord Developer Portal | bot のトークン、招待済みの bot |
| 4 | Discord アプリ | ユーザーID、サーバーID |
| 5・6 | Mac の端末 | 動いている bot |

## 1. 新しいプロジェクトを作る

他の bot と回数の上限を分け合わないように、この bot 専用のプロジェクトを作る。上限はプロジェクトごとにかかる。

### 方法A: AI Studio のキー作成画面で作る（2026-12-04 に実施して確認）

1. https://aistudio.google.com/api-keys を開き、**API キーを作成** を押す。
2. 「インポートしたプロジェクトを選択」の欄を開き、**プロジェクトを作成** を選ぶ。
3. 「プロジェクトに名前を付ける」の欄に、最初から入っている文字を消してから `elf-elysia` と入れる。
   - 使える文字は英字・数字・ハイフン・引用符・スペース・感嘆符。日本語が残っているとエラーになる。
4. **プロジェクトを作成** を押す。数秒で「新しいプロジェクトが作成されました」と出て、キー作成の画面に戻る。

この方法で作ったプロジェクトは、支払い方法がつながっていない無料枠の状態で作られた（キー一覧の「請求階層」が「無料枠」）。

### 方法B: Google Cloud コンソールで作り、AI Studio に取り込む（公式ページに手順がある）

1. https://console.cloud.google.com/projectcreate でプロジェクトを作る。請求先アカウント（支払い方法）はつながない。
2. AI Studio の **Dashboard** → **Projects** → **Import projects** で取り込む。
3. 無料枠を使う前に「プロジェクトの確認（verification）」を求められる場合がある。

## 2. API キーを作る

1. 方法Aで作った場合は、キー作成の画面でプロジェクトが `elf-elysia` になっていることを確認する。
   - 他の bot のプロジェクトを選ばないように、プロジェクト名を確認する。
2. 「キー名の設定」に `elf-elysia bot` など分かる名前を入れ、**キーを作成** を押す。
3. キー一覧に新しいキーが出る。キーの行のコピーのボタンでキーをコピーし、手順5で `.env` に直接貼る。
4. （推奨）キー一覧で、キーの **Unrestricted** の表示にマウスを合わせる → **Add restrictions** → **Restrict to Gemini API only** → **Restrict key**。
   キーが漏れても、Gemini API 以外には使えなくなる。

注意:

- キーはパスワードと同じに扱う。Git に入れない、チャットに貼らない。
- 長い間使わないキーは、制限を付けていないと自動でブロックされる（2026年5月以降の仕様）。

## 3. Discord の bot を作る

1. https://discord.com/developers/applications を開き、**New Application** で作る（名前は例: 妖精エリ）。
2. 左の **Bot** を開く。
   1. **Reset Token** を押し、表示されたトークンをコピーする（手順5で `.env` に直接書く）。
   2. **Message Content Intent** をオンにして保存する。オフのままだと、bot がメッセージの本文を読めない。
3. 左の **OAuth2** → **URL Generator** を開く。
   1. SCOPES: `bot` と `applications.commands` にチェックする。
   2. BOT PERMISSIONS: `View Channels`、`Send Messages`、`Send Messages in Threads`、`Read Message History` にチェックする（読み上げを使うときは `Connect` と `Speak` も）。
   3. 一番下に出たURLをブラウザで開き、自分だけが入っている Discord サーバーを選んで招待する。

## 4. ユーザーIDとサーバーIDを控える

1. Discord アプリの **ユーザー設定** → **詳細設定** → **開発者モード** をオンにする。
2. 自分のアイコンを右クリックして **ユーザーIDをコピー**。
3. サーバーのアイコンを右クリックして **サーバーIDをコピー**。
4. （任意）メンションしなくても返事をさせたいチャンネルを右クリックして **チャンネルIDをコピー**。

## 5. `.env` に書く

```bash
cd ~/university/elf-elysia
```

```bash
cp .env.example .env
```

`.env` をエディタで開き、次の行に値を入れる（`=` の後ろに書く。引用符は付けない）。`.env` は `.gitignore` に入っているので、Git には入らない。

| 項目 | 入れる値 |
| --- | --- |
| `ELF_DISCORD_TOKEN` | 手順3でコピーしたトークン |
| `GEMINI_API_KEY` | 手順2でコピーしたキー |
| `ELF_ALLOWED_USER_IDS` | 手順4の自分のユーザーID（他の人には返事をしない） |
| `ELF_GUILD_IDS` | 手順4のサーバーID（スラッシュコマンドがすぐに出る） |
| `ELF_CHANNEL_IDS` | 任意。手順4のチャンネルID |
| `ELF_ONLY_CHANNEL_IDS` | 任意。会話できる場所を限定するときの、チャンネルかスレッドの ID |
| `ELF_DAILY_BUDGET_USD` | `0`（無料枠なので上限は使わない） |
| `ELF_MONTHLY_BUDGET_USD` | `0`（同上） |

その他の項目は既定のままでよい。

## 6. Mac で動かす

### 6-1. 設定を確認する（API は呼ばない）

```bash
uv sync
```

```bash
uv run elf-bot --check
```

`discord token` と `gemini api key` が「設定済み」、`allowed users` に自分のIDが出ていれば次へ進む。

### 6-2. 端末で会話する（Gemini API を呼ぶ）

```bash
uv run elf-bot --cli
```

何か話しかけて、妖精エリの口調で返事が返ってくることを確認する。返事の下に、使ったトークン数と有料枠だった場合の推定額が出る。終わるときは何も入力せずに Enter を押す（`/reset` で履歴を消せる）。

### 6-3. Discord で会話する

```bash
uv run elf-bot
```

1. 端末に `ログインした:` で始まるログが出るのを待つ。
2. Discord で bot にメンションするか、DM を送る。`ELF_CHANNEL_IDS` を設定したチャンネルでは、メンションなしで話しかけられる（会話の流れを見て参加する）。
3. 画像やボイスメッセージも送って、内容を理解した返事が来るかを確かめる。
4. ダッシュボードで、トークン数と「有料枠だった場合の推定額」を見る。
5. 止めるときは端末で `Ctrl+C`。

## 7. （後で）ラズパイに置く

Mac で問題なく動いてから行う。手順は [README.md の「ラズパイへの配置と更新」](../README.md#ラズパイへの配置と更新) を見る。
ラズパイには Tailscale などで ssh 接続できるようにしておく。

- ラズパイで動かし始めたら、Mac で動かしている bot は止める（同じトークンで2つ動かすと、両方が返事をする可能性がある）。

## うまくいかないとき

| 症状 | 考えられる原因 | 対処 |
| --- | --- | --- |
| `--check` でトークンやキーが「未設定」 | `.env` の場所か項目名の誤り | `.env` がリポジトリの最上位にあるか、項目名が表と同じかを確認する |
| `--cli` で認証エラー | キーの誤り、またはキーを作ったプロジェクトが無料枠を使えない状態 | キーをコピーし直す。AI Studio でプロジェクトの確認（verification）の案内が出ていないかを見る |
| `設定の誤り: ELF_ALLOWED_USER_IDS に数字以外の値…` | ユーザー名を入れている | 手順4の「ユーザーIDをコピー」で取った数字（17〜20桁）を入れる |
| 「とっても混んでるみたい」と返ってくる、または `--cli` で応答待ちの時間切れ | モデルが混み合っている（HTTP 503）。2026-12-04 の深夜に gemini-4-hydrogen の無料枠で実際に起きた | 時間をおく。急ぐ場合は `.env` に `ELF_MODEL=gemini-3.5-flash-lite` を書いて別のモデルを使う |
| 「1分くらい休んでから」と返ってくる | 無料枠の回数の上限に達した | 少し待つ。上限は AI Studio の https://aistudio.google.com/rate-limit で確認できる |
| メンションしても返事が無い | Message Content Intent がオフ、または `ELF_ALLOWED_USER_IDS` が違う | 手順3-2と手順4を確認する。端末のログに警告が出ていないかを見る |
| スラッシュコマンドが出ない | `ELF_GUILD_IDS` が未設定 | 設定して bot を起動し直す。未設定だと反映に時間がかかる |
| 「あら…ちょっと調子が悪いみたい」と返ってくる | その他のエラー | 端末のログに出たエラーの内容を確認する |

## 参考

- [Gemini API キー（公式）](https://aistudio.google.com/docs/api-key)
- [Gemini API のレート制限（公式）](https://aistudio.google.com/docs/rate-limits)
- [Gemini API の料金（公式）](https://aistudio.google.com/docs/pricing)
