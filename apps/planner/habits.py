"""Трекер привычек: отметки по дням, streak, вероятность по дню недели.

Вероятность выполнения привычки в день недели — байесовская оценка
Beta(1,1)-априор по истории отметок: p = (1 + успехи) / (2 + всего).
Это второй сигнал адаптации приложения: вероятности учатся на
поведении пользователя и видны в разделе «Адаптация».
"""

from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, timedelta

_SCHEMA = """
CREATE TABLE IF NOT EXISTS habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_ts REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS habit_marks (
    habit_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    done INTEGER NOT NULL,
    UNIQUE(habit_id, day)
);
"""

DOW_NAMES = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


class HabitTracker:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def create(self, name: str) -> int:
        cur = self._conn.execute(
            "INSERT INTO habits(name, created_ts) VALUES (?, ?)",
            (name.strip()[:80], time.time()))
        self._conn.commit()
        return int(cur.lastrowid)

    def archive(self, habit_id: int) -> None:
        self._conn.execute("UPDATE habits SET active=0 WHERE id=?",
                           (habit_id,))
        self._conn.commit()

    def mark(self, habit_id: int, day: str, done: bool) -> None:
        self._conn.execute(
            "INSERT INTO habit_marks(habit_id, day, done) VALUES (?,?,?) "
            "ON CONFLICT(habit_id, day) DO UPDATE SET done=excluded.done",
            (habit_id, day, int(done)))
        self._conn.commit()

    def _marks(self, habit_id: int) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT day, done FROM habit_marks WHERE habit_id=?",
            (habit_id,)).fetchall()
        return {r["day"]: int(r["done"]) for r in rows}

    # ------------------------------------------------------------------
    # Статистика
    # ------------------------------------------------------------------

    def streak(self, habit_id: int, today: date | None = None) -> int:
        """Серия подряд выполненных дней, заканчивающаяся сегодня/вчера."""
        today = today or date.today()
        marks = self._marks(habit_id)
        cur = today if marks.get(today.isoformat()) else today - timedelta(1)
        n = 0
        while marks.get(cur.isoformat()):
            n += 1
            cur -= timedelta(days=1)
        return n

    def weekday_stats(self, habit_id: int) -> list[dict]:
        """По каждому дню недели: Beta(1,1)-оценка вероятности и число отметок."""
        marks = self._marks(habit_id)
        succ = [0] * 7
        total = [0] * 7
        for day_s, done in marks.items():
            try:
                dow = date.fromisoformat(day_s).weekday()
            except ValueError:
                continue
            total[dow] += 1
            succ[dow] += done
        return [{"dow": d, "name": DOW_NAMES[d], "n": total[d],
                 "p": (1 + succ[d]) / (2 + total[d])} for d in range(7)]

    def overall_p(self, habit_id: int) -> float:
        marks = self._marks(habit_id)
        n = len(marks)
        return (1 + sum(marks.values())) / (2 + n)

    def list(self, today: date | None = None) -> list[dict]:
        today = today or date.today()
        rows = self._conn.execute(
            "SELECT id, name FROM habits WHERE active=1 ORDER BY id"
        ).fetchall()
        out = []
        for r in rows:
            hid = int(r["id"])
            marks = self._marks(hid)
            out.append({
                "id": hid, "name": r["name"],
                "streak": self.streak(hid, today),
                "today_done": bool(marks.get(today.isoformat())),
                "weekday": self.weekday_stats(hid),
                "overall_p": round(self.overall_p(hid), 3),
            })
        return out

    def hints(self, threshold: float, today: date | None = None) -> list[dict]:
        """Привычки, которые обычно выполняются в этот день недели,
        но сегодня ещё не отмечены."""
        today = today or date.today()
        dow = today.weekday()
        hints = []
        for h in self.list(today):
            if h["today_done"]:
                continue
            p = h["weekday"][dow]["p"]
            if p >= threshold:
                hints.append({"id": h["id"], "name": h["name"],
                              "p": round(p, 2), "streak": h["streak"]})
        return sorted(hints, key=lambda x: -x["p"])
