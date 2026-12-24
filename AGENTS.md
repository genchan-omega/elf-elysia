# AGENTS.md

このリポジトリで作業するAI（Antigravity のエージェント、Claude Code、Codex など）向けの規則。

## 前提

- 個人用の Discord bot。外部に公開しない。収集データ・音声モデル・生成音声を再配布する機能を作らない。
- Python 3.12 と uv を使う。依存の追加は `uv add`、任意機能は `[project.optional-dependencies]` に置く。
- `google-antigravity` は 0.1 系（Alpha）である。SDK の型や引数を推測で書かず、`.venv/lib/python3.12/site-packages/google/antigravity/` の実装を確認してから使う。

## 守ること

- 秘密情報（Discord トークン、Meta・Gemini の API キー、Webhook URL、TTS トークン）をコード・設定例・ログに書かない。`.env`（Mac とラズパイ）と `/etc/elf-elysia/*.env`（音声合成のサーバー）だけに置く。秘密でない設定は `config/bot.env` に書く。このリポジトリは公開なので、`config/bot.env` に ID や接続先も書かない。
- 会話エンジンの安全設定を緩めない。`genai_backend.py` と `meta_backend.py` ではモデルに関数呼び出しを渡さない。例外は、`meta_backend.py` が使う Meta 側のネット検索（`web_search`）だけ（2026-12-24 ユーザーが承認）。`engine.py` の Antigravity 版では組み込みツールを全て無効にし、`policy.deny_all()` を外さない。ツールを追加する場合は、そのツールだけを許可し、Discord の入力から危険な操作ができないことを確認する。
- Raspberry Pi 3 では Antigravity SDK のハーネスが動かない（ARMv8.1 の命令を使うため）。ラズパイで動く必要があるコードは `ELF_BACKEND=meta` か `genai` の経路で確認する。
- `config/persona.yaml` と `data/style/` に、ゲームの台詞を大量に書き写さない。`data/style/` は公開リポジトリに載る（2026-12-24 ユーザーの指示）ので、件数を増やして push する前に、公開してよいかをユーザーに確認する。`data/` のほかの場所（会話履歴・ログ・録画・集めた台詞の全体）は Git に入れない。
- 文章は日本語で書く。比喩を使わず、言葉どおりの意味で書く。

## 変更後の確認

```bash
uv run ruff check src tests
```

```bash
uv run ruff format src tests
```

```bash
uv run pytest
```

実際の API を呼ぶテスト（料金がかかるもの）は、始める前に回数と費用の見込みを示し、ユーザーの許可を得る。上の3つのコマンドは API を呼ばないので、許可は要らない。

Discord・Gemini API・GPU を使う部分は、テストで偽の実装に差し替えている（`tests/test_engine.py` など）。実際の API で確認した場合は、何を確認したかを報告に書く。
