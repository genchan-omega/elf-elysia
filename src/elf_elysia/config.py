"""環境変数（または .env）から読む設定。

全ての値は `ELF_` で始まる環境変数で上書きできる。Gemini APIキーだけは
Antigravity SDK の慣例に合わせて `GEMINI_API_KEY` から読む。
"""

from __future__ import annotations

from functools import cached_property
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class InvalidIdError(ValueError):
    """Discord の ID の欄に数字以外が入っている。"""


def _parse_id_list(raw: str, name: str = "ID") -> frozenset[int]:
    """`"123, 456"` のようなカンマ区切りのIDを集合に変換する。空なら空集合。"""
    ids: set[int] = set()
    for part in raw.replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise InvalidIdError(
                f"{name} に数字以外の値が入っている。Discord の ID は 17〜20 桁の数字"
                "（開発者モードをオンにして、右クリックの「IDをコピー」で取得する）。"
                "ユーザー名やサーバー名ではない"
            )
        ids.add(int(part))
    return frozenset(ids)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ELF_",
        # 後ろのファイルが優先される。bot.env は Git で管理する設定、.env は秘密情報とその機械だけの設定
        env_file=(PROJECT_ROOT / "config" / "bot.env", PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        # 「KEY=」のように空の項目は、書いていないのと同じに扱う
        env_ignore_empty=True,
        extra="ignore",
    )

    # --- Discord ---
    discord_token: SecretStr | None = None
    # 応答してよいユーザー。空なら誰にでも応答する（個人用なので必ず設定することを推奨）
    allowed_user_ids: str = ""
    # /update を使える人（カンマ区切り）。空なら Discord のアプリの持ち主（チームならそのメンバー）だけ
    admin_user_ids: str = ""
    # メンションなしでも応答するチャンネル
    channel_ids: str = ""
    # 会話できる場所を、この ID のチャンネルかスレッドだけにする（カンマ区切り）。空なら限定しない。
    # 設定すると、ほかの場所（DM を含む）ではメンションされても返事をせず、この場所を会話用のチャンネルとして扱う
    only_channel_ids: str = ""
    # 会話用のチャンネルで、会話の流れを見て参加するかを決める。False なら、自分宛ての可能性がある発言全てに返事をする
    join_by_context: bool = True
    # スラッシュコマンドを即時登録するサーバー。空ならグローバル登録
    guild_ids: str = ""

    # --- LLM（Antigravity SDK） ---
    gemini_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GEMINI_API_KEY", "ELF_GEMINI_API_KEY")
    )
    # Meta Model API のキー（LLM_ で始まる）。backend=meta で使う
    meta_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("MODEL_API_KEY", "ELF_META_API_KEY")
    )
    # None のときは会話エンジンごとの既定モデルを使う
    # 会話エンジン: genai（Gemini API を直接呼ぶ。Raspberry Pi 3 でも動く）
    #              meta（Meta Model API。Muse Ember など。Raspberry Pi 3 でも動く）
    #              antigravity（Antigravity SDK。ハーネスが ARMv8.1 以上を要するため Pi 3 では動かない）
    backend: str = "genai"
    model: str | None = None
    # 混雑などで model が失敗したときに順に試す予備のモデル（カンマ区切り）
    fallback_models: str = ""
    # gemini-4-hydrogen は low / medium / high / xhigh（minimal は無い。2026-12-03 公式ページで確認）
    # 思考の量。auto: メッセージの内容で毎回決める（backend=genai・meta）/ minimal・low・medium・high・xhigh: 固定
    thinking_level: str = "auto"
    # auto のときの上限（費用と待ち時間を抑えるため）
    thinking_max: str = "high"
    max_output_tokens: int = 1024
    # 同時に保持する会話（チャンネル単位）。1会話につき SDK のハーネスが1つ動く（約120MB）。
    # Raspberry Pi 3（メモリ1GB）では 1 にする
    max_agents: int = 1
    # この秒数使われなかった会話は閉じる（履歴は save_dir に残り、次回再開する）
    agent_idle_seconds: int = 900
    response_timeout_seconds: float = 90.0
    # 会話履歴がこのトークン数を超えたら SDK が要約して縮める。入力費用の上限を決める値
    compaction_tokens: int = 16_000

    # --- 費用の上限（推定） ---
    daily_budget_usd: float = 1.0
    # 1か月（日本時間の暦月）の上限。Gemini API の前払い額と同じ値にしておく。0 で無効
    monthly_budget_usd: float = 10.0
    # 100万トークンあたりの単価（USD）。使うモデルに合わせて設定する
    price_input_per_mtok: float = 1.5
    price_output_per_mtok: float = 7.5
    # キャッシュ済み入力の単価は通常入力の何倍か（gemini-4-hydrogen は $0.075 / $1.50 = 0.05）
    cached_input_ratio: float = 0.05

    # --- ネット検索（backend=meta だけ） ---
    web_search: bool = False
    # 1つの返事で検索してよい回数（ページを開く操作も数える）
    search_max_calls: int = Field(default=3, ge=1)
    # 検索1,000回あたりの料金（USD）。トークン代とは別にかかる
    price_search_per_1k: float = 2.5

    # --- 長期記憶（backend=meta・genai） ---
    long_term_memory: bool = True
    # 相手1人あたりの件数の上限。全部を返事のたびに渡す
    memory_max_items: int = Field(default=50, ge=1)

    # --- 添付ファイル ---
    max_attachment_mb: float = 15.0
    max_attachments: int = 4

    # --- パス ---
    data_dir: Path = PROJECT_ROOT / "data"
    persona_path: Path = PROJECT_ROOT / "config" / "persona.yaml"
    # 収集パイプラインの出力（style_stats.json / fewshot.jsonl）を読む場所
    style_dir: Path | None = None
    fewshot_in_prompt: int = 24

    # --- 音声合成（GPUサーバー上の elf-tts-server） ---
    tts_url: str | None = None
    tts_token: SecretStr | None = None
    tts_timeout_seconds: float = 30.0
    tts_max_chars: int = 200

    # --- ダッシュボード（読み取り専用の Web ページ）。ポートが空なら動かさない ---
    dashboard_port: int | None = None
    dashboard_host: str = "127.0.0.1"
    # Cloudflare Access の設定。両方が無いと、ダッシュボードは全てのアクセスを拒否する
    cf_access_team_domain: str = ""
    cf_access_aud: str = ""
    # 手元で試すときだけ true（認証なしで開ける）
    dashboard_insecure: bool = False
    # ログを残す日数
    log_days: int = 14

    log_level: str = "INFO"

    @cached_property
    def admin_users(self) -> frozenset[int]:
        return _parse_id_list(self.admin_user_ids, "ELF_ADMIN_USER_IDS")

    @cached_property
    def allowed_users(self) -> frozenset[int]:
        return _parse_id_list(self.allowed_user_ids, "ELF_ALLOWED_USER_IDS")

    @cached_property
    def talk_channels(self) -> frozenset[int]:
        return _parse_id_list(self.channel_ids, "ELF_CHANNEL_IDS")

    @cached_property
    def only_channels(self) -> frozenset[int]:
        return _parse_id_list(self.only_channel_ids, "ELF_ONLY_CHANNEL_IDS")

    @cached_property
    def guilds(self) -> frozenset[int]:
        return _parse_id_list(self.guild_ids, "ELF_GUILD_IDS")

    def problems(self) -> list[str]:
        """このままでは返事ができない設定の誤り。/update はこれが空でない版に更新しない。"""
        found = []
        if self.discord_token is None:
            found.append("ELF_DISCORD_TOKEN が未設定")
        keys = {
            "meta": (self.meta_api_key, "MODEL_API_KEY"),
            "genai": (self.gemini_api_key, "GEMINI_API_KEY"),
            "antigravity": (self.gemini_api_key, "GEMINI_API_KEY"),
        }
        if self.backend not in keys:
            found.append(f"ELF_BACKEND は {'・'.join(keys)} のどれか: {self.backend}")
        elif keys[self.backend][0] is None:
            found.append(f"ELF_BACKEND={self.backend} に必要な {keys[self.backend][1]} が未設定")
        return found

    @property
    def resolved_style_dir(self) -> Path:
        return self.style_dir or (self.data_dir / "style")

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def agent_app_dir(self) -> Path:
        return self.data_dir / "agent"

    @property
    def fallback_model_list(self) -> list[str]:
        return [m.strip() for m in self.fallback_models.split(",") if m.strip()]

    @property
    def history_db(self) -> Path:
        """直接呼ぶ版（backend=genai）の会話履歴。"""
        return self.data_dir / "state" / "history.sqlite3"

    @property
    def log_db(self) -> Path:
        return self.data_dir / "state" / "logs.sqlite3"

    @property
    def memory_db(self) -> Path:
        return self.data_dir / "state" / "memory.sqlite3"

    @property
    def restart_note(self) -> Path:
        """/update で再起動する前に書き残すメモ（起動し直したら本人にだけ知らせるため）。"""
        return self.data_dir / "restart.json"

    @property
    def mute_file(self) -> Path:
        """/elf mute の間だけ置くファイル。再起動しても黙ったままにするため。"""
        return self.data_dir / "state" / "muted"

    @property
    def state_db(self) -> Path:
        return self.data_dir / "state" / "bot.sqlite3"

    def ensure_dirs(self) -> None:
        for path in (self.sessions_dir, self.agent_app_dir, self.state_db.parent):
            path.mkdir(parents=True, exist_ok=True)
