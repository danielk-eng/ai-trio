"""Тесты трекера привычек: streak, вероятности по дню недели, подсказки."""

import sqlite3
from datetime import date, timedelta

import pytest

from apps.planner.habits import HabitTracker


def make_tracker() -> HabitTracker:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return HabitTracker(conn)


def mark_days(t, hid, days_done: list[str], days_fail=None):
    for d in days_done:
        t.mark(hid, d, True)
    for d in days_fail or []:
        t.mark(hid, d, False)


def test_streak_counts_consecutive():
    t = make_tracker()
    hid = t.create("зарядка")
    today = date.today()
    days = [(today - timedelta(i)).isoformat() for i in range(3)]
    mark_days(t, hid, days)
    assert t.streak(hid, today) == 3
    t.mark(hid, (today - timedelta(1)).isoformat(), False)
    assert t.streak(hid, today) == 1  # серия прервана вчерашним пропуском


def test_streak_allows_today_unmarked():
    t = make_tracker()
    hid = t.create("чтение")
    today = date.today()
    mark_days(t, hid, [(today - timedelta(1)).isoformat(),
                       (today - timedelta(2)).isoformat()])
    assert t.streak(hid, today) == 2  # сегодня ещё не отмечено — серия жива


def test_weekday_probability_learns():
    t = make_tracker()
    hid = t.create("бег")
    # находим 4 прошлых понедельника и один вторник
    today = date.today()
    mondays = [(today - timedelta(days=(today.weekday() - 0) % 7 + 7 * i))
               .isoformat() for i in range(4)]
    tue = (today - timedelta(days=(today.weekday() - 1) % 7 or 7)).isoformat()
    mark_days(t, hid, mondays, [tue])
    stats = t.weekday_stats(hid)
    assert stats[0]["p"] == pytest.approx((1 + 4) / (2 + 4), abs=1e-6)
    assert stats[1]["p"] == pytest.approx((1 + 0) / (2 + 1), abs=1e-6)
    assert stats[2]["p"] == pytest.approx(0.5)  # нет данных — априор


def test_hints_only_for_probable_unmarked():
    t = make_tracker()
    hid = t.create("медитация")
    today = date.today()
    # три прошлых таких же дня недели — все выполнены → p=4/5=0.8
    days = [(today - timedelta(weeks=i + 1)).isoformat() for i in range(3)]
    mark_days(t, hid, days)
    hints = t.hints(threshold=0.55, today=today)
    assert any(h["id"] == hid for h in hints)
    # отметили сегодня → подсказка исчезает
    t.mark(hid, today.isoformat(), True)
    assert not any(h["id"] == hid for h in t.hints(0.55, today))


def test_list_shape():
    t = make_tracker()
    hid = t.create("вода")
    t.mark(hid, date.today().isoformat(), True)
    h = t.list()[0]
    assert h["id"] == hid and h["today_done"] is True
    assert len(h["weekday"]) == 7
    assert h["streak"] == 1
