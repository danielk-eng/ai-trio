"""Долгосрочный профиль собеседника: темы, стиль, активность.

В отличие от карточки пользователя (факты «кто ты»), профиль — это
наблюдения «как ты общаешься»: какие темы поднимаешь, коротко или
развёрнуто пишешь, с эмодзи или сухо, в какие часы активен.
Статистика копится инкрементально (running averages + счётчики тем),
ручные правки пользователя хранятся отдельно от выученного.

Хранилище — JSON-словарь в meta-таблице companion.db (ключ
``user_profile``), поэтому профиль переживает перезапуск и входит
в экспорт/импорт состояния.
"""

from __future__ import annotations

import re
import time
from typing import Any

from core.text import content_words

PROFILE_VERSION = 1

# Темы: максимум хранимых слов и слов на одно сообщение.
_MAX_TOPICS = 30
_TOPICS_PER_MSG = 4

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿️←-⇿]", re.UNICODE)
_TY_RE = re.compile(r"\b(ты|тебя|тебе|твой|твоя|твои|тобой)\b", re.IGNORECASE)
_VY_RE = re.compile(r"\b(вы|вас|вам|ваш|ваша|ваши|вами)\b", re.IGNORECASE)
_LAUGHTER_RE = re.compile(
    r"(?:\)|:){2,}|ха-?ха+|лол+|lol|😂|🤣", re.IGNORECASE)


def has_emoji(text: str) -> bool:
    return bool(_EMOJI_RE.search(text or ""))


def has_laughter(text: str) -> bool:
    return bool(_LAUGHTER_RE.search(text or ""))

# Служебные «стемы» глаголов/местоимений — не темы, в профиль не идут.
_TOPIC_BAN = {
    "знае", "знает", "знаю", "обожа", "обож", "любл", "люби", "нрав",
    "расс", "прив", "спас", "спро", "спра", "спраш", "скаж", "отве",
    "отвеча", "помн", "помо", "може", "хоте", "дума", "думае",
    "говор", "пишу", "чита", "смотри", "смотр", "слуша", "чувст",
    "дела", "идут", "идем", "есть", "быть", "буду", "была", "было",
    "если", "когда", "потом", "сегод", "вчера", "завтр", "утром",
    "вечер", "днем", "ночью", "просто", "очень", "тоже", "зачем",
    "почему", "сколь", "какой", "какая", "какие", "каков", "котор",
    "этот", "того", "тебя", "меня", "себя", "всем", "всех", "один",
    "будто", "может", "навер", "конеч", "здрав", "спаси", "пока ",
    "можно", "нужно", "надо ", "если", "давай", "хорош", "отлич",
}


def topic_stems(text: str, limit: int = _TOPICS_PER_MSG) -> list[str]:
    """Содержательные «стемы» сообщения без служебных слов."""
    words = sorted(content_words(text), key=len, reverse=True)
    out: list[str] = []
    for s in words:
        if len(s) >= 4 and s not in _TOPIC_BAN:
            out.append(s)
            if len(out) >= limit:
                break
    return out

# Ручные темы проверяются мягче: допускаем фразы до 60 символов.
_MANUAL_TOPIC_MAX = 60
_MANUAL_TOPICS_MAX = 20
_STYLE_HINT_MAX = 300
_NOTES_MAX = 600


def empty_profile() -> dict[str, Any]:
    """Пустой профиль: выученная часть + ручные правки."""
    return {
        "version": PROFILE_VERSION,
        "learned": {
            "messages": 0,
            "first_seen": None,
            "last_seen": None,
            "topics": {},          # stem -> {"count": int, "chars": int}
            "style": {
                # running averages, обновляются инкрементально
                "chars": 0.0,       # средняя длина сообщения
                "words": 0.0,       # среднее число слов
                "emoji_rate": 0.0,  # доля сообщений с эмодзи
                "short_rate": 0.0,  # доля коротких (<40 символов)
                "laughter_rate": 0.0,
                "question_rate": 0.0,
                "ty_rate": 0.0,     # доля сообщений на «ты»
                "vy_rate": 0.0,     # доля сообщений на «вы»
            },
            "hours": {},           # "0".."23" -> число сообщений
        },
        "manual": {
            "topics": [],          # любимые темы, заданные вручную
            "style_hint": "",      # свободная подсказка о стиле
            "notes": "",
        },
    }


