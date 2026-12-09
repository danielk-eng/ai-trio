"""Движок «Фабрики опросников»: тренды → фактура → генерация → прохождение.

Ядро: core.llm (генерация вопросов), core.adaptation (уровень сложности,
веса типов вопросов, интерес к темам + журнал сигналов), core.memory
(заметки о действиях пользователя).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from core.adaptation import AdaptationStore
from core.llm import LLMClient, LLMError, LLMSettings
from core.memory import MemoryStream

from . import questions as Q
from . import wiki
from .config import (ARTICLE_TTL_SEC, LLM_MAX_TOKENS, QUIZ_Q_MAX, QUIZ_Q_MIN,
                     TREND_TTL_SEC)

DATA_DIR = Path(__file__).parent / "data"

# Параметры адаптации:
# - difficulty_level 0..1 → число вопросов (5..8) и целевая сложность;
# - qtype:<тип> — вес типа вопроса: растёт при ошибках (нужна практика);
# - topic:<тема> — интерес к теме (динамический параметр, старт 0.5).
ADAPTATION_DEFAULTS: dict[str, float] = {
    "difficulty_level": 0.5,
    **{f"qtype:{t}": 1.0 for t in Q.QUESTION_TYPES},
}
ADAPTATION_BOUNDS: dict[str, tuple[float, float]] = {
    "difficulty_level": (0.1, 0.95),
    **{f"qtype:{t}": (0.2, 3.0) for t in Q.QUESTION_TYPES},
}
TOPIC_DEFAULT, TOPIC_MIN, TOPIC_MAX = 0.5, 0.0, 1.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trend_cache (
    article TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    views INTEGER NOT NULL DEFAULT 0,
    rank INTEGER NOT NULL DEFAULT 0,
    demo INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS article_cache (
    article TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    summary TEXT,
    text TEXT NOT NULL,
    url TEXT,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS quizzes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    article TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    generator TEXT NOT NULL,
    difficulty REAL NOT NULL,
    questions TEXT NOT NULL,
    created_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id INTEGER NOT NULL,
    finished_ts REAL NOT NULL,
    score INTEGER NOT NULL,
    total INTEGER NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def topic_key(topic: str) -> str:
    """Имя параметра интереса для темы (динамический параметр)."""
    slug = re.sub(r"\s+", " ", topic.strip().lower())[:40]
    return f"topic:{slug}"


class QuizEngine:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        llm: LLMClient | None = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        db = str(self.data_dir / "quiz.db")
        self.llm = llm or LLMClient(LLMSettings.from_env())
        self.memory = MemoryStream(db)
        self.adaptation = AdaptationStore(db, ADAPTATION_DEFAULTS,
                                        ADAPTATION_BOUNDS)
        self._conn = sqlite3.connect(db, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------
    # meta
    # ------------------------------------------------------------------

    def _meta_get(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def _meta_set(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self._conn.commit()

    # ------------------------------------------------------------------
    # Темы: тренды Wikipedia + интерес пользователя
    # ------------------------------------------------------------------

    async def refresh_trends(self, force: bool = False) -> dict[str, Any]:
        """Обновляет кэш трендов mostviewed; при сбое — демо-набор."""
        fetched = float(self._meta_get("trend_fetched") or 0)
        if not force and time.time() - fetched < TREND_TTL_SEC \
                and self._meta_get("trend_day"):
            return {"skipped": True, "demo": self._meta_get("demo") == "1"}
        demo = False
        try:
            topics, day = await wiki.fetch_trending()
        except Exception as e:
            topics, day = wiki.load_demo_topics()
            demo = True
            self._meta_set("trend_error", str(e)[:200])
        self._conn.execute("DELETE FROM trend_cache")
        for t in topics:
            self._conn.execute(
                "INSERT INTO trend_cache(article, title, views, rank, demo) "
                "VALUES (?,?,?,?,?)",
                (t["article"], t["title"], t["views"], t["rank"], int(demo)))
        self._conn.commit()
        self._meta_set("trend_day", day)
        self._meta_set("trend_fetched", str(time.time()))
        self._meta_set("demo", "1" if demo else "0")
        return {"skipped": False, "demo": demo, "day": day,
                "topics": len(topics)}

    def _topic_interest(self, topic: str) -> float:
        return self.adaptation.get(topic_key(topic), TOPIC_DEFAULT)

    def _bump_topic(self, topic: str, delta: float, *, signal: str) -> float:
        name = topic_key(topic)
        new = max(TOPIC_MIN, min(TOPIC_MAX,
                                 self.adaptation.get(name, TOPIC_DEFAULT)
                                 + delta))
        self.adaptation.set(name, new, signal=signal)
        return new

    async def trending(self, force: bool = False) -> dict[str, Any]:
        """Предлагаемые темы, отсортированные по интересу пользователя."""
        await self.refresh_trends(force)
        rows = self._conn.execute(
            "SELECT * FROM trend_cache ORDER BY rank").fetchall()
        items = [{
            "article": r["article"], "title": r["title"],
            "views": r["views"], "rank": r["rank"],
            "interest": round(self._topic_interest(r["article"]), 3),
        } for r in rows]
        items.sort(key=lambda t: (-t["interest"], -t["views"]))
        return {"topics": items, "demo": self._meta_get("demo") == "1",
                "day": self._meta_get("trend_day") or "",
                "error": self._meta_get("trend_error")}

    # ------------------------------------------------------------------
    # Фактура: статья Wikipedia с кэшем
    # ------------------------------------------------------------------

    async def _article(self, topic: str) -> wiki.WikiArticle:
        cached = self._conn.execute(
            "SELECT * FROM article_cache WHERE article=?", (topic,)).fetchone()
        if cached and time.time() - cached["fetched_at"] < ARTICLE_TTL_SEC:
            return wiki.WikiArticle(
                article=cached["article"], title=cached["title"],
                summary=cached["summary"] or "", text=cached["text"],
                url=cached["url"] or "")
        art = await wiki.gather_article(topic)
        if not art.demo:  # демо-тексты в кэше не нужны — читаются из файла
            self._conn.execute(
                "INSERT INTO article_cache(article, title, summary, text, "
                "url, fetched_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(article) DO UPDATE SET title=excluded.title, "
                "summary=excluded.summary, text=excluded.text, "
                "url=excluded.url, fetched_at=excluded.fetched_at",
                (art.article, art.title, art.summary, art.text, art.url,
                 time.time()))
            self._conn.commit()
        return art

    # ------------------------------------------------------------------
    # Генерация викторины
    # ------------------------------------------------------------------

    def _quiz_size(self) -> tuple[int, float]:
        level = self.adaptation.get("difficulty_level")
        count = QUIZ_Q_MIN + round((QUIZ_Q_MAX - QUIZ_Q_MIN) * level)
        return count, 1.0 + 2.0 * level  # целевая сложность 1..3

    def _type_weights(self) -> dict[str, float]:
        return {t: self.adaptation.get(f"qtype:{t}", 1.0)
                for t in Q.QUESTION_TYPES}

    async def _gen_llm(self, title: str, text: str, count: int,
                       target: float,
                       weights: dict[str, float]) -> list[Q.Question] | None:
        """LLM-генерация с повторной попыткой при битом JSON.

        Работает и в офлайн-режиме: офлайн-движок core/llm.py отвечает
        на этот промпт валидным JSON той же схемы (генерация
        core/quizgen), так что конвейер идентичен с ключом и без.
        """
        label = "лёгких" if target < 1.7 else \
                "сложных" if target > 2.3 else "средних по сложности"
        hint = ", ".join(sorted(weights, key=weights.get,
                                reverse=True)[:3])
        for attempt in range(2):
            try:
                msgs = Q.build_llm_messages(title, text, count, label, hint)
                if attempt:
                    msgs.append({"role": "user", "content":
                                 "Ответ не распарсился. Пришли только "
                                 "JSON-массив, без текста и markdown."})
                resp = await self.llm.chat(
                    msgs, temperature=0.4, max_tokens=LLM_MAX_TOKENS)
                qs = Q.parse_llm_questions(resp.content)
                if len(qs) >= max(3, count - 2):
                    return qs
            except (LLMError, Q.QuestionParseError):
                continue
        return None

    async def create_quiz(self, topic: str) -> dict[str, Any]:
        """Полный конвейер: тема → статья → вопросы → викторина в БД."""
        topic = topic.strip()
        if not topic:
            raise ValueError("Пустая тема")
        count, target = self._quiz_size()
        weights = self._type_weights()
        art = await self._article(topic)
        qs: list[Q.Question] = []
        llm_qs = await self._gen_llm(art.title, art.text, count,
                                     target, weights)
        if llm_qs:
            qs = Q.select_questions(llm_qs, count, target, weights)
            generator = "offline" if self.llm.offline else "llm"
        if not qs:
            qs = Q.generate_offline(art.title, art.text, count, target,
                                    weights)
            generator = "offline" if self.llm.offline \
                else "offline-fallback"
        if not qs:
            raise ValueError(f"Не удалось сгенерировать вопросы по «{topic}»")
        level = self.adaptation.get("difficulty_level")
        cur = self._conn.execute(
            "INSERT INTO quizzes(topic, article, title, url, generator, "
            "difficulty, questions, created_ts) VALUES (?,?,?,?,?,?,?,?)",
            (topic, art.article, art.title, art.url, generator, level,
             json.dumps([q.to_dict() for q in qs], ensure_ascii=False),
             time.time()))
        self._conn.commit()
        quiz_id = int(cur.lastrowid)
        # Сигналы интереса: выбранная тема растёт, пропущенные — чуть падают.
        self._bump_topic(art.article, +0.15,
                         signal=f"выбрана тема «{art.title}»")
        rows = self._conn.execute("SELECT article FROM trend_cache").fetchall()
        for r in rows:
            if r["article"] != art.article:
                self._bump_topic(r["article"], -0.02,
                                 signal=f"пропущена при выборе «{art.title}»")
        self.memory.add(
            f"[викторина] создана по теме «{art.title}»: {len(qs)} вопросов, "
            f"генератор {generator}", type="quiz", importance=5)
        return self.quiz_view(quiz_id)

    # ------------------------------------------------------------------
    # Прохождение
    # ------------------------------------------------------------------

    def _quiz_row(self, quiz_id: int) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
        if row is None:
            raise KeyError("Викторина не найдена")
        return row

    def quiz_view(self, quiz_id: int) -> dict[str, Any]:
        row = self._quiz_row(quiz_id)
        qs = [Q.Question.from_dict(d) for d in json.loads(row["questions"])]
        return {
            "id": row["id"], "topic": row["topic"], "title": row["title"],
            "url": row["url"], "generator": row["generator"],
            "difficulty": row["difficulty"], "created_ts": row["created_ts"],
            "questions": [{
                "i": i, "question": q.question, "qtype": q.qtype,
                "difficulty": q.difficulty,
                "options": Q.options_for(q, quiz_id * 1000 + i),
            } for i, q in enumerate(qs)],
            "attempts": self._attempt_count(quiz_id),
        }

    def _attempt_count(self, quiz_id: int) -> int:
        return int(self._conn.execute(
            "SELECT COUNT(*) FROM attempts WHERE quiz_id=?",
            (quiz_id,)).fetchone()[0])

    def check(self, quiz_id: int, index: int,
              chosen: str | None) -> dict[str, Any]:
        """Проверка одного ответа без записи попытки (мгновенный фидбек)."""
        row = self._quiz_row(quiz_id)
        qs = [Q.Question.from_dict(d) for d in json.loads(row["questions"])]
        if not 0 <= index < len(qs):
            raise KeyError("Вопрос не найден")
        q = qs[index]
        ok = chosen is not None and \
            re.sub(r"\s+", " ", chosen.strip().lower()) == \
            re.sub(r"\s+", " ", q.answer.strip().lower())
        return {"correct": ok, "answer": q.answer,
                "explanation": q.explanation}

    def submit(self, quiz_id: int,
               answers: list[str | None]) -> dict[str, Any]:
        """Оценка ответов, запись попытки и адаптация."""
        row = self._quiz_row(quiz_id)
        qs = [Q.Question.from_dict(d) for d in json.loads(row["questions"])]
        results, per_type = [], {}
        for i, q in enumerate(qs):
            chosen = answers[i] if i < len(answers) else None
            ok = chosen is not None and \
                re.sub(r"\s+", " ", chosen.strip().lower()) == \
                re.sub(r"\s+", " ", q.answer.strip().lower())
            c, n = per_type.get(q.qtype, (0, 0))
            per_type[q.qtype] = (c + int(ok), n + 1)
            results.append({
                "i": i, "question": q.question, "chosen": chosen,
                "correct": ok, "answer": q.answer,
                "explanation": q.explanation, "qtype": q.qtype,
            })
        score = sum(r["correct"] for r in results)
        total = len(qs)
        acc = score / total if total else 0.0
        self._conn.execute(
            "INSERT INTO attempts(quiz_id, finished_ts, score, total, "
            "detail) VALUES (?,?,?,?,?)",
            (quiz_id, time.time(), score, total,
             json.dumps(results, ensure_ascii=False)))
        self._conn.commit()
        # --- адаптация ---
        sig = f"викторина «{row['title']}»: верно {score}/{total}"
        if acc >= 0.75:
            self.adaptation.adjust("difficulty_level", +0.10, signal=sig)
        elif acc <= 0.40:
            self.adaptation.adjust("difficulty_level", -0.10, signal=sig)
        for t, (c, n) in per_type.items():
            t_acc = c / n
            if t_acc < 0.5:
                self.adaptation.adjust(
                    f"qtype:{t}", +0.20,
                    signal=f"ошибки по типу «{t}» ({c}/{n})")
            elif t_acc == 1.0:
                self.adaptation.adjust(
                    f"qtype:{t}", -0.10,
                    signal=f"тип «{t}» без ошибок ({c}/{n})")
        self._bump_topic(row["article"], +0.05,
                         signal=f"пройдена викторина «{row['title']}»")
        self.memory.add(f"[викторина] «{row['title']}» — {score}/{total}",
                        type="quiz", importance=6)
        return {
            "quiz_id": quiz_id, "score": score, "total": total,
            "accuracy": round(acc, 3),
            "difficulty_level": round(
                self.adaptation.get("difficulty_level"), 3),
            "results": results,
        }

    def result(self, quiz_id: int) -> dict[str, Any]:
        """Последняя попытка с разбором (для истории)."""
        self._quiz_row(quiz_id)
        row = self._conn.execute(
            "SELECT * FROM attempts WHERE quiz_id=? ORDER BY id DESC "
            "LIMIT 1", (quiz_id,)).fetchone()
        if row is None:
            raise KeyError("Попыток ещё не было")
        return {"quiz_id": quiz_id, "score": row["score"],
                "total": row["total"], "finished_ts": row["finished_ts"],
                "results": json.loads(row["detail"])}

    # ------------------------------------------------------------------
    # История и адаптация
    # ------------------------------------------------------------------

    def history(self) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT q.*, COUNT(a.id) AS attempts, "
            "MAX(CAST(a.score AS REAL)/a.total) AS best, "
            "(SELECT CAST(score AS REAL)/total FROM attempts "
            " WHERE quiz_id=q.id ORDER BY id DESC LIMIT 1) AS last "
            "FROM quizzes q LEFT JOIN attempts a ON a.quiz_id=q.id "
            "GROUP BY q.id ORDER BY q.id DESC").fetchall()
        return {"quizzes": [{
            "id": r["id"], "topic": r["topic"], "title": r["title"],
            "generator": r["generator"], "difficulty": r["difficulty"],
            "created_ts": r["created_ts"],
            "questions": len(json.loads(r["questions"])),
            "attempts": r["attempts"],
            "best": round(r["best"], 3) if r["best"] is not None else None,
            "last": round(r["last"], 3) if r["last"] is not None else None,
        } for r in rows]}

    def _type_stats(self) -> dict[str, dict[str, int]]:
        """Суммарная точность по типам вопросов из всех попыток."""
        stats: dict[str, dict[str, int]] = {}
        for row in self._conn.execute("SELECT detail FROM attempts"):
            for r in json.loads(row["detail"]):
                s = stats.setdefault(r["qtype"], {"ok": 0, "n": 0})
                s["n"] += 1
                s["ok"] += int(r["correct"])
        return stats

    def adaptation_snapshot(self) -> dict[str, Any]:
        stats = self._type_stats()
        topic_params = {k: v for k, v in self.adaptation.get_all().items()
                        if k.startswith("topic:")}
        return {
            "initial": self.adaptation.initial(),
            "current": self.adaptation.get_all(),
            "journal": [
                {"ts": e.ts, "name": e.name, "old_value": e.old_value,
                 "new_value": e.new_value, "signal": e.signal}
                for e in self.adaptation.journal(limit=300)],
            "difficulty_level": round(
                self.adaptation.get("difficulty_level"), 3),
            "types": [{
                "type": t, "weight": round(self.adaptation.get(f"qtype:{t}"), 3),
                "ok": stats.get(t, {}).get("ok", 0),
                "n": stats.get(t, {}).get("n", 0),
            } for t in Q.QUESTION_TYPES],
            "topics": [{
                "topic": k[len("topic:"):], "interest": round(v, 3)}
                for k, v in sorted(topic_params.items(),
                                   key=lambda kv: -kv[1])],
            "stats": {
                "quizzes": int(self._conn.execute(
                    "SELECT COUNT(*) FROM quizzes").fetchone()[0]),
                "attempts": int(self._conn.execute(
                    "SELECT COUNT(*) FROM attempts").fetchone()[0]),
            },
            "memory": [{"text": r.text, "type": r.type, "ts": r.ts}
                       for r in self.memory.last(15)],
        }

    def reset_adaptation(self) -> dict[str, Any]:
        """Сброс: сложность и веса типов → начальные, интересы тем → 0.5."""
        self.adaptation.reset(signal="сброс адаптации через UI")
        for name in self.adaptation.get_all():
            if name.startswith("topic:"):
                self.adaptation.set(name, TOPIC_DEFAULT,
                                    signal="сброс адаптации через UI")
        return {"ok": True, "current": self.adaptation.get_all()}
