"""Трекер привычек: отметки по дням, streak, вероятность по дню недели,
гибкие расписания, «сила привычки» по мотивам Loop Habit Tracker и
тепловая карта года.

Вероятность выполнения привычки в день недели — байесовская оценка
Beta(1,1)-априор по истории отметок: p = (1 + успехи) / (2 + всего).

Расписания (`schedule`, JSON):
  {"type": "daily"}                        — каждый день (по умолчанию)
  {"type": "weekdays", "days": [0..6]}     — по дням недели (пн=0)
  {"type": "per_week", "times": N}         — N раз в неделю

Сила привычки (strength, 0..1) — скользящая оценка по расписанию:
каждый выполненный пункт графика двигает score к 1.0
(s += (1-s)·GROWTH), каждый пропущенный — плавно затухает
(s *= DECAY): один пропуск не обнуляет серию, как в Loop.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timedelta

_SCHEMA = """
CREATE TABLE IF NOT EXISTS habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_ts REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    schedule TEXT
);
CREATE TABLE IF NOT EXISTS habit_marks (
    habit_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    done INTEGER NOT NULL,
    UNIQUE(habit_id, day)
);
"""

DOW_NAMES = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]

DEFAULT_SCHEDULE = {"type": "daily"}

# Параметры «силы привычки»: асимптотический рост и мягкое затухание.
STRENGTH_GROWTH = 0.12   # выполненный пункт графика: s += (1-s)·G
STRENGTH_DECAY = 0.97    # пропущенный пункт графика: s *= D


def normalize_schedule(raw: dict | str | None) -> dict:
    """Приводит расписание к каноническому виду; ValueError на мусор."""
    if raw is None:
        return dict(DEFAULT_SCHEDULE)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("schedule: не JSON")
    if not isinstance(raw, dict):
        raise ValueError("schedule: нужен объект")
    t = raw.get("type", "daily")
    if t == "daily":
        return {"type": "daily"}
    if t == "weekdays":
        days = sorted({int(d) for d in raw.get("days") or []})
        if not days or any(d < 0 or d > 6 for d in days):
            raise ValueError("schedule.days: нужны номера дней 0..6")
        return {"type": "weekdays", "days": days}
    if t == "per_week":
        times = int(raw.get("times") or 0)
        if not 1 <= times <= 7:
            raise ValueError("schedule.times: 1..7")
        return {"type": "per_week", "times": times}
    raise ValueError(f"schedule.type: неизвестный '{t}'")


def schedule_label(sched: dict) -> str:
    if sched["type"] == "weekdays":
        return "по дням: " + ",".join(DOW_NAMES[d] for d in sched["days"])
    if sched["type"] == "per_week":
        return f"{sched['times']}×/нед"
    return "каждый день"


def scheduled_on(sched: dict, day: date) -> bool:
    """Входит ли день в расписание. Для 'N раз в неделю' любой день
    может засчитаться в недельную квоту."""
    if sched["type"] == "weekdays":
        return day.weekday() in sched["days"]
    return True  # daily и per_week: день потенциально «рабочий»


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


class HabitTracker:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.executescript(_SCHEMA)
        cols = {r["name"] for r in
                self._conn.execute("PRAGMA table_info(habits)")}
        if "schedule" not in cols:
            self._conn.execute(
                "ALTER TABLE habits ADD COLUMN schedule TEXT")
            self._conn.commit()

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def create(self, name: str, schedule: dict | None = None) -> int:
        sched = normalize_schedule(schedule)
        cur = self._conn.execute(
            "INSERT INTO habits(name, created_ts, schedule) "
            "VALUES (?, ?, ?)",
            (name.strip()[:80], time.time(), json.dumps(sched)))
        self._conn.commit()
        return int(cur.lastrowid)

    def update(self, habit_id: int, name: str | None = None,
               schedule: dict | None = None) -> None:
        sets, vals = [], []
        if name is not None:
            sets.append("name=?")
            vals.append(name.strip()[:80])
        if schedule is not None:
            sets.append("schedule=?")
            vals.append(json.dumps(normalize_schedule(schedule)))
        if sets:
            vals.append(habit_id)
            self._conn.execute(
                f"UPDATE habits SET {', '.join(sets)} WHERE id=?", vals)
            self._conn.commit()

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

    @staticmethod
    def _schedule_of(row: sqlite3.Row) -> dict:
        return normalize_schedule(row["schedule"]) \
            if row["schedule"] else dict(DEFAULT_SCHEDULE)

    # ------------------------------------------------------------------
    # Статистика
    # ------------------------------------------------------------------

    def streak(self, habit_id: int, today: date | None = None,
               sched: dict | None = None) -> int:
        """Серия подряд выполненных пунктов расписания, заканчивающаяся
        сегодня/вчера (для per_week — подряд закрытых недель)."""
        today = today or date.today()
        marks = self._marks(habit_id)
        if sched is None:
            row = self._conn.execute(
                "SELECT schedule FROM habits WHERE id=?",
                (habit_id,)).fetchone()
            sched = self._schedule_of(row) if row else dict(DEFAULT_SCHEDULE)
        if sched["type"] == "per_week":
            return self._streak_weekly(marks, sched["times"], today)
        # daily / weekdays: идём назад по дням расписания.
        cur = today
        if not marks.get(cur.isoformat()):
            cur -= timedelta(days=1)
        n = 0
        while True:
            if marks.get(cur.isoformat()):
                n += 1
            elif scheduled_on(sched, cur):
                break          # пропуск запланированного дня — серия кончилась
            cur -= timedelta(days=1)
            if today - cur > timedelta(days=370 * 3):
                break
        return n

    @staticmethod
    def _streak_weekly(marks: dict[str, int], times: int,
                       today: date) -> int:
        """Серия недель с ≥times выполнений. Текущая неделя считается,
        только если квота уже закрыта."""
        def week_done(w_start: date) -> int:
            return sum(
                marks.get((w_start + timedelta(days=i)).isoformat(), 0)
                for i in range(7))
        n = 0
        w = _week_start(today)
        if week_done(w) >= times:
            n = 1
        w -= timedelta(days=7)
        while week_done(w) >= times:
            n += 1
            w -= timedelta(days=7)
        return n

    def strength(self, habit_id: int, today: date | None = None,
                 sched: dict | None = None,
                 marks: dict[str, int] | None = None) -> float:
        """«Сила привычки» 0..1 по мотивам Loop: выполненный пункт
        расписания двигает к 1, пропущенный — плавно затухает."""
        today = today or date.today()
        marks = marks if marks is not None else self._marks(habit_id)
        if sched is None:
            row = self._conn.execute(
                "SELECT schedule FROM habits WHERE id=?",
                (habit_id,)).fetchone()
            sched = self._schedule_of(row) if row else dict(DEFAULT_SCHEDULE)
        if not marks:
            return 0.0
        first = min(date.fromisoformat(d) for d in marks)
        s = 0.0
        if sched["type"] == "per_week":
            w = _week_start(first)
            while w <= _week_start(today):
                cnt = sum(marks.get(
                    (w + timedelta(days=i)).isoformat(), 0)
                    for i in range(7))
                if cnt >= sched["times"]:
                    s += (1 - s) * STRENGTH_GROWTH
                elif cnt > 0:
                    s += (1 - s) * STRENGTH_GROWTH * (cnt / sched["times"])
                elif w < _week_start(today):  # прошлая пустая неделя — decay
                    s *= 0.93
                w += timedelta(days=7)
            return round(min(1.0, max(0.0, s)), 3)
        cur = first
        while cur <= today:
            done = marks.get(cur.isoformat())
            if done:
                s += (1 - s) * STRENGTH_GROWTH
            elif scheduled_on(sched, cur):
                s *= STRENGTH_DECAY
            cur += timedelta(days=1)
        return round(min(1.0, max(0.0, s)), 3)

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

    def heatmap(self, habit_id: int, today: date | None = None,
                weeks: int = 53) -> list[dict]:
        """Годовая раскладка для теплокарты: недели по 7 дней, колонки
        слева-направо; каждая ячейка {day, done, marked, future}."""
        today = today or date.today()
        marks = self._marks(habit_id)
        end = today + timedelta(days=6 - today.weekday())  # конец недели
        start = end - timedelta(days=weeks * 7 - 1)
        cells = []
        cur = start
        while cur <= end:
            key = cur.isoformat()
            done = marks.get(key)
            cells.append({"day": key,
                          "done": bool(done),
                          "marked": done is not None,
                          "future": cur > today})
            cur += timedelta(days=1)
        return cells

    def due_today(self, sched: dict, marks: dict[str, int],
                  today: date) -> bool:
        """Нужно ли выполнять привычку сегодня (ещё не отмечена)."""
        if marks.get(today.isoformat()):
            return False
        if sched["type"] == "weekdays":
            return today.weekday() in sched["days"]
        if sched["type"] == "per_week":
            w = _week_start(today)
            cnt = sum(marks.get(
                (w + timedelta(days=i)).isoformat(), 0) for i in range(7))
            return cnt < sched["times"]
        return True

    def list(self, today: date | None = None) -> list[dict]:
        today = today or date.today()
        rows = self._conn.execute(
            "SELECT id, name, schedule FROM habits WHERE active=1 ORDER BY id"
        ).fetchall()
        out = []
        for r in rows:
            hid = int(r["id"])
            marks = self._marks(hid)
            sched = self._schedule_of(r)
            out.append({
                "id": hid, "name": r["name"],
                "schedule": sched,
                "schedule_label": schedule_label(sched),
                "streak": self.streak(hid, today, sched),
                "strength": self.strength(hid, today, sched, marks),
                "due_today": self.due_today(sched, marks, today),
                "today_done": bool(marks.get(today.isoformat())),
                "weekday": self.weekday_stats(hid),
                "overall_p": round(self.overall_p(hid), 3),
                "heatmap": self.heatmap(hid, today),
            })
        return out

    def hints(self, threshold: float, today: date | None = None) -> list[dict]:
        """Привычки по расписанию сегодня, ещё не отмеченные (для
        daily/weekdays — ещё и с высокой обычной вероятностью дня)."""
        today = today or date.today()
        dow = today.weekday()
        hints = []
        for h in self.list(today):
            if h["today_done"] or not h["due_today"]:
                continue
            p = h["weekday"][dow]["p"]
            if h["schedule"]["type"] != "daily" or p >= threshold:
                hints.append({"id": h["id"], "name": h["name"],
                              "p": round(p, 2), "streak": h["streak"]})
        return sorted(hints, key=lambda x: -x["p"])
