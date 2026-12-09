"""ダッシュボードを偽の bot で動かす（Discord・Cloudflare には接続しない）。"""

import asyncio
import logging
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from elf_elysia.genai_backend import HistoryStore
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import Prices, UsageStore
from elf_elysia.web import applog
from elf_elysia.web.dashboard import Dashboard


def fake_bot(settings):
    store = HistoryStore(settings.history_db)
    store.set_label("conv-a", "ch-555")
    store.append("conv-a", "user", "[発言者: 艦長]\nおはよう")
    store.append("conv-a", "model", "おはよう、艦長♪ <b>太字</b>")
    usage = UsageStore(settings.state_db, Prices(1.0, 10.0))
    usage.record(1000, 0, 100)
    engine = SimpleNamespace(
        usage=usage, open_conversations=1, _factory=SimpleNamespace(store=store)
    )

    async def app_info():
        raise RuntimeError("offline")

    return SimpleNamespace(
        settings=settings,
        engine=engine,
        persona=PersonaStore(settings.persona_path, settings.resolved_style_dir, 5),
        user=None,
        latency=float("nan"),
        application_info=app_info,
        get_channel=lambda cid: SimpleNamespace(name="sandbox", guild=SimpleNamespace(name="鯖")),
        get_user=lambda uid: None,
    )


async def get(dash, path, headers=None):
    async with TestClient(TestServer(dash.app)) as client:
        r = await client.get(path, headers=headers or {})
        return r.status, await r.text()


def test_rejects_without_access_settings(settings):
    async def run():
        dash = Dashboard(fake_bot(settings))
        status, _ = await get(dash, "/")
        assert status == 503  # Access の設定が無ければ、中身を見せない

        settings.cf_access_team_domain = "example.cloudflareaccess.com"
        settings.cf_access_aud = "aud"
        dash = Dashboard(fake_bot(settings))
        status, _ = await get(dash, "/")
        assert status == 401  # Access を通していない（JWT が無い）
        status, _ = await get(dash, "/", {"Cf-Access-Jwt-Assertion": "not-a-jwt"})
        assert status == 403  # JWT が正しくない

    asyncio.run(run())


def test_pages_render_in_insecure_mode(settings):
    async def run():
        settings.dashboard_insecure = True
        dash = Dashboard(fake_bot(settings))
        logging.getLogger("elf_elysia.test").addHandler(applog.handler)
        logging.getLogger("elf_elysia.test").warning("テスト用の警告 <script>")
        for path, needle in [
            ("/", "コードの版"),
            ("/usage", "日ごと"),
            ("/logs?level=WARNING", "テスト用の警告 &lt;script&gt;"),
            ("/conversations", "#sandbox（鯖）"),
            ("/settings", "人物設定"),
        ]:
            status, text = await get(dash, path)
            assert status == 200, path
            assert needle in text, path
        # 会話の中身はエスケープして出す
        _, text = await get(dash, "/conversations")
        assert "&lt;b&gt;太字&lt;/b&gt;" in text and "<b>太字</b>" not in text
        logging.getLogger("elf_elysia.test").removeHandler(applog.handler)

    asyncio.run(run())
