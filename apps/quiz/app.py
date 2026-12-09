"""FastAPI-приложение «Фабрика опросников»."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.env import load_env_file

from .engine import QuizEngine

STATIC_DIR = Path(__file__).parent / "static"


class QuizIn(BaseModel):
    topic: str = Field(min_length=1, max_length=120)


class SubmitIn(BaseModel):
    answers: list[str | None] = Field(max_length=20)


class CheckIn(BaseModel):
    index: int = Field(ge=0)
    chosen: str | None = None


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    load_env_file()

    engine = QuizEngine(data_dir or os.environ.get("QUIZ_DATA_DIR"))

    app = FastAPI(title="Фабрика опросников")
    app.state.engine = engine

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/api/health")
    def health() -> dict:
        llm = engine.llm
        return {
            "status": "ok",
            "llm": {"offline": llm.offline,
                    "model": "offline-stub" if llm.offline
                             else llm.settings.model,
                    "base_url": llm.settings.base_url},
            "trends": {"demo": engine._meta_get("demo") == "1",
                       "day": engine._meta_get("trend_day") or ""},
        }

    # ---------------- Темы ----------------

    @app.get("/api/topics")
    async def topics() -> dict:
        return await engine.trending()

    @app.post("/api/topics/refresh")
    async def topics_refresh() -> dict:
        return await engine.trending(force=True)

    # ---------------- Викторины ----------------

    @app.post("/api/quizzes")
    async def quiz_create(req: QuizIn) -> dict:
        try:
            return await engine.create_quiz(req.topic)
        except ValueError as e:
            raise HTTPException(422, str(e))
        except Exception as e:
            raise HTTPException(
                503, f"Не удалось получить статью: {str(e)[:200]}")

    @app.get("/api/quizzes/{quiz_id}")
    def quiz_get(quiz_id: int) -> dict:
        try:
            return engine.quiz_view(quiz_id)
        except KeyError:
            raise HTTPException(404, "Викторина не найдена")

    @app.post("/api/quizzes/{quiz_id}/check")
    def quiz_check(quiz_id: int, req: CheckIn) -> dict:
        try:
            return engine.check(quiz_id, req.index, req.chosen)
        except KeyError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/quizzes/{quiz_id}/submit")
    def quiz_submit(quiz_id: int, req: SubmitIn) -> dict:
        try:
            return engine.submit(quiz_id, req.answers)
        except KeyError:
            raise HTTPException(404, "Викторина не найдена")

    @app.get("/api/quizzes/{quiz_id}/result")
    def quiz_result(quiz_id: int) -> dict:
        try:
            return engine.result(quiz_id)
        except KeyError as e:
            raise HTTPException(404, str(e))

    @app.get("/api/history")
    def history() -> dict:
        return engine.history()

    # ---------------- Адаптация ----------------

    @app.get("/api/adaptation")
    def adaptation() -> dict:
        return engine.adaptation_snapshot()

    @app.post("/api/adaptation/reset")
    def adaptation_reset() -> dict:
        return engine.reset_adaptation()

    @app.get("/api/memory")
    def memory(limit: int = 50) -> dict:
        recs = engine.memory.all(limit=limit)
        return {"memory": [{"id": r.id, "text": r.text, "type": r.type,
                            "ts": r.ts, "importance": r.importance}
                           for r in recs]}

    return app
