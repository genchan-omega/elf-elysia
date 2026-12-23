"""bot の様子を見るダッシュボード（読み取り専用の Web ページ）。oniya-bot の web.py と同じ形。

bot と同じプロセスで動き、ELF_DASHBOARD_HOST:ELF_DASHBOARD_PORT（例 127.0.0.1:8788）で待ち受ける。
外からは Cloudflare Tunnel（cloudflared）経由で開き、Cloudflare Access でログインした人だけが見られるようにする。

認証: Cloudflare Access が付ける Cf-Access-Jwt-Assertion（JWT）を、チームの公開鍵で検証する。
ELF_CF_ACCESS_TEAM_DOMAIN と ELF_CF_ACCESS_AUD が無ければ全て拒否する（手元で試すときだけ
ELF_DASHBOARD_INSECURE=true）。Access の設定を間違えて公開してしまっても、中身は見えない。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import resource
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import jwt
from aiohttp import web

from elf_elysia.config import PROJECT_ROOT
from elf_elysia.web import applog
from elf_elysia.web.ui import card, empty, esc, kpi, layout, table

if TYPE_CHECKING:
    from elf_elysia.bot.client import ElfBot

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
FLUSH_SECONDS = 60


def fmt_int(n: Any) -> str:
    return f"{int(n or 0):,}"


def fmt_time(ts: float | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, JST).strftime("%m/%d %H:%M:%S")


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return out.stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def rss_mb() -> float:
    """このプロセスが使っているメモリ（MB）。Linux は今の値、macOS は最大値。"""
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


class Dashboard:
    def __init__(self, bot: ElfBot) -> None:
        self.bot = bot
        self.settings = s = bot.settings
        self.logs = applog.LogStore(s.log_db, s.log_days)
        self.commit = git_commit()
        self.started_at = time.time()
        self.runner: web.AppRunner | None = None
        self._flusher: asyncio.Task[None] | None = None
        team = s.cf_access_team_domain.strip().removeprefix("https://").rstrip("/")
        self.team_domain = team
        self.jwks = (
            jwt.PyJWKClient(f"https://{team}/cdn-cgi/access/certs", lifespan=3600) if team else None
        )
        self.avatar: str | None = None
        self.avatar_checked = 0.0
        app = web.Application(middlewares=[self.auth])
        app.add_routes(
            [
                web.get("/", self.overview),
                web.get("/usage", self.usage),
                web.get("/logs", self.logs_page),
                web.get("/conversations", self.conversations),
                web.get("/settings", self.settings_page),
            ]
        )
        self.app = app

    # ---------------------------------------------------------------- 起動と停止
    async def start(self) -> None:
        s = self.settings
        if not (self.jwks and s.cf_access_aud) and not s.dashboard_insecure:
            log.warning(
                "ダッシュボード: ELF_CF_ACCESS_TEAM_DOMAIN と ELF_CF_ACCESS_AUD が未設定のため、"
                "全てのアクセスを拒否する"
            )
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, s.dashboard_host, int(s.dashboard_port or 0)).start()
        self._flusher = asyncio.create_task(self._flush_loop())
        log.info("ダッシュボード: http://%s:%s で待ち受ける", s.dashboard_host, s.dashboard_port)

    async def stop(self) -> None:
        if self._flusher:
            self._flusher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._flusher
        applog.handler.flush_to(self.logs)
        if self.runner is not None:
            await self.runner.cleanup()
        self.logs.close()

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            try:
                applog.handler.flush_to(self.logs)
            except Exception:
                log.exception("ログを DB に書き込めなかった")

    # ---------------------------------------------------------------- 認証
    @web.middleware
    async def auth(self, request: web.Request, handler: Any) -> web.StreamResponse:
        s = self.settings
        if s.dashboard_insecure:
            request["email"] = "（認証なし）"
            return await handler(request)
        if not (self.jwks and s.cf_access_aud):
            return web.Response(
                status=503, text="ダッシュボードの認証（Cloudflare Access）が設定されていない"
            )
        token = request.headers.get("Cf-Access-Jwt-Assertion") or request.cookies.get(
            "CF_Authorization"
        )
        if not token:
            return web.Response(status=401, text="Cloudflare Access を通して開く")
        try:
            key = await asyncio.to_thread(self.jwks.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=s.cf_access_aud,
                issuer=f"https://{self.team_domain}",
            )
        except Exception as e:  # 期限切れ・署名違い・鍵を取れないなど
            log.warning("ダッシュボード: 認証に失敗した: %s", type(e).__name__)
            return web.Response(status=403, text="認証に失敗した")
        request["email"] = claims.get("email") or claims.get("sub") or "?"
        return await handler(request)

    # ---------------------------------------------------------------- 共通の枠
    async def owner_avatar(self) -> str | None:
        if time.time() - self.avatar_checked < 3600:
            return self.avatar
        self.avatar_checked = time.time()
        try:
            app = await self.bot.application_info()
            owner = app.team.owner if app.team and app.team.owner else app.owner
            self.avatar = owner.display_avatar.url if owner else None
        except Exception:
            log.debug("持ち主のアイコンを取れなかった", exc_info=True)
        return self.avatar

    async def page(
        self, request: web.Request, title: str, subtitle: str, body: str
    ) -> web.Response:
        bot = self.bot
        online = bot.user is not None and bot.latency == bot.latency  # NaN なら未接続
        status = f"Discord {bot.latency * 1000:.0f} ms" if online else "Discord 未接続"
        user = bot.user
        brand = getattr(getattr(user, "display_avatar", None), "url", None)
        doc = layout(
            title=title,
            subtitle=subtitle,
            path=request.path,
            body=body,
            bot_name=getattr(user, "name", None) or "妖精エリ",
            email=str(request.get("email") or ""),
            avatar=await self.owner_avatar(),
            online=online,
            status_text=status,
            brand_img=brand,
        )
        return web.Response(text=doc, content_type="text/html")

    def channel_label(self, key: str) -> str:
        """ch-<ID> / dm-<ID> を、チャンネル名・ユーザー名にする。"""
        kind, _, raw = key.partition("-")
        if not raw.isdigit():
            return key or "（不明）"
        if kind == "ch":
            ch = self.bot.get_channel(int(raw))
            guild = getattr(getattr(ch, "guild", None), "name", None)
            name = getattr(ch, "name", None)
            return f"#{name}（{guild}）" if name else f"チャンネル {raw}"
        if kind == "dm":
            user = self.bot.get_user(int(raw))
            return f"DM: {user.display_name}" if user else f"DM {raw}"
        return key

    # ---------------------------------------------------------------- 概要
    async def overview(self, request: web.Request) -> web.Response:
        applog.handler.flush_to(self.logs)
        s, engine = self.settings, self.bot.engine
        up = int(time.time() - self.started_at)
        uptime = (
            f"{up // 86400}日 {up % 86400 // 3600}時間"
            if up >= 86400
            else f"{up // 3600}時間 {up % 3600 // 60}分"
        )
        today = engine.usage.get()
        month = engine.usage.month_usd()
        left = engine.usage.month_remaining(s.monthly_budget_usd)
        day_ago = time.time() - 86400
        warns = self.logs.count_since(day_ago, ("WARNING",))
        errors = self.logs.count_since(day_ago, ("ERROR", "CRITICAL"))
        kpis = "".join(
            [
                kpi("コードの版", esc(self.commit), sub=f"起動して {uptime}", icon_name="clock"),
                kpi(
                    "今日の呼び出し",
                    fmt_int(today.calls),
                    sub=f"入力 {fmt_int(today.prompt_tokens)} / 出力 {fmt_int(today.output_tokens)} tok",
                    icon_name="bolt",
                ),
                kpi(
                    "推定額" if s.backend == "meta" else "推定額（有料枠なら）",
                    f"${today.estimated_usd:.3f}",
                    sub=f"今月 ${month:.3f}"
                    + (f"（残り ${left:.2f}）" if left is not None else ""),
                    icon_name="wallet",
                ),
                kpi(
                    "直近24時間の警告",
                    fmt_int(warns + errors),
                    sub=f"エラー {errors} 件",
                    icon_name="alert",
                    tone="err" if errors else ("warn" if warns else ""),
                ),
                kpi("メモリ", f"{rss_mb():.0f} MB", sub="bot 本体のプロセス", icon_name="gauge"),
            ]
        )
        config_rows = [
            ["会話エンジン", s.backend],
            ["モデル", s.model or "（既定）"],
            ["予備のモデル", ", ".join(s.fallback_model_list) or "なし"],
            ["思考の量", f"{s.thinking_level}（上限 {s.thinking_max}）"],
            ["ネット検索", _search_label(s)],
            ["同時に開く会話", f"{engine.open_conversations} / {s.max_agents}"],
            ["会話用チャンネル", fmt_int(len(s.talk_channels)) + " 件"],
            ["応答する人", fmt_int(len(s.allowed_users)) + " 人" if s.allowed_users else "全員"],
        ]
        recent = self.logs.list(levels=("WARNING", "ERROR", "CRITICAL"), limit=8)
        recent_rows = [
            [
                f'<span class="nowrap">{fmt_time(r["at"])}</span>',
                f'<span class="badge {r["level"].lower()}">{esc(r["level"])}</span>',
                f'<span class="msg">{esc(r["message"][:240])}</span>',
            ]
            for r in recent
        ]
        body = (
            f'<div class="kpis">{kpis}</div>'
            '<div class="grid g2">'
            + card("設定", _kv(config_rows), icon_name="file")
            + card(
                "最近の警告・エラー",
                table(["時刻", "種類", "内容"], recent_rows, raw=True)
                if recent_rows
                else empty("ありません"),
                icon_name="alert",
                extra='<a class="more" href="/logs?level=WARNING">すべて</a>',
            )
            + "</div>"
        )
        return await self.page(request, "概要", "いまの状態と設定", body)

    # ---------------------------------------------------------------- 使用量
    async def usage(self, request: web.Request) -> web.Response:
        days = self.bot.engine.usage.recent_days(60)
        if days:
            peak = max(d.prompt_tokens + d.output_tokens for d in days) or 1
            cols = "".join(
                f'<div class="col" title="{esc(d.day)}: 入力 {fmt_int(d.prompt_tokens)} / '
                f'出力 {fmt_int(d.output_tokens)}">'
                f'<i style="height:{d.prompt_tokens / peak * 100:.1f}%;background:var(--accent2)"></i>'
                f'<i style="height:{d.output_tokens / peak * 100:.1f}%;background:var(--accent)"></i>'
                f"<span>{esc(d.day[5:])}</span></div>"
                for d in reversed(days[:30])
            )
            chart = (
                f'<div class="chart {"dense" if len(days) > 14 else ""}">{cols}</div>'
                '<div class="legend"><span><i style="background:var(--accent2)"></i>入力</span>'
                '<span><i style="background:var(--accent)"></i>出力（思考を含む）</span></div>'
            )
        else:
            chart = empty("まだ記録がありません")
        rows = [
            [
                d.day,
                fmt_int(d.calls),
                fmt_int(d.prompt_tokens),
                fmt_int(d.cached_tokens),
                fmt_int(d.output_tokens),
                fmt_int(d.searches),
                f"${d.estimated_usd:.4f}",
            ]
            for d in days
        ]
        body = card("日ごとのトークン数（直近30日）", chart, icon_name="chart") + card(
            "日ごと",
            table(
                [
                    "日付（日本時間）",
                    "呼び出し",
                    "入力",
                    "うちキャッシュ",
                    "出力",
                    "検索",
                    "推定額",
                ],
                rows,
                num_cols={1, 2, 3, 4, 5, 6},
            ),
            icon_name="calendar",
        )
        note = "推定額は設定した単価からの計算。正確な額は、使っている API の管理画面で確認する"
        return await self.page(request, "使用量", note, body)

    # ---------------------------------------------------------------- ログ
    async def logs_page(self, request: web.Request) -> web.Response:
        applog.handler.flush_to(self.logs)
        level = request.query.get("level", "")
        q = request.query.get("q", "").strip()
        before = request.query.get("before", "")
        levels = {"WARNING": ("WARNING", "ERROR", "CRITICAL"), "ERROR": ("ERROR", "CRITICAL")}.get(
            level
        )
        rows = self.logs.list(
            levels=levels,
            query=q or None,
            before_id=int(before) if before.isdigit() else None,
        )

        def link(**params: str) -> str:
            merged = {"level": level, "q": q, **params}
            return "/logs?" + urlencode({k: v for k, v in merged.items() if v})

        chips = "".join(
            f'<a class="chip {"on" if level == v else ""}" href="{esc(link(level=v, before=""))}">'
            f"{label}</a>"
            for v, label in (("", "すべて"), ("WARNING", "警告以上"), ("ERROR", "エラーのみ"))
        )
        search = (
            '<form class="search" method="get" action="/logs">'
            f'<input type="hidden" name="level" value="{esc(level)}">'
            f'<input name="q" value="{esc(q)}" placeholder="ログを検索"></form>'
        )
        body_rows = []
        for r in rows:
            msg = r["message"]
            first, _, rest = msg.partition("\n")
            text = (
                f"<details><summary>{esc(first)}</summary><pre>{esc(rest)}</pre></details>"
                if rest
                else esc(first)
            )
            body_rows.append(
                [
                    f'<span class="nowrap">{fmt_time(r["at"])}</span>',
                    f'<span class="badge {r["level"].lower()}">{esc(r["level"])}</span>',
                    f'<span class="muted">{esc(r["logger"])}</span>',
                    f'<span class="msg">{text}</span>',
                ]
            )
        more = (
            f'<p><a href="{esc(link(before=str(rows[-1]["id"])))}">さらに古いログ</a></p>'
            if len(rows) >= 200
            else ""
        )
        body = f'<div class="bar-row">{chips}{search}</div>' + card(
            "",
            f'<div class="logs">{table(["時刻", "種類", "場所", "内容"], body_rows, raw=True)}</div>'
            + more,
        )
        return await self.page(request, "ログ", f"直近 {self.settings.log_days} 日分", body)

    # ---------------------------------------------------------------- 会話
    async def conversations(self, request: web.Request) -> web.Response:
        store = getattr(getattr(self.bot.engine, "_factory", None), "store", None)
        if store is None:
            body = card("", empty("会話の一覧は、直接呼ぶ版（ELF_BACKEND=genai）でだけ見られる"))
            return await self.page(request, "会話", "", body)
        convs = store.overview()
        selected = request.query.get("id") or (convs[0]["conv_id"] if convs else "")
        items = "".join(
            f'<a class="{"on" if c["conv_id"] == selected else ""}" '
            f'href="/conversations?{urlencode({"id": c["conv_id"]})}">'
            f"{esc(self.channel_label(c['key']))}"
            f"<small>{fmt_int(c['count'])} 件 · 最後 {fmt_time(c['last_at'])}"
            f"{' · 覚え書きあり' if c['has_summary'] else ''}</small></a>"
            for c in convs
        )
        left = card("会話", f'<div class="list">{items}</div>' if items else empty("まだ無い"))
        right = ""
        if selected:
            summary = store.summary(selected)
            rows = [
                [
                    f'<span class="nowrap">{fmt_time(at)}</span>',
                    "あなた" if role == "user" else "エリ",
                    f"<pre>{esc(text)}</pre>",
                ]
                for role, text, at in store.messages_with_time(selected)
            ]
            if summary:
                right += card("これまでの会話の覚え書き（要約）", f"<pre>{esc(summary)}</pre>")
            right += card(
                "発言（新しいものが下。最大200件）",
                table(["時刻", "発言者", "内容"], rows, raw=True),
                icon_name="chat",
            )
        body = f'<div class="split"><div>{left}</div><div>{right}</div></div>'
        note = "添付ファイルの中身は保存していない（[画像: ファイル名] のように残る）"
        return await self.page(request, "会話", note, body)

    # ---------------------------------------------------------------- 設定
    async def settings_page(self, request: web.Request) -> web.Response:
        s, persona = self.settings, self.bot.persona
        prompt = persona.system_prompt
        rows = [
            ["会話エンジン", s.backend],
            ["モデル", s.model or "（既定）"],
            ["予備のモデル", ", ".join(s.fallback_model_list) or "なし"],
            ["思考の量", f"{s.thinking_level}（上限 {s.thinking_max}）"],
            ["ネット検索", _search_label(s)],
            ["出力の上限", f"{fmt_int(s.max_output_tokens)} tok"],
            ["要約を始める入力の量", f"{fmt_int(s.compaction_tokens)} tok"],
            ["応答を待つ時間", f"{s.response_timeout_seconds:.0f} 秒"],
            ["1日・1か月の上限", f"${s.daily_budget_usd} / ${s.monthly_budget_usd}（0 は無効）"],
            ["添付の上限", f"{s.max_attachments} 件・{s.max_attachment_mb} MB"],
            ["音声合成", "設定あり" if s.tts_url else "なし"],
            ["Python", sys.version.split()[0]],
            ["ホスト", os.uname().nodename],
        ]
        body = card("設定（秘密情報は出さない）", _kv(rows), icon_name="file") + card(
            f"人物設定（system instructions、{fmt_int(len(prompt))} 文字、hash {persona.prompt_hash}）",
            f"<pre>{esc(prompt)}</pre>",
            icon_name="sparkles",
        )
        return await self.page(request, "設定", "config/persona.yaml と .env から", body)


def _search_label(s: Any) -> str:
    if s.backend != "meta" or not s.web_search:
        return "使わない"
    return f"使う（1つの返事で最大 {s.search_max_calls} 回）"


def _kv(rows: list[list[str]]) -> str:
    body = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in rows)
    return f'<div class="tw"><table class="kv"><tbody>{body}</tbody></table></div>'
