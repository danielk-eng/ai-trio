"""Тесты офлайн-парсера событий календаря (apps/planner/calparse.py)."""

from datetime import datetime

from apps.planner.calparse import parse_event_text

# Фиксируем «сейчас»: среда 09.12.2026, 12:00
NOW = datetime(2026, 12, 9, 12, 0).timestamp()


def test_tomorrow_with_time():
    ev = parse_event_text("завтра в 15:00 встреча с Петей", now=NOW)
    assert ev is not None
    d = datetime.fromtimestamp(ev.start_ts)
    assert (d.year, d.month, d.day, d.hour, d.minute) == (2026, 12, 10, 15, 0)
    assert "встреча" in ev.title.lower() and "Петей" in ev.title
    assert ev.repeat_weekdays == []


def test_every_weekday_repeat():
    ev = parse_event_text("каждый понедельник в 9 зарядка", now=NOW)
    assert ev is not None
    assert ev.repeat_weekdays == [0]
    assert "зарядка" in ev.title.lower()
    d = datetime.fromtimestamp(ev.start_ts)
    assert (d.hour, d.minute) == (9, 0)


def test_daily_repeat():
    ev = parse_event_text("ежедневно в 8:30 выпить воду", now=NOW)
    assert ev.repeat_weekdays == list(range(7))


def test_explicit_date():
    ev = parse_event_text("15.12 в 18:30 ужин с мамой", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert (d.month, d.day, d.hour, d.minute) == (12, 15, 18, 30)


def test_named_month():
    ev = parse_event_text("20 декабря в 12 летим в отпуск", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert (d.month, d.day, d.hour) == (12, 20, 12)


def test_weekday_name():
    # среда сейчас; «в пятницу» → ближайшая пятница 11.12
    ev = parse_event_text("в пятницу вечером кино", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert d.weekday() == 4
    assert d.hour == 19
    assert (d.month, d.day) == (12, 11)


def test_evening_part():
    ev = parse_event_text("завтра в 7 вечера звонок", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert d.hour == 19


def test_time_only_today():
    ev = parse_event_text("в 18:00 созвон с командой", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert d.date() == datetime.fromtimestamp(NOW).date()
    assert d.hour == 18


def test_no_time_defaults_9():
    ev = parse_event_text("завтра день рождения", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert d.hour == 9 and d.day == 10


def test_unparseable_returns_none():
    assert parse_event_text("просто заметка без даты", now=NOW) is None


def test_weekday_abbreviation_repeat():
    # «пн» — сокращение: повтор должен распознаться и не попасть в заголовок.
    ev = parse_event_text("каждый пн в 9 зарядка", now=NOW)
    assert ev is not None
    assert ev.repeat_weekdays == [0]
    assert ev.title == "Зарядка"


def test_weekday_abbreviation_list():
    ev = parse_event_text("звонок по пн и чт в 10", now=NOW)
    assert ev is not None
    assert ev.repeat_weekdays == [0, 3]
    assert "пн" not in ev.title.lower() and "чт" not in ev.title.lower()


def test_weekday_abbreviation_single():
    # среда сейчас; «в сб» → ближайшая суббота 12.12
    ev = parse_event_text("в сб в 11 доставка", now=NOW)
    d = datetime.fromtimestamp(ev.start_ts)
    assert d.weekday() == 5 and (d.month, d.day) == (12, 12)
    assert ev.title == "Доставка"


def test_sreda_prefix_words_not_weekday():
    # «среди»/«средний» начинаются со стема «сред», но дня недели нет.
    ev = parse_event_text("встреча среди соседей завтра в 10", now=NOW)
    assert ev is not None and ev.repeat_weekdays == []
    assert "среди" in ev.title.lower()
    ev2 = parse_event_text("обед со средним звеном в пятницу в 13", now=NOW)
    assert ev2 is not None
    d = datetime.fromtimestamp(ev2.start_ts)
    assert d.weekday() == 4  # только пятница, не среда
    assert "средним" in ev2.title.lower()
