import asyncio
import io
import wave

from aiohttp.test_utils import TestClient, TestServer

from elf_elysia.tts.client import TTSClient, TTSUnavailable
from elf_elysia.tts.server import DummyBackend, backend_from_env, create_app


def test_backend_from_env():
    assert isinstance(backend_from_env({}), DummyBackend)
    b = backend_from_env(
        {"ELF_TTS_BACKEND": "gpt_sovits", "ELF_TTS_REF_AUDIO": "/r.wav", "ELF_TTS_REF_TEXT": "t"}
    )
    assert type(b).__name__ == "GptSovitsBackend"


def test_server_and_client_roundtrip():
    async def run():
        app = create_app(DummyBackend(), token="secret")
        async with TestClient(TestServer(app)) as http:
            # 認証なしは拒否
            r = await http.post("/tts", json={"text": "こんにちは"})
            assert r.status == 401
            headers = {"Authorization": "Bearer secret"}
            r = await http.post("/tts", json={"text": ""}, headers=headers)
            assert r.status == 400
            r = await http.post("/tts", json={"text": "あ" * 600}, headers=headers)
            assert r.status == 413

            base = str(http.make_url("")).rstrip("/")
            client = TTSClient(base, "secret", 5)
            assert await client.health()
            audio = await client.synthesize("こんにちは♪")
            with wave.open(io.BytesIO(audio)) as w:
                assert w.getnchannels() == 1 and w.getnframes() > 0

            bad = TTSClient(base, "wrong", 5)
            try:
                await bad.synthesize("x")
            except TTSUnavailable as e:
                assert "401" in str(e)
            else:
                raise AssertionError("認証エラーにならなかった")

    asyncio.run(run())


def test_client_unreachable():
    async def run():
        client = TTSClient("http://127.0.0.1:9", None, 1)
        try:
            await client.synthesize("x")
        except TTSUnavailable:
            return
        raise AssertionError

    asyncio.run(run())
