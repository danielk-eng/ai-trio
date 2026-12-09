"""FastAPI-приложение «Личный календарь и новости»."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.env import load_env_file

from .engine import PlannerEngine

STATIC_DIR = Path(__file__).parent / "static"


class FeedbackRequest(BaseModel):
    action: str = Field(pattern="^(like|dislike|read|hide)$")


class EventIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    start_ts: float
    end_ts: float | None = None
    repeat_weekdays: list[int] | None = None
    notes: str = ""


class EventPatch(BaseModel):
    title: str | None = None
    start_ts: float | None = None
    end_ts: float | None = None
    repeat_weekdays: list[int] | None = None
    notes: str | None = None


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class HabitIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class MarkIn(BaseModel):
    day: str | None = None
    done: bool = True


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    load_env_file()

    engine = PlannerEngine(
        data_dir or os.environ.get("PLANNER_DATA_DIR"),
        feed_interval_min=float(
            os.environ.get("PLANNER_FEED_INTERVAL_MIN", "15")))

    app = FastAPI(title="Личный календарь и новости")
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
            "feeds": {"sources": [s["name"] for s in engine.sources],
                      "interval_min": engine.feed_interval / 60},
        }

    # ---------------- Новости ----------------

    @app.get("/api/news")
    async def news() -> dict:
        return await engine.ranked_news()

    @app.post("/api/news/refresh")
    async def news_refresh() -> dict:
        return await engine.refresh_news(force=True)

    @app.post("/api/news/{article_id}/feedback")
    def news_feedback(article_id: int, req: FeedbackRequest) -> dict:
        try:
            return engine.feedback(article_id, req.action)
        except KeyError:
            raise HTTPException(404, "Новость не найдена")

    @app.post("/api/news/{article_id}/summary")
    async def news_summary(article_id: int) -> dict:
        try:
            return await engine.summarize(article_id)
        except KeyError:
            raise HTTPException(404, "Новость не найдена")

    # ---------------- Календарь ----------------

    @app.get("/api/events")
    def events(t0: float, t1: float) -> dict:
        return {"events": engine.events_between(t0, t1),
                "demo": engine.demo_content}

    @app.get("/api/events/upcoming")
    def upcoming(hours: float = 48) -> dict:
        return {"events": engine.upcoming(hours)}

    @app.get("/api/calendar/stats")
    def cal_stats(days: int = 7) -> dict:
        return {"days": engine.busy_stats(days)}

    @app.post("/api/events")
    def event_create(req: EventIn) -> dict:
        eid = engine.add_event(req.title, req.start_ts, req.end_ts,
                               req.repeat_weekdays, req.notes)
        return {"ok": True, "id": eid}

    @app.put("/api/events/{event_id}")
    def event_update(event_id: int, req: EventPatch) -> dict:
        engine.update_event(event_id, **req.model_dump(exclude_unset=True))
        return {"ok": True}

    @app.delete("/api/events/{event_id}")
    def event_delete(event_id: int) -> dict:
        engine.delete_event(event_id)
        return {"ok": True}

    @app.post("/api/events/parse")
    async def event_parse(req: TextIn) -> dict:
        return await engine.parse_event(req.text)

    @app.post("/api/events/quick")
    async def event_quick(req: TextIn) -> dict:
        parsed = await engine.parse_event(req.text)
        if parsed["event"] is None:
            raise HTTPException(422, "Не удалось разобрать дату/время")
        ev = parsed["event"]
        ev["id"] = engine.add_event(
            ev["title"], ev["start_ts"],
            repeat_weekdays=ev["repeat_weekdays"] or None)
        return {"ok": True, "parsed_by": parsed["parsed_by"], "event": ev}

    # ---------------- Привычки ----------------

    @app.get("/api/habits")
    def habits() -> dict:
        return {"habits": engine.habits.list(),
                "demo": engine.demo_content,
                "hints": engine.habits.hints(
                    engine.adaptation.get("habit_remind_threshold"))}

    @app.post("/api/demo/reset")
    def demo_reset() -> dict:
        return engine.clear_demo()

    @app.post("/api/habits")
    def habit_create(req: HabitIn) -> dict:
        return {"ok": True, "id": engine.habits.create(req.name)}

    @app.delete("/api/habits/{habit_id}")
    def habit_delete(habit_id: int) -> dict:
        engine.habits.archive(habit_id)
        return {"ok": True}

    @app.post("/api/habits/{habit_id}/mark")
    def habit_mark(habit_id: int, req: MarkIn) -> dict:
        from datetime import date as _date
        day = req.day or _date.today().isoformat()
        try:
            _date.fromisoformat(day)
        except ValueError:
            raise HTTPException(422, "День должен быть YYYY-MM-DD")
        try:
            return engine.mark_habit(habit_id, day, req.done)
        except KeyError:
            raise HTTPException(404, "Привычка не найдена")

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