def normalize_profile(raw: Any) -> dict[str, Any]:
    """Приводит произвольный JSON к валидному профилю (мягко)."""
    prof = empty_profile()
    if not isinstance(raw, dict):
        return prof
    learned = raw.get("learned") or {}
    manual = raw.get("manual") or {}
    prof["learned"]["messages"] = int(learned.get("messages") or 0)
    prof["learned"]["first_seen"] = learned.get("first_seen")
    prof["learned"]["last_seen"] = learned.get("last_seen")
    topics = learned.get("topics") or {}
    if isinstance(topics, dict):
        for stem, info in topics.items():
            if not isinstance(info, dict):
                continue
            try:
                count = max(0, int(info.get("count", 0)))
            except (TypeError, ValueError):
                continue
            if count <= 0:
                continue
            prof["learned"]["topics"][str(stem)[:40]] = {
                "count": count,
                "chars": max(0, int(info.get("chars", 0))),
            }
    style = learned.get("style") or {}
    for key in prof["learned"]["style"]:
        try:
            prof["learned"]["style"][key] = float(style.get(key, 0.0) or 0.0)
        except (TypeError, ValueError):
            pass
    hours = learned.get("hours") or {}
    if isinstance(hours, dict):
        for h, n in hours.items():
            try:
                hh = int(h)
                nn = int(n)
            except (TypeError, ValueError):
                continue
            if 0 <= hh <= 23 and nn > 0:
                prof["learned"]["hours"][str(hh)] = nn
    manual_topics = manual.get("topics") or []
    if isinstance(manual_topics, list):
        prof["manual"]["topics"] = [
            str(t).strip()[:_MANUAL_TOPIC_MAX]
            for t in manual_topics if str(t).strip()
        ][:_MANUAL_TOPICS_MAX]
    prof["manual"]["style_hint"] = str(
        manual.get("style_hint") or "")[:_STYLE_HINT_MAX].strip()
    prof["manual"]["notes"] = str(
        manual.get("notes") or "")[:_NOTES_MAX].strip()
    return prof


def validate_manual(payload: Any) -> dict[str, Any]:
    """Валидация ручной части профиля для PUT /api/profile.

    Принимает {"topics": [str], "style_hint": str, "notes": str};
    неизвестные поля отбрасываются, типы проверяются строго.
    """
    if not isinstance(payload, dict):
        raise ValueError("ожидается JSON-объект")
    manual = {"topics": [], "style_hint": "", "notes": ""}
    if "topics" in payload:
        topics = payload["topics"]
        if not isinstance(topics, list) or len(topics) > _MANUAL_TOPICS_MAX:
            raise ValueError(
                f"topics — список не более {_MANUAL_TOPICS_MAX} строк")
        for t in topics:
            if not isinstance(t, str) or len(t.strip()) > _MANUAL_TOPIC_MAX:
                raise ValueError("каждая тема — строка до 60 символов")
        manual["topics"] = [t.strip() for t in topics if t.strip()]
    if "style_hint" in payload:
        v = payload["style_hint"]
        if not isinstance(v, str) or len(v) > _STYLE_HINT_MAX:
            raise ValueError("style_hint — строка до 300 символов")
        manual["style_hint"] = v.strip()
    if "notes" in payload:
        v = payload["notes"]
        if not isinstance(v, str) or len(v) > _NOTES_MAX:
            raise ValueError("notes — строка до 600 символов")
        manual["notes"] = v.strip()
    return manual


# ----------------------------------------------------------------------
# Накопление статистики
# ----------------------------------------------------------------------

def learn(profile: dict[str, Any], text: str,
          ts: float | None = None) -> dict[str, Any]:
    """Добавляет наблюдение из сообщения пользователя. Мутирует профиль.

    Вызывается на каждое входящее сообщение — статистика копится
    инкрементально, тексты сообщений не хранятся.
    """
    text = (text or "").strip()
    if not text:
        return profile
    ts = time.time() if ts is None else ts
    learned = profile["learned"]
    n = learned["messages"] + 1
    learned["messages"] = n
    learned["first_seen"] = learned["first_seen"] or ts
    learned["last_seen"] = ts

    # --- стиль: running averages ---
    st = learned["style"]

    def _avg(key: str, value: float) -> None:
        st[key] += (value - st[key]) / n

    _avg("chars", len(text))
    _avg("words", len(text.split()))
    _avg("emoji_rate", 1.0 if has_emoji(text) else 0.0)
    _avg("short_rate", 1.0 if len(text) < 40 else 0.0)
    _avg("laughter_rate", 1.0 if has_laughter(text) else 0.0)
    _avg("question_rate", 1.0 if "?" in text else 0.0)
    _avg("ty_rate", 1.0 if _TY_RE.search(text) else 0.0)
    _avg("vy_rate", 1.0 if _VY_RE.search(text) else 0.0)

    # --- активность по часам ---
    import datetime as _dt
    hour = _dt.datetime.fromtimestamp(ts).hour
    hours = learned["hours"]
    hours[str(hour)] = hours.get(str(hour), 0) + 1

    # --- темы: до N содержательных слов на сообщение ---
    topics = learned["topics"]
    for stem in topic_stems(text):
        info = topics.get(stem)
        if info is None:
            topics[stem] = {"count": 1, "chars": len(text)}
        else:
            info["count"] += 1
            info["chars"] += len(text)
    # подрезаем до максимума по частоте
    if len(topics) > _MAX_TOPICS:
        for stem in sorted(topics, key=lambda s: -topics[s]["count"]
                           )[_MAX_TOPICS:]:
            topics.pop(stem, None)
    return profile


