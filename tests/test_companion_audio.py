"""Тесты core.audio (cloud.ru STT/TTS) и голосовых эндпоинтов companion.

Все обращения к cloud.ru замоканы — реальных сетевых вызовов нет.
"""

import asyncio
import base64
import json
import struct

import httpx
import pytest
from fastapi.testclient import TestClient

from core import audio as audio_mod
from core.audio import AudioError, AudioSettings, CloudRUAudio
from apps.companion.app import create_app

PCM = b"\x01\x00" * 2400  # 0.1 с PCM 24 кГц 16-bit


def wav_ok(data: bytes) -> bool:
    return data[:4] == b"RIFF" and data[8:12] == b"WAVE"


# ----------------------------------------------------------------------
# Фейки
# ----------------------------------------------------------------------

def make_client(handler, **kw):
    settings = AudioSettings(api_key="test-key", **kw)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return CloudRUAudio(settings=settings, http_client=http), http


class FakeWS:
    """Минимальный async-context-manager + async-iterator для WS."""

    def __init__(self, events):
        self.events = events
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, data):
        self.sent.append(json.loads(data))

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for ev in self.events:
            yield ev


def patch_ws(monkeypatch, connections):
    """Подменяет websockets.connect; connections — список FakeWS."""
    it = iter(connections)

    def fake_connect(url, **kwargs):
        ws = next(it)
        ws.url = url
        ws.kwargs = kwargs
        return ws

    monkeypatch.setattr(audio_mod.websockets, "connect", fake_connect)


def tts_events():
    return [
        json.dumps({"type": "session.created"}),
        json.dumps({"type": "response.created"}),
        json.dumps({
            "type": "response.output_audio.delta",
            "delta": base64.b64encode(PCM[:100]).decode(),
        }),
        json.dumps({
            "type": "response.output_audio.delta",
            "delta": base64.b64encode(PCM[100:]).decode(),
        }),
        json.dumps({"type": "response.output_audio.done"}),
    ]


# ----------------------------------------------------------------------
# Клиент: STT
# ----------------------------------------------------------------------

def test_transcribe_ok():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"text": "  привет  "})

    async def go():
        client, _ = make_client(handler)
        try:
            text = await client.transcribe(b"fakeaudio", "a.webm",
                                           "audio/webm")
            assert text == "привет"
            assert seen["auth"] == "Bearer test-key"
        finally:
            await client.close()

    asyncio.run(go())


def test_transcribe_retries_on_500():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json={"text": "ок"})

    async def go():
        client, _ = make_client(handler, backoff_base=0.0)
        try:
            assert await client.transcribe(b"x") == "ок"
            assert calls["n"] == 2
        finally:
            await client.close()

    asyncio.run(go())


def test_transcribe_fatal_status():
    async def go():
        client, _ = make_client(lambda r: httpx.Response(400, json={"e": 1}))
        try:
            with pytest.raises(AudioError, match="400"):
                await client.transcribe(b"x")
        finally:
            await client.close()

    asyncio.run(go())


def test_transcribe_offline():
    async def go():
        client = CloudRUAudio(settings=AudioSettings(api_key=None))
        try:
            with pytest.raises(AudioError, match="CLOUDRU_API_KEY"):
                await client.transcribe(b"x")
            with pytest.raises(AudioError):
                await client.synthesize("текст")
        finally:
            await client.close()

    asyncio.run(go())


def test_transcribe_empty():
    async def go():
        client, _ = make_client(
            lambda r: httpx.Response(200, json={"text": "x"}))
        try:
            with pytest.raises(AudioError, match="пустая"):
                await client.transcribe(b"")
        finally:
            await client.close()

    asyncio.run(go())


# ----------------------------------------------------------------------
# Клиент: TTS (Realtime WS)
# ----------------------------------------------------------------------

def test_synthesize_returns_wav(monkeypatch):
    ws = FakeWS(tts_events())
    patch_ws(monkeypatch, [ws])

    async def go():
        client, _ = make_client(lambda r: httpx.Response(500))
        try:
            wav = await client.synthesize("Привет",
                                          voice="Mer-Operator", speed=1.2)
            assert wav_ok(wav)
            assert PCM in wav
            msg = ws.sent[0]
            assert msg["type"] == "response.create"
            assert msg["model"] == "GigaChat/SaluteSpeech"
            out = msg["response"]["audio"]["output"]
            assert out["voice"] == "Mer-Operator"
            assert out["speed"] == 1.2
            assert out["format"]["rate"] == 24000
            auth = ws.kwargs["additional_headers"]["Authorization"]
            assert auth == "Bearer test-key"
        finally:
            await client.close()

    asyncio.run(go())


