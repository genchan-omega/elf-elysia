"""elf-bot コマンドの入口。

elf-bot            Discord bot として起動する
elf-bot --check    設定と system instructions を表示する（APIを呼ばない）
elf-bot --cli      Discord を使わず、端末で会話を試す（Gemini APIを呼ぶ）
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

from elf_elysia.config import InvalidIdError, Settings
from elf_elysia.engine import BudgetExceeded, ChatEngine
from elf_elysia.memory import MemoryStore
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import Prices, UsageStore


def _build(settings: Settings) -> tuple[PersonaStore, UsageStore, ChatEngine]:
    settings.ensure_dirs()
    persona = PersonaStore(
        settings.persona_path, settings.resolved_style_dir, settings.fewshot_in_prompt
    )
    usage = UsageStore(
        settings.state_db,
        Prices(
            settings.price_input_per_mtok,
            settings.price_output_per_mtok,
            settings.cached_input_ratio,
            settings.price_search_per_1k,
        ),
    )
    memory = (
        MemoryStore(settings.memory_db, settings.memory_max_items)
        if settings.long_term_memory
        else None
    )
    engine = ChatEngine(settings, persona, usage, memory=memory)
    return persona, usage, engine


def run_check(settings: Settings) -> int:
    persona, usage, _ = _build(settings)
    print("== 設定 ==")
    print(f"backend          : {settings.backend}")
    print(f"model            : {settings.model or '(既定)'}")
    print(f"fallback models  : {', '.join(settings.fallback_model_list) or '(なし)'}")
    print(f"thinking_level   : {settings.thinking_level}（上限 {settings.thinking_max}）")
    print(f"persona          : {settings.persona_path}")
    print(f"style_dir        : {settings.resolved_style_dir}")
    print(f"data_dir         : {settings.data_dir}")
    print(f"discord token    : {'設定済み' if settings.discord_token else '未設定'}")
    print(f"gemini api key   : {'設定済み' if settings.gemini_api_key else '未設定'}")
    print(f"meta api key     : {'設定済み' if settings.meta_api_key else '未設定'}")
    print(f"allowed users    : {sorted(settings.allowed_users) or '(制限なし)'}")
    print(f"会話できる場所   : {len(settings.only_channels) or '(限定しない)'}")
    print(f"長期記憶         : {'使う' if settings.long_term_memory else '使わない'}")
    print(f"tts_url          : {settings.tts_url or '(未設定)'}")
    print(f"today usage      : {usage.get()}")
    left = usage.month_remaining(settings.monthly_budget_usd)
    print(f"month remaining  : {'(上限なし)' if left is None else f'${left:.3f}'}")
    for problem in settings.problems():
        print(f"足りない設定     : {problem}")
    print()
    print(f"== system instructions (hash={persona.prompt_hash}) ==")
    print(persona.system_prompt)
    return 0


async def run_cli(settings: Settings) -> int:
    persona, _, engine = _build(settings)
    engine.start()
    print("端末での会話テスト。空行で終了、/reset で履歴を消す。")
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "あなた> ")
            except EOFError:
                break
            if not line.strip():
                break
            if line.strip() == "/reset":
                await engine.reset("cli")
                print("(履歴を消した)")
                continue
            try:
                address = persona.address_for(0)
                reply = await engine.reply("cli", [f"[発言者: あなた / 呼び方: {address}]\n{line}"])
            except BudgetExceeded as e:
                period = "今月" if e.period == "month" else "本日"
                print(f"({period}の推定費用の上限に達した)")
                continue
            except TimeoutError:
                print(
                    "(応答待ちの時間切れ。モデルが混み合っている可能性がある。ELF_MODEL で別のモデルも試せる)"
                )
                continue
            print(f"エリ> {reply.text}")
            print(
                f"     (入力 {reply.prompt_tokens} / キャッシュ {reply.cached_tokens} / "
                f"出力 {reply.output_tokens} / 推定 ${reply.estimated_usd:.4f})"
            )
    finally:
        await engine.close()
    return 0


def run_discord(settings: Settings) -> int:
    from elf_elysia.bot.client import ElfBot
    from elf_elysia.tts.client import TTSClient

    if settings.discord_token is None:
        print("ELF_DISCORD_TOKEN が未設定です", file=sys.stderr)
        return 2
    for problem in settings.problems():
        # ここで終了すると /update で直せなくなるので、起動は続ける
        logging.getLogger(__name__).error("設定に足りないものがある: %s", problem)
    if not settings.allowed_users:
        logging.getLogger(__name__).warning(
            "ELF_ALLOWED_USER_IDS が空のため、bot を見られる全員に応答する（費用と悪用に注意）"
        )
    persona, _, engine = _build(settings)
    tts = (
        TTSClient(
            settings.tts_url,
            settings.tts_token.get_secret_value() if settings.tts_token else None,
            settings.tts_timeout_seconds,
        )
        if settings.tts_url
        else None
    )
    if settings.dashboard_port:
        from elf_elysia.web import applog

        logging.getLogger().addHandler(applog.handler)  # ダッシュボードで見るために DB にも残す
    bot = ElfBot(settings, engine, persona, tts)
    bot.run(settings.discord_token.get_secret_value(), log_handler=None)
    if bot.restart_requested:
        from elf_elysia import updater

        log = logging.getLogger(__name__)
        if updater.under_systemd():
            # systemd（Restart=always）が新しいコードで起動し直す
            log.info("/update のため終了する。systemd が起動し直す")
            return 0
        # systemd の外（手元で uv run しているなど）では、自分自身を起動し直す
        log.info("/update のため起動し直す")
        os.execv(sys.executable, [sys.executable, *sys.argv])
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="elf-bot")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="設定と system instructions を表示する")
    mode.add_argument(
        "--check-config", action="store_true", help="足りない設定だけを表示する（/update が使う）"
    )
    mode.add_argument("--cli", action="store_true", help="端末で会話を試す")
    args = parser.parse_args(argv)

    settings = Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        if args.check_config:
            problems = settings.problems()
            print("\n".join(problems) or "設定に問題は無い")
            sys.exit(1 if problems else 0)
        if args.check:
            sys.exit(run_check(settings))
        if args.cli:
            sys.exit(asyncio.run(run_cli(settings)))
        sys.exit(run_discord(settings))
    except InvalidIdError as e:
        print(f"設定の誤り: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
