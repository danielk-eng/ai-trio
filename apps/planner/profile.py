"""Профиль пользователя planner: дата рождения → возраст и знак зодиака.

Хранение — JSON-блоб в meta-таблице planner.db (ключ "profile"), поэтому
профиль автоматически попадает в export/import состояния.
"""

from __future__ import annotations

from datetime import date

MIN_BIRTH_YEAR = 1900

# Классические границы знаков зодиака (тропический круг): дата начала
# каждого знака. Знак определяется последней границей, не позже (м, д);
# до 20.01 включительно — Козерог.
ZODIAC_BOUNDS: list[tuple[int, int, str, str, str]] = [
    # (месяц, день, знак, начало, конец)
    (1, 20, "Водолей", "20.01", "18.02"),
    (2, 19, "Рыбы", "19.02", "20.03"),
    (3, 21, "Овен", "21.03", "19.04"),
    (4, 20, "Телец", "20.04", "20.05"),
    (5, 21, "Близнецы", "21.05", "20.06"),
    (6, 21, "Рак", "21.06", "22.07"),
    (7, 23, "Лев", "23.07", "22.08"),
    (8, 23, "Дева", "23.08", "22.09"),
    (9, 23, "Весы", "23.09", "22.10"),
    (10, 23, "Скорпион", "23.10", "21.11"),
    (11, 22, "Стрелец", "22.11", "21.12"),
    (12, 22, "Козерог", "22.12", "19.01"),
]


def zodiac_sign(month: int, day: int) -> str:
    """Знак зодиака по дате (месяц, день) с классическими границами."""
    sign = "Козерог"
    for m, d, name, *_ in ZODIAC_BOUNDS:
        if (month, day) >= (m, d):
            sign = name
    return sign


def zodiac_info(birth: date) -> dict:
    """Полная карточка знака: имя, период."""
    best = ZODIAC_BOUNDS[-1]          # (12, 22) Козерог — для 22.12–31.12
    for bound in ZODIAC_BOUNDS:
        if (birth.month, birth.day) >= (bound[0], bound[1]):
            best = bound
    _, _, name, start, end = best
    # Границы 01.01–19.01 принадлежат Козерогу.
    if (birth.month, birth.day) < (1, 20):
        name, start, end = "Козерог", "22.12", "19.01"
    return {"sign": name, "period": f"{start}–{end}"}


def validate_birthdate(raw: str, today: date | None = None) -> date:
    """Парсит и проверяет дату рождения.

    Ошибки → ValueError с понятным текстом (API вернёт 422).
    """
    today = today or date.today()
    raw = (raw or "").strip()
    try:
        birth = date.fromisoformat(raw)
    except ValueError:
        raise ValueError(
            "Дата рождения должна быть в формате ГГГГ-ММ-ДД") from None
    if birth > today:
        raise ValueError("Дата рождения не может быть в будущем")
    if birth.year < MIN_BIRTH_YEAR:
        raise ValueError(f"Дата рождения раньше {MIN_BIRTH_YEAR} года "
                         "не поддерживается")
    return birth


def age_years(birth: date, today: date | None = None) -> int:
    today = today or date.today()
    return today.year - birth.year - (
        (today.month, today.day) < (birth.month, birth.day))