# ----------------------------------------------------------------------
# Производные данные
# ----------------------------------------------------------------------

def topic_list(profile: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    """Выученные темы с «уверенностью» 0..1 (доля от самой частой)."""
    topics = profile.get("learned", {}).get("topics") or {}
    if not topics:
        return []
    top = max(t["count"] for t in topics.values())
    out = sorted(topics.items(), key=lambda kv: -kv[1]["count"])
    return [{"topic": stem, "count": info["count"],
             "confidence": round(info["count"] / top, 2)}
            for stem, info in out[:limit]]


def active_hours(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Часы активности, отсортированные по частоте."""
    hours = profile.get("learned", {}).get("hours") or {}
    return [{"hour": int(h), "count": n}
            for h, n in sorted(hours.items(), key=lambda kv: -kv[1])[:5]]


def effective_topics(profile: dict[str, Any]) -> list[str]:
    """Объединение выученных и ручных тем (ручные — без дублей)."""
    learned = [t["topic"] for t in topic_list(profile, limit=5)]
    manual = list(profile.get("manual", {}).get("topics") or [])
    out: list[str] = []
    for t in manual + learned:
        if t and t not in out:
            out.append(t)
    return out[:8]


def style_directives(profile: dict[str, Any]) -> list[str]:
    """Директивы стиля для промпта (выученное + ручное).

    Формулировки подобраны так, чтобы офлайн-движок тоже их «чувствовал»:
    «отвечай кратко»/«отвечай развёрнуто» распознаются в system-промпте.
    """
    learned = profile.get("learned", {})
    st = learned.get("style") or {}
    n = learned.get("messages") or 0
    directives: list[str] = []
    manual = profile.get("manual") or {}

    hint = (manual.get("style_hint") or "").strip()
    if hint:
        directives.append(
            f"Собеседник просил отвечать так: {hint}. "
            "Учитывай это в стиле.")

    # Осмысленные выводы начинаем после нескольких сообщений.
    if n >= 5:
        if st.get("short_rate", 0) > 0.6 or st.get("chars", 999) < 60:
            directives.append(
                "Собеседник пишет коротко и неформально — "
                "отвечай кратко, 1-2 предложения, без официоза.")
        elif st.get("chars", 0) > 220:
            directives.append(
                "Собеседник пишет развёрнуто — "
                "отвечай развёрнуто, 3-5 предложений.")
        if st.get("emoji_rate", 0) > 0.45:
            directives.append(
                "Собеседнику комфортно с эмодзи — "
                "умеренно используй их в ответах.")
        elif st.get("emoji_rate", 0) < 0.08 and st.get("chars", 0) < 100:
            directives.append(
                "Собеседник почти не использует эмодзи — "
                "пиши суховато, без эмодзи и восклицаний.")
        if st.get("laughter_rate", 0) > 0.25:
            directives.append(
                "Собеседник шутит и смеётся — "
                "лёгкий юмор в ответах уместен.")
        ty, vy = st.get("ty_rate", 0), st.get("vy_rate", 0)
        if vy > 0.3 and vy > ty * 1.5:
            directives.append(
                "Собеседник общается на «вы» — "
                "отвечай уважительно-нейтрально, на «вы».")
        elif ty > 0.4:
            directives.append(
                "Собеседник пишет на «ты» — "
                "общайся неформально, на «ты».")

    topics = effective_topics(profile)
    if topics:
        joined = ", ".join(f"«{t}»" for t in topics[:4])
        directives.append(
            f"Любимые темы собеседника: {joined}. "
            "Изредка возвращайся к ним или задавай "
            "follow-up вопрос на интересную ему тему.")

    hours = active_hours(profile)
    if hours and n >= 10 and hours[0]["count"] / n > 0.4:
        directives.append(
            f"Собеседник чаще всего пишет около "
            f"{hours[0]['hour']:02d}:00 — можешь это учитывать "
            "в small-talk.")

    return directives


def summary(profile: dict[str, Any]) -> dict[str, Any]:
    """Компактное представление для UI «Что я о тебе узнала»."""
    learned = profile.get("learned") or {}
    manual = profile.get("manual") or {}
    return {
        "messages": learned.get("messages", 0),
        "first_seen": learned.get("first_seen"),
        "last_seen": learned.get("last_seen"),
        "topics": topic_list(profile, limit=10),
        "manual_topics": list(manual.get("topics") or []),
        "style": dict(learned.get("style") or {}),
        "active_hours": active_hours(profile),
        "style_hint": manual.get("style_hint") or "",
        "notes": manual.get("notes") or "",
        "directives": style_directives(profile),
    }
