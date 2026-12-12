"""FastAPI-приложение «Живой собеседник»."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.audio import AudioError, CloudRUAudio, TTS_VOICES
from core.env import load_env_file
from core.persona import TRAIT_LABELS, clean_friends

from .engine import CompanionEngine, MILESTONES
from . import presets

STATIC_DIR = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class PersonaUpdate(BaseModel):
    name: str | None = None
    traits: dict[str, float] | None = None
    speech_style: str | None = None
    bio: str | None = None
    city: str | None = None
    country: str | None = None
    friends: list[dict] | None = None


class PinRequest(BaseModel):
    pinned: bool = True


class SelectPresetRequest(BaseModel):
    id: str = Field(min_length=1)
    keep_memory: bool = False


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = None
    speed: float = Field(default=1.0, ge=0.25, le=4.0)


class UserCardUpdate(BaseModel):
    name: str | None = None
    city: str | None = None
    job: str | None = None
    likes: list[str] | None = None
    facts: list[str] | None = None
    notes: str | None = None


def create_app(data_dir: str | Path | None = None,
               audio_client: CloudRUAudio | None = None) -> FastAPI:
    load_env_file()

    engine = CompanionEngine(
        data_dir or os.environ.get("COMPANION_DATA_DIR"),
        tick_seconds=float(os.environ.get("COMPANION_TICK_SECONDS", "60")),
        followup_seconds=float(
            os.environ.get("COMPANION_FOLLOWUP_SECONDS", "480")),
    )
    audio = audio_client or CloudRUAudio()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start_ticker()
        yield
        engine.stop_ticker()
        await audio.close()

    app = FastAPI(title="Живой собеседник", lifespan=lifespan)
    app.state.engine = engine
    app.state.audio = audio

    # ------------------------------------------------------------------
    # Статика
    # ------------------------------------------------------------------

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict:
        llm = engine.llm
        return {
            "status": "ok",
            "llm": {
                "offline": llm.offline,
                "model": "offline-stub" if llm.offline
                         else llm.settings.model,
                "base_url": llm.settings.base_url,
            },
        }

    @app.get("/api/state")
    def state() -> dict:
        engine.catch_up()
        p = engine.persona
        return {
            "persona": p.to_dict(),
            "trait_labels": TRAIT_LABELS,
            "emotion": engine.emotion.to_dict(),
            "activity": engine.current_activity(),
            "llm_offline": engine.llm.offline,
            "demo": engine.demo_content,
            "relationship": engine.adaptation.get("relationship_level"),
            "sleeping": engine._asleep(),
            "pending_count": len([
                m for m in engine.history() if m["pending"]]),
        }

    @app.get("/api/messages")
    def messages() -> dict:
        return {"messages": engine.history()}

    @app.get("/api/messages/pending")
    def pending() -> dict:
        return {"messages": engine.pending_messages()}

    @app.post("/api/chat")
    async def chat(req: ChatRequest) -> dict:
        return await engine.handle_message(req.text)

    @app.post("/api/chat/stream")
    async def chat_stream(req: ChatRequest) -> StreamingResponse:
        async def gen():
            async for chunk in engine.stream_reply(req.text):
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    # ------------------------------------------------------------------
    # Голос: STT (Whisper/GigaASR) + TTS (SaluteSpeech) через cloud.ru
    # ------------------------------------------------------------------

    # ~4.5 МБ — лимит тела serverless-запроса на Vercel.
    MAX_AUDIO_BYTES = 4 * 1024 * 1024

    @app.get("/api/voice/voices")
    def voice_voices() -> dict:
        return {
            "available": not audio.offline,
            "stt_model": audio.settings.stt_model,
            "tts_model": audio.settings.tts_model,
            "default_voice": "Bab-Freespeech",
            "voices": [{"id": v, "label": label} for v, label in TTS_VOICES],
        }

    @app.post("/api/voice/transcribe")
    async def voice_transcribe(file: UploadFile) -> dict:
        data = await file.read(MAX_AUDIO_BYTES + 1)
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(
                413, "Аудио слишком большое — говорите не дольше ~60 секунд")
        if not data:
            raise HTTPException(400, "Пустая аудиозапись")
        try:
            text = await audio.transcribe(
                data,
                filename=file.filename or "audio.webm",
                content_type=file.content_type or "application/octet-stream",
            )
        except AudioError as e:
            raise HTTPException(502, f"Распознавание недоступно: {e}") from e
        return {"text": text}

    @app.post("/api/voice/speak")
    async def voice_speak(req: SpeakRequest) -> Response:
        try:
            wav = await audio.synthesize(req.text, req.voice, req.speed)
        except AudioError as e:
            raise HTTPException(502, f"Озвучка недоступна: {e}") from e
        return Response(
            content=wav,
            media_type="audio/wav",
            headers={"Content-Disposition": "inline; filename=speech.wav"},
        )

    @app.get("/api/memory")
    def memory(limit: int = 300) -> dict:
        recs = engine.memory.all(limit=limit)
        return {"memory": [
            {"id": r.id, "text": r.text, "type": r.type,
             "ts": r.ts, "importance": r.importance,
             "pinned": r.pinned} for r in recs]}

    @app.post("/api/memory/{rec_id}/pin")
    def memory_pin(rec_id: int, req: PinRequest) -> dict:
        if not engine.memory.pin(rec_id, req.pinned):
            raise HTTPException(404, "запись памяти не найдена")
        return {"ok": True, "id": rec_id, "pinned": req.pinned}

    @app.get("/api/diary")
    def diary(limit: int = 60) -> dict:
        return {"diary": engine.diary(limit=limit)}

    @app.get("/api/user-card")
    def user_card_get() -> dict:
        return {"user_card": {k: v for k, v in engine.user_card().items()
                              if k != "locked"}}

    @app.put("/api/user-card")
    def user_card_put(req: UserCardUpdate) -> dict:
        card = engine.save_user_card(req.model_dump(exclude_none=True),
                                     manual=True)
        return {"ok": True, "user_card": card}

    @app.get("/api/persona/gallery")
    def persona_gallery() -> dict:
        return {"presets": presets.gallery(),
                "current": engine.persona.name}

    @app.post("/api/persona/select")
    def persona_select(req: SelectPresetRequest) -> dict:
        try:
            card = engine.apply_preset(req.id,
                                       keep_memory=req.keep_memory)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        return {"ok": True, "persona": card.to_dict()}

    @app.get("/api/profile")
    def profile_get() -> dict:
        return engine.get_profile()

    @app.put("/api/profile")
    def profile_put(req: dict) -> dict:
        try:
            return engine.save_manual_profile(req)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/profile/reset-learned")
    def profile_reset_learned() -> dict:
        return engine.reset_learned_profile()

    @app.get("/api/export")
    def export() -> dict:
        return engine.export_state()

    @app.post("/api/import")
    def import_state(data: dict) -> dict:
        try:
            counts = engine.import_state(data)
        except (ValueError, TypeError, KeyError) as e:
            raise HTTPException(400, f"Некорректный файл импорта: {e}") from e
        return {"ok": True, "imported": counts}

    @app.get("/api/adaptation")
    def adaptation() -> dict:
        return {
            "initial": engine.adaptation.initial(),
            "current": engine.adaptation.get_all(),
            "bounds": engine.adaptation.bounds,
            "journal": [
                {"ts": e.ts, "name": e.name, "old_value": e.old_value,
                 "new_value": e.new_value, "signal": e.signal}
                for e in engine.adaptation.journal(limit=300)],
            "milestones": engine.milestones(),
            "milestone_thresholds": sorted(MILESTONES),
        }

    @app.post("/api/adaptation/reset")
    def adaptation_reset() -> dict:
        engine.adaptation.reset(signal="сброс через UI")
        return {"ok": True, "current": engine.adaptation.get_all()}

    @app.get("/api/city-news")
    async def city_news(refresh: bool = False) -> dict:
        return await engine.city_news(refresh=refresh)

    @app.get("/api/persona")
    def persona_get() -> dict:
        return {"persona": engine.persona.to_dict(),
                "trait_labels": TRAIT_LABELS}

    @app.put("/api/persona")
    def persona_update(req: PersonaUpdate) -> dict:
        card = engine.persona
        if req.name is not None:
            card.name = req.name.strip() or card.name
        if req.traits is not None:
            card.traits.update(req.traits)
        if req.speech_style is not None:
            card.speech_style = req.speech_style
        if req.bio is not None:
            card.bio = req.bio
        if req.city is not None:
            card.city = req.city.strip()[:120]
        if req.country is not None:
            card.country = req.country.strip()[:120]
        if req.friends is not None:
            card.friends = clean_friends(req.friends)
        engine.save_persona(card)
        return {"ok": True, "persona": card.to_dict()}

    @app.post("/api/tick")
    def tick() -> dict:
        events = engine.catch_up()
        return {"ok": True, "events": [
            {"ts": e.ts, "text": e.text, "activity": e.activity}
            for e in events]}

    @app.post("/api/reset")
    def reset() -> dict:
        engine.reset()
        return {"ok": True}

    return app
