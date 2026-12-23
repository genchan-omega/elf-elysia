"""設定ファイルの読み方と、足りない設定の検出。"""

import re

from pydantic import SecretStr

from elf_elysia.config import PROJECT_ROOT, Settings

BOT_ENV = PROJECT_ROOT / "config" / "bot.env"


def items(path):
    return dict(
        line.split("=", 1)
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.match(r"\w+=", line)
    )


def test_env_overrides_bot_env(tmp_path, monkeypatch):
    for k in ("ELF_BACKEND", "ELF_MODEL", "ELF_MONTHLY_BUDGET_USD"):
        monkeypatch.delenv(k, raising=False)
    local = tmp_path / ".env"
    local.write_text("ELF_MODEL=local-model\n")
    s = Settings(_env_file=(BOT_ENV, local))
    assert s.backend == items(BOT_ENV)["ELF_BACKEND"]
    assert s.model == "local-model"  # .env が優先される


def test_bot_env_has_no_secrets_and_no_overlap_with_example():
    """公開リポジトリに入るので、秘密情報や ID の項目が混ざらないようにする。"""
    bot = items(BOT_ENV)
    assert not [k for k in bot if re.search(r"TOKEN$|KEY|_IDS|AUD|DOMAIN|URL|PASS|SECRET", k)]
    fields = Settings.model_fields
    assert all(k.removeprefix("ELF_").lower() in fields for k in bot)
    example = items(PROJECT_ROOT / ".env.example")
    assert not set(bot) & set(example)  # .env に残っていると bot.env が効かなくなる
    assert all(v in ("", "127.0.0.1", "false") for v in example.values())


def test_empty_values_count_as_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    local = tmp_path / ".env"
    local.write_text("MODEL_API_KEY=\nELF_DASHBOARD_PORT=\n")
    s = Settings(_env_file=(BOT_ENV, local))
    assert s.meta_api_key is None and s.dashboard_port is None


def test_problems(settings):
    settings.backend = "meta"
    settings.discord_token = SecretStr("t")
    settings.meta_api_key = None
    assert "MODEL_API_KEY" in settings.problems()[0]
    settings.meta_api_key = SecretStr("k")
    assert settings.problems() == []
    settings.backend = "typo"
    assert "typo" in settings.problems()[0]