def test_synthesize_voice_fallback(monkeypatch):
    # Валидный голос отклонён сервером → повтор с Bab-Freespeech.
    bad = FakeWS([
        json.dumps({"type": "error", "error": {
            "param": "audio.output.voice", "message": "unsupported"}}),
    ])
    good = FakeWS(tts_events())
    patch_ws(monkeypatch, [bad, good])

    async def go():
        client, _ = make_client(lambda r: httpx.Response(500))
        try:
            wav = await client.synthesize("текст", voice="Mer-Operator")
            assert wav_ok(wav)
            assert bad.sent[0]["response"]["audio"]["output"]["voice"] == \
                "Mer-Operator"
            assert good.sent[0]["response"]["audio"]["output"]["voice"] == \
                "Bab-Freespeech"
        finally:
            await client.close()

    asyncio.run(go())


def test_synthesize_unknown_voice_normalized(monkeypatch):
    ws = FakeWS(tts_events())
    patch_ws(monkeypatch, [ws])

    async def go():
        client, _ = make_client(lambda r: httpx.Response(500))
        try:
            wav = await client.synthesize("текст", voice="No-Such-Voice")
            assert wav_ok(wav)
            assert ws.sent[0]["response"]["audio"]["output"]["voice"] == \
                "Bab-Freespeech"
        finally:
            await client.close()

    asyncio.run(go())


def test_synthesize_ws_error(monkeypatch):
    ws = FakeWS([
        json.dumps({"type": "error", "error": {"message": "boom"}}),
    ])
    patch_ws(monkeypatch, [ws])

    async def go():
        client, _ = make_client(lambda r: httpx.Response(500))
        try:
            with pytest.raises(AudioError, match="TTS"):
                await client.synthesize("текст")
        finally:
            await client.close()

    asyncio.run(go())


# ----------------------------------------------------------------------
# Эндпоинты
# ----------------------------------------------------------------------

class FakeAudio:
    def __init__(self, offline=False, fail=False):
        self.offline = offline
        self.fail = fail
        self.settings = AudioSettings(api_key=None if offline else "k")
        self.calls = []

    async def close(self):
        pass

    async def transcribe(self, data, filename="a", content_type=""):
        self.calls.append(("transcribe", len(data)))
        if self.fail:
            raise AudioError("cloud.ru лежит")
        return "распознанный текст"

    async def synthesize(self, text, voice=None, speed=1.0):
        self.calls.append(("synthesize", text, voice, speed))
        if self.fail:
            raise AudioError("cloud.ru лежит")
        return b"RIFF" + b"\x00" * 40


@pytest.fixture
def client(tmp_path):
    app = create_app(data_dir=tmp_path / "data",
                     audio_client=FakeAudio())
    with TestClient(app) as c:
        yield c


def test_voices_endpoint(client):
    r = client.get("/api/voice/voices")
    assert r.status_code == 200
    d = r.json()
    assert d["available"] is True
    assert len(d["voices"]) == 9
    assert d["default_voice"] == "Bab-Freespeech"


def test_transcribe_endpoint(client):
    r = client.post("/api/voice/transcribe",
                    files={"file": ("a.webm", b"abc", "audio/webm")})
    assert r.status_code == 200
    assert r.json() == {"text": "распознанный текст"}


def test_transcribe_endpoint_error(tmp_path):
    app = create_app(data_dir=tmp_path / "d1", audio_client=FakeAudio(fail=True))
    with TestClient(app) as c:
        r = c.post("/api/voice/transcribe",
                   files={"file": ("a.webm", b"abc", "audio/webm")})
        assert r.status_code == 502
        assert "cloud.ru" in r.json()["detail"]


def test_transcribe_too_large(tmp_path):
    app = create_app(data_dir=tmp_path / "d2", audio_client=FakeAudio())
    with TestClient(app) as c:
        big = b"x" * (5 * 1024 * 1024)
        r = c.post("/api/voice/transcribe",
                   files={"file": ("a.webm", big, "audio/webm")})
        assert r.status_code == 413


def test_speak_endpoint(client):
    r = client.post("/api/voice/speak",
                    json={"text": "привет", "voice": "Kaz-Lifelike",
                          "speed": 1.1})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    assert r.content[:4] == b"RIFF"


def test_speak_endpoint_validation(client):
    assert client.post("/api/voice/speak",
                       json={"text": ""}).status_code == 422
    assert client.post("/api/voice/speak",
                       json={"text": "x", "speed": 99}).status_code == 422


def test_speak_endpoint_offline(tmp_path):
    app = create_app(data_dir=tmp_path / "d3",
                     audio_client=FakeAudio(offline=True, fail=True))
    with TestClient(app) as c:
        r = c.post("/api/voice/speak", json={"text": "привет"})
        assert r.status_code == 502
        v = c.get("/api/voice/voices").json()
        assert v["available"] is False


def test_wav_header_struct():
    wav = audio_mod._pcm_to_wav(PCM)
    assert struct.unpack("<I", wav[4:8])[0] == 36 + len(PCM)
    assert struct.unpack("<I", wav[40:44])[0] == len(PCM)
