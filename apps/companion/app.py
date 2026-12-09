"""FastAPI-приложение «Живой собеседник»."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.env import load_env_file
from core.persona import TRAIT_LABELS

from .engine import CompanionEngine

STATIC_DIR = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class PersonaUpdate(BaseModel):
    name: str | None = None
    traits: dict[str, float] | None = None
    speech_style: str | None = None
    bio: str | None = None


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    load_env_file()

    engine = CompanionEngine(
        data_dir or os.environ.get("COMPANION_DATA_DIR"),
        tick_seconds=float(os.environ.get("COMPANION_TICK_SECONDS", "60")),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start_ticker()
        yield
        engine.stop_ticker()

    app = FastAPI(title="Живой собеседник", lifespan=lifespan)
    app.state.engine = engine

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

    @app.get("/api/memory")
    def memory(limit: int = 300) -> dict:
        recs = engine.memory.all(limit=limit)
        return {"memory": [
            {"id": r.id, "text": r.text, "type": r.type,
             "ts": r.ts, "importance": r.importance} for r in recs]}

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
        }

    @app.post("/api/adaptation/reset")
    def adaptation_reset() -> dict:
        engine.adaptation.reset(signal="сброс через UI")
        return {"ok": True, "current": engine.adaptation.get_all()}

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
