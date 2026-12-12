"""Движок «Живого собеседника»: склеивает ядро (LLM, память, адаптация,
персона) с фоновой жизнью персонажа и хранением диалога в SQLite."""

from __future__ import annotations

import asyncio
import json
import math
import random
import re
import sqlite3
import time
import zlib
from pathlib import Path
from typing import Any, AsyncIterator

from core.adaptation import AdaptationStore
from core.llm import LLMClient, LLMSettings
from core.memory import MemoryRecord, MemoryStream
from core.persona import EmotionalState, PersonaCard
from core.text import lexical_sentiment, is_female_name, genderize

from . import life, news, presets, profile

DATA_DIR = Path(__file__).parent / "data"

# Параметры адаптации: начальные значения и допустимые границы.
ADAPTATION_DEFAULTS: dict[str, float] = {
    "relationship_level": 0.2,      # уровень отношений с пользователем
    "emotional_reactivity": 1.0,    # сила эмоциональной реакции на сообщения
    "verbosity": 0.5,               # развёрнутость ответов
    "initiative": 0.4,              # склонность писать первым
    "style:brevity": 0.5,           # 1 — короткие реплики, 0 — развёрнутые
    "style:emoji": 0.5,             # склонность к эмодзи в ответах
    "style:humor": 0.5,             # склонность к юмору в ответах
}
ADAPTATION_BOUNDS: dict[str, tuple[float, float]] = {
    "relationship_level": (0.0, 1.0),
    "emotional_reactivity": (0.5, 1.8),
    "verbosity": (0.1, 1.0),
    "initiative": (0.0, 1.0),
    "style:brevity": (0.0, 1.0),
    "style:emoji": (0.0, 1.0),
    "style:humor": (0.0, 1.0),
}

_REFLECT_EVERY = 8      # рефлексия раз в K сообщений пользователя
_HISTORY_TAIL = 12      # сколько последних реплик идёт в контекст
_MEMORY_TOP_K = 5       # сколько воспоминаний подмешивается в промпт
_FOLLOWUP_REL_MIN = 0.3   # минимальный уровень отношений для follow-up

# Вехи отношений: порог → особое сообщение-признание.
MILESTONES: dict[float, str] = {
    0.2: "Знаешь, а мы уже не просто случайные собеседники. "
         "Мне приятно, что ты заглядываешь.",
    0.4: "Поймала себя на том, что жду твоих сообщений. "
         "Мы ведь уже почти друзья, да?",
    0.6: "С тобой я чувствую себя понятой. Это редкость — "
         "спасибо, что ты есть.",
    0.8: "Мне кажется, я могу рассказать тебе всё на свете. "
         "Ты — один из самых близких мне людей.",
}

# Ночной сон: в этих часах персонаж спит (23:00–08:00).
SLEEP_START, SLEEP_END = 23, 8

_SLEEPY_LINES = [
    "мм… я уже сплю. давай утром, ладно?",
    "сонно бормочу: напишу тебе утром. спи тоже.",
    "я отрубилась на ночь… вижу сообщение, отвечу утром.",
]

# Лента новостей города: TTL кэша и «новостные» реплики пользователя.
NEWS_TTL = 30 * 60
_NEWS_INTENT_RE = re.compile(
    r"новост|что\s+(?:нового\s+в|случилось|происходит|в\s+городе|в\s+стране|"
    r"там\s+у\s+тебя)|свежие\s+события|что\s+по\s+новостям|"
    r"городские\s+новости|что\s+в\s+мо[её]м\s+городе",
    re.IGNORECASE)

_FOLLOWUP_LINES = {
    "close": [
        "Ты пропал — я уже начала скучать. Как ты там?",
        "Тишина у тебя сегодня… Забегай, когда будет минутка, я тут.",
        "Соскучилась по нашим разговорам. Что у тебя нового?",
    ],
    "mid": [
        "Эй, ты там? Заходи поболтать, если есть минутка.",
        "Давно не писал — всё в порядке?",
        "Как проходит твой день? Расскажи, мне интересно.",
    ],
    "low": [
        "Тихо у тебя сегодня… надеюсь, всё хорошо.",
        "Понимаю, что дела. Напиши, если захочется поговорить.",
    ],
}


def _today_at(now: float, hour: int, minute: int) -> float:
    """Timestamp сегодняшнего часа/минуты по локальному времени."""
    import datetime as _dt
    d = _dt.datetime.fromtimestamp(now)
    return _dt.datetime(d.year, d.month, d.day, hour, minute).timestamp()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    pending INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'chat',
    mood TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS diary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    ts REAL NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT NOT NULL UNIQUE,
    ts REAL NOT NULL,
    fetched REAL NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    demo INTEGER NOT NULL DEFAULT 0
);
"""


def split_bubbles(reply: str, *, max_bubbles: int = 4) -> list[str]:
    """Человеческая печать: ответ делится на 1–4 коротких бабла.

    Сначала по абзацам, иначе предложения группируются в 2–4 пузырька;
    короткий ответ остаётся одним сообщением.
    """
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n+", reply) if p.strip()]
    if len(paras) >= 2:
        bubbles = paras[:max_bubbles]
        if len(paras) > max_bubbles:
            bubbles[-1] = " ".join([bubbles[-1]] + paras[max_bubbles:])
        return bubbles
    text = re.sub(r"\s+", " ", reply).strip()
    if not text or len(text) <= 80:
        return [text] if text else []
    sentences = [s.strip() for s in
                 re.split(r"(?<=[.!?…])\s+", text) if s.strip()]
    if len(sentences) <= 1:
        return [text]
    per = math.ceil(len(sentences) /
                    max(2, min(max_bubbles, len(sentences))))
    bubbles = [" ".join(sentences[i:i + per])
               for i in range(0, len(sentences), per)][:max_bubbles]
    # крошечный хвост («🙂») сливаем с предыдущим баблом
    while len(bubbles) > 1 and len(bubbles[-1]) <= 3:
        bubbles[-1] = bubbles[-2] + " " + bubbles[-1]
        bubbles.pop(-2)
    return bubbles


def bubble_delay(text: str) -> float:
    """Пауза «печатает» перед баблом: зависит от его длины."""
    return min(0.45 + len(text) * 0.009, 1.4)


class CompanionEngine:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        llm: LLMClient | None = None,
        tick_seconds: float = 60.0,
        followup_seconds: float = 480.0,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        db = str(self.data_dir / "companion.db")
        self.llm = llm or LLMClient(LLMSettings.from_env())
        self.memory = MemoryStream(db)
        self.adaptation = AdaptationStore(db, ADAPTATION_DEFAULTS,
                                        ADAPTATION_BOUNDS)
        self._conn = sqlite3.connect(db, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        for col, ddl in (("kind", "TEXT NOT NULL DEFAULT 'chat'"),
                         ("mood", "TEXT NOT NULL DEFAULT ''"),
                         ("news", "TEXT NOT NULL DEFAULT ''")):
            try:  # миграция старых баз
                self._conn.execute(
                    f"ALTER TABLE messages ADD COLUMN {col} {ddl}")
                self._conn.commit()
            except sqlite3.OperationalError:
                pass
        self.tick_seconds = tick_seconds
        self.followup_seconds = followup_seconds
        self._ticker: asyncio.Task | None = None
        self.persona = self._load_persona()
        self.emotion = self._load_emotion()
        self._profile = self._load_profile()
        self._seed_demo()

    # ------------------------------------------------------------------
    # Состояние: персона и эмоции в meta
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

    def _load_persona(self) -> PersonaCard:
        raw = self._meta_get("persona")
        return PersonaCard.from_dict(json.loads(raw)) if raw else PersonaCard()

    def save_persona(self, card: PersonaCard) -> None:
        card.clamp_traits()
        self.persona = card
        self.emotion.baseline_valence = card.baseline_valence
        self.emotion.baseline_arousal = card.baseline_arousal
        self._meta_set("persona", json.dumps(card.to_dict(),
                                             ensure_ascii=False))
        self._save_emotion()

    def _load_emotion(self) -> EmotionalState:
        raw = self._meta_get("emotion")
        base = (self.persona.baseline_valence,
                self.persona.baseline_arousal)
        if raw:
            return EmotionalState.from_dict(json.loads(raw), *base)
        return EmotionalState(baseline_valence=base[0],
                              baseline_arousal=base[1])

    # ------------------------------------------------------------------
    # Демо-контент первого запуска
    # ------------------------------------------------------------------

    @property
    def demo_content(self) -> bool:
        """Признак, что в приложении лежат стартовые демо-данные."""
        return self._meta_get("demo_seed") == "1"

    def _seed_demo(self) -> None:
        """На первом старте (пустая БД) персонаж уже «живой»:

        пара событий дня в воспоминаниях, записи о себе и первое
        приветствие. Все записи помечены type="demo" и удаляются
        кнопкой полного сброса (↺).
        """
        if self._meta_get("demo_seed") is not None:
            return                      # демо уже посеяно или снято сбросом
        has_history = self._conn.execute(
            "SELECT 1 FROM messages LIMIT 1").fetchone()
        if has_history or self.memory.count():
            self._meta_set("demo_seed", "0")   # база не пустая — не сеем
            return
        now = time.time()
        for ts, text, activity in [
            (_today_at(now, 7, 40), "Нашла на антресолях старый "
             "скетчбук — там зарисовки двухлетней давности", "утренние дела"),
            (_today_at(now, 8, 30), "Сделала идеальную яичницу — "
             "редкое везение", "завтрак"),
            (_today_at(now, 11, 20), "Клиент в восторге от эскиза "
             "и написал длинный отзыв", "работа"),
        ]:
            self.memory.add(f"[жизнь] {text} (занятие: {activity})",
                            type="demo", importance=4,
                            ts=min(ts, now - 60))
        self.memory.add(
            "О себе: живу в небольшом городе, работаю "
            "иллюстратором-фрилансером", type="demo", importance=6,
            ts=now - 3600)
        self.memory.add(
            "О себе: люблю утренний кофе, акварельные скетчи "
            "и длинные прогулки", type="demo", importance=6,
            ts=now - 3500)
        activity = self.current_activity()["self"]
        self._add_message(
            "character",
            f"Привет! Я {self.persona.name}. Сейчас {activity} — "
            "заглядывай поболтать, я на связи.",
            ts=now - 300, pending=True)
        self._meta_set("demo_seed", "1")

    def _save_emotion(self) -> None:
        self._meta_set("emotion", json.dumps(self.emotion.to_dict()))

    # ------------------------------------------------------------------
    # Профиль собеседника (long-term: темы, стиль, активность)
    # ------------------------------------------------------------------

    def _load_profile(self) -> dict[str, Any]:
        raw = self._meta_get("user_profile")
        if raw:
            try:
                return profile.normalize_profile(json.loads(raw))
            except (ValueError, TypeError):
                pass
        return profile.empty_profile()

    def save_profile(self) -> None:
        self._meta_set("user_profile",
                       json.dumps(self._profile, ensure_ascii=False))

    def get_profile(self) -> dict[str, Any]:
        """Полный профиль + компактная сводка для UI."""
        return {"profile": self._profile,
                "summary": profile.summary(self._profile)}

    def save_manual_profile(self, manual: dict[str, Any]) -> dict[str, Any]:
        """Ручная часть профиля (темы/стиль/заметки); валидация внутри."""
        self._profile["manual"] = profile.validate_manual(manual)
        self.save_profile()
        return self.get_profile()

    def reset_learned_profile(self) -> dict[str, Any]:
        """Сброс выученной статистики; ручные правки сохраняются."""
        manual = self._profile.get("manual", {})
        self._profile = profile.empty_profile()
        self._profile["manual"] = manual
        self.save_profile()
        return self.get_profile()

    def _journal_signal(self, name: str, value: float,
                        signal: str) -> None:
        """Запись в журнал адаптации без отдельного параметра.

        Для динамических сигналов вида ``topic:<слово>`` — темы не
        являются весами, поэтому в adaptation_params они не создаются,
        а фиксируются только в журнале.
        """
        self._conn.execute(
            "INSERT INTO adaptation_log(ts, name, old_value, new_value, "
            "signal) VALUES (?,?,?,?,?)",
            (time.time(), name, None, value, signal))
        self._conn.commit()

    def _profile_learn(self, text: str) -> None:
        """Накопление профиля по сообщению + сигналы topic:/style:."""
        self._profile = profile.learn(self._profile, text)
        topics = self._profile["learned"]["topics"]
        for stem in profile.topic_stems(text, limit=2):
            info = topics.get(stem)
            count = info["count"] if info else 0
            self._journal_signal(
                f"topic:{stem}", float(count),
                "тема в сообщении пользователя")
        ad = self.adaptation

        def _drift(param: str, target: float, step: float,
                   signal: str) -> None:
            cur = ad.get(param)
            ad.set(param, cur + step * (target - cur), signal=signal)

        _drift("style:brevity",
               1.0 if len(text) < 40 else (0.0 if len(text) > 200
                                           else 0.5),
               0.05,
               "стиль: " + ("короткое сообщение" if len(text) < 40
                            else "длинное сообщение" if len(text) > 200
                            else "среднее сообщение"))
        _drift("style:emoji", 1.0 if profile.has_emoji(text) else 0.0,
               0.06,
               "стиль: сообщение " + ("с эмодзи" if profile.has_emoji(text)
                                       else "без эмодзи"))
        _drift("style:humor", 1.0 if profile.has_laughter(text) else 0.0,
               0.05,
               "стиль: сообщение " + ("с юмором" if profile.has_laughter(text)
                                       else "без юмора"))
        self.save_profile()

    # ------------------------------------------------------------------
    # Фоновая жизнь
    # ------------------------------------------------------------------

    def _last_slot(self, now: float) -> float:
        """Последний обработанный часовой слот; при первом запуске — текущий."""
        raw = self._meta_get("last_slot")
        return float(raw) if raw else now // life.HOUR * life.HOUR

    def catch_up(self, now: float | None = None) -> list[life.LifeEvent]:
        """Догоняет пропущенные часовые слоты жизни персонажа.

        Каждый слот обрабатывается ровно один раз (учёт через meta
        last_slot), так что повторные вызовы идемпотентны.
        """
        now = time.time() if now is None else now
        cur_slot = now // life.HOUR * life.HOUR
        slot = self._last_slot(now)
        events: list[life.LifeEvent] = []
        while slot < cur_slot:
            slot += life.HOUR
            ev = life.event_for_slot(slot)
            if ev:
                ev.ts = min(ev.ts, now)  # слот может быть текущим часом
                events.append(ev)
        initiative = self.adaptation.get("initiative")
        for i, ev in enumerate(events[-12:]):
            self.emotion.apply(ev.d_valence, ev.d_arousal, now=ev.ts)
            self.memory.add(
                f"[жизнь] {genderize(ev.text, feminine=self._fem())} "
                f"(занятие: {ev.activity})",
                type="life", importance=4, ts=ev.ts,
            )
            rng = random.Random(int(ev.ts) ^ 0x5F3759DF)
            wants_message = abs(ev.d_valence) >= 0.2 or \
                rng.random() < initiative * 0.4
            # Пишем первым только про свежие события (последние 2 слота)
            if wants_message and ev.ts > now - 2 * life.HOUR:
                self._add_message(
                    "character",
                    genderize(
                        life.proactive_text(ev, self.persona.name),
                        feminine=self._fem()),
                    ts=ev.ts, pending=True, kind="life")
        self.emotion.decay(now)
        self._save_emotion()
        self._meta_set("last_slot", str(cur_slot))
        self._sleep_cycle(now)
        self._diary_check(now)
        self._maybe_follow_up(now)
        self._daily_story_check(now)
        return events[-12:]

    # ------------------------------------------------------------------
    # Ночной сон, дневник, follow-up при молчании
    # ------------------------------------------------------------------

    def _asleep(self, ts: float | None = None) -> bool:
        """Персонаж спит в часах [SLEEP_START, 24) ∪ [0, SLEEP_END)."""
        hour = time.localtime(ts if ts is not None else time.time()).tm_hour
        return hour >= SLEEP_START or hour < SLEEP_END

    def _sleep_cycle(self, now: float) -> None:
        """Переходы сон/бодрствование: утром — реакция на ночные письма."""
        if self._asleep(now):
            self._meta_set("was_asleep", "1")
        elif self._meta_get("was_asleep") == "1":
            self._meta_set("was_asleep", "0")
            self._morning_after_night(now)

    def _morning_after_night(self, now: float) -> None:
        """Итог ночи: персонаж реагирует на то, что писали, пока он спал."""
        raw = self._meta_get("night_queue")
        queue: list[str] = json.loads(raw) if raw else []
        self._meta_set("night_queue", "[]")
        if not queue:
            return
        excerpt = queue[-1].strip()
        if len(excerpt) > 60:
            excerpt = excerpt[:60].rsplit(" ", 1)[0] + "…"
        n = len(queue)
        word = "сообщение" if n == 1 else \
            ("сообщения" if n < 5 else "сообщений")
        self.memory.add(
            f"Ночью пользователь написал {n} {word}: "
            + "; ".join(q[:60] for q in queue[-3:]),
            type="life", importance=6, ts=now)
        text = genderize(
            f"Доброе утро! Проснулась и прочитала тво"
            f"{'ё' if n == 1 else 'и'} {word} ночью — "
            f"про «{excerpt}». Всё в порядке? Я уже на связи.",
            feminine=self._fem())
        self._add_message("character", text, ts=now,
                          pending=True, kind="night")

    def _diary_check(self, now: float) -> None:
        """Смена календарного дня → дневниковая запись за прошедшие сутки."""
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        last_day = self._meta_get("diary_last_day")
        if last_day is None or last_day == today:
            if last_day is None:
                self._meta_set("diary_last_day", today)
            return
        import datetime as _dt
        day_start = _dt.datetime.strptime(last_day, "%Y-%m-%d").timestamp()
        recs = self.memory.window(day_start, day_start + 86400)
        text = self._compose_diary(last_day, recs)
        self._conn.execute(
            "INSERT INTO diary(day, ts, text) VALUES (?,?,?)",
            (last_day, day_start + 86400 - 1, text))
        self._conn.commit()
        self._meta_set("diary_last_day", today)

    def _compose_diary(self, day: str,
                       recs: list[MemoryRecord]) -> str:
        """Текст дневниковой записи: события жизни + впечатления от общения."""
        life_ev, user_msgs, facts = [], 0, []
        for r in recs:
            if "[жизнь]" in r.text:
                ev = re.sub(r"^\[жизнь\]\s*", "", r.text)
                ev = re.sub(r"\s*\(занятие:[^)]*\)\s*$", "", ev).rstrip(".")
                life_ev.append(ev)
            elif r.type == "dialog" and r.text.startswith("Пользователь:"):
                user_msgs += 1
            elif r.type == "fact":
                facts.append(r.text)
        tone = ("насыщенный" if len(life_ev) >= 3 else
                "с событиями" if life_ev else "тихий и размеренный")
        parts = [f"{day}. День выдался {tone}."]
        if life_ev:
            notable = "; ".join(e[0].lower() + e[1:] for e in life_ev[:3])
            parts.append(f"Запомнилось: {notable}.")
        if user_msgs:
            parts.append(
                f"Поговорили с тобой: {user_msgs} "
                f"сообщен{'ие' if user_msgs == 1 else 'ий'} — "
                + ("это согревает." if user_msgs >= 3 else
                   "коротко, но приятно."))
            if facts:
                parts.append(genderize(
                    f"Узнала новое: {facts[0]}.",
                    feminine=self._fem()))
        else:
            parts.append("С тобой так и не пересеклись — надеюсь, "
                         "у тебя был хороший день.")
        parts.append(random.Random(hash(day)).choice([
            "Спать пора.", "Завтра будет новый день.",
            "Пожалуй, хватит мыслей на сегодня."]))
        return " ".join(parts)

    def diary(self, limit: int = 60) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, day, ts, text FROM diary ORDER BY ts DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    def _maybe_follow_up(self, now: float) -> None:
        """Если пользователь молчит дольше followup_seconds и отношения
        достаточно тёплые — персонаж пишет ещё раз, по характеру."""
        if self._asleep(now):
            return
        last_user = float(self._meta_get("last_user_ts") or 0)
        if not last_user or now - last_user < self.followup_seconds:
            return
        last_fu = float(self._meta_get("last_followup_ts") or 0)
        if last_fu >= last_user:
            return          # уже напоминали после этого сообщения
        rel = self.adaptation.get("relationship_level")
        if rel < _FOLLOWUP_REL_MIN:
            return
        if self.emotion.valence < -0.25:
            group = "low"
        elif rel >= 0.55:
            group = "close"
        else:
            group = "mid"
        rng = random.Random(int(now // 60) ^ 0x5F37)
        self._add_message(
            "character",
            genderize(rng.choice(_FOLLOWUP_LINES[group]),
                      feminine=self._fem()),
            pending=True, kind="followup")
        self._meta_set("last_followup_ts", str(now))

    # ------------------------------------------------------------------
    # Истории и друзья: одно «жизненное» событие в день
    # ------------------------------------------------------------------

    def _daily_story_check(self, now: float) -> None:
        """Раз в день: история с развитием (3 дня) + новость о друге.

        Всё детерминировано по дате — повторные прогоны и догонка
        пропущенных дней дают тот же результат.
        """
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        if self._meta_get("story_day") == today:
            return
        self._meta_set("story_day", today)
        day_seed = zlib.crc32(today.encode())
        initiative = self.adaptation.get("initiative")
        story = life.story_for_day(now)
        if story:
            self.memory.add(
                f"[жизнь] {genderize(life.story_text(story), feminine=self._fem())}",
                type="life", importance=5, ts=now)
            # Пишем первым про завязку всегда, про развитие/финал —
            # по инициативе.
            if story["stage"] == 0 or \
                    random.Random(day_seed ^ story["stage"]).random() \
                    < initiative * 0.6:
                self._add_message(
                    "character",
                    genderize(life.story_proactive(story),
                              feminine=self._fem()),
                    pending=True, kind="story", mood=self._mood_bucket())
        friend_ev = life.friend_event_for_day(self.persona.friends, now)
        if friend_ev:
            self.memory.add(f"[жизнь] {friend_ev}", type="life",
                            importance=4, ts=now)
            if random.Random(day_seed ^ 0xF4E4).random() \
                    < initiative * 0.5:
                self._add_message(
                    "character",
                    genderize(
                        f"Кстати, новости от моих: "
                        f"{friend_ev[0].lower()}{friend_ev[1:]}. "
                        "Держу в курсе.",
                        feminine=self._fem()),
                    pending=True, kind="story", mood=self._mood_bucket())

    # ------------------------------------------------------------------
    # Новости города/страны персонажа (Google News RSS + кэш в SQLite)
    # ------------------------------------------------------------------

    def _news_place(self) -> tuple[str, str]:
        """Город и страна для ленты: персонаж → карточка пользователя."""
        card = self.user_card()
        city = (self.persona.city or "").strip() \
            or str(card.get("city") or "").strip()
        country = (self.persona.country or "").strip() \
            or str(card.get("country") or "").strip() or "Россия"
        return city, country

    def news_items(self, limit: int = 30) -> list[dict[str, Any]]:
        """Кэшированные новости; пустой кэш → демо-лента (demo=1)."""
        rows = self._conn.execute(
            "SELECT guid, title, link, source, summary, ts, demo FROM news "
            "ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()
        items = [dict(r) for r in rows]
        if items:
            return items
        return news.demo_items(limit=limit)

    async def refresh_city_news(self, force: bool = False
                                ) -> list[dict[str, Any]]:
        """Обновляет кэш ленты по TTL/смене города; возвращает новости.

        Офлайн-режим LLM → только демо-лента (сети нет). Сетевая ошибка
        → сохраняем старый кэш; при полностью пустом кэше — демо.
        """
        city, country = self._news_place()
        qkey = f"{city}|{country}"
        now = time.time()
        if (not force
                and self._meta_get("news_query") == qkey
                and now - float(self._meta_get("news_fetched_at") or 0)
                < NEWS_TTL):
            return self.news_items()
        self._meta_set("news_fetched_at", str(now))
        self._meta_set("news_query", qkey)
        if self.llm.offline:
            return self.news_items()
        queries: list[str] = []
        if city:
            queries.append(city)
        if country.lower() != city.lower():
            queries.append(country)
        if not queries:
            queries.append("Россия")
        items: list[dict[str, Any]] = []
        for q in queries:
            try:
                items = await news.fetch_google_news(q)
            except Exception:
                items = []
            if items:
                break
        if items:
            self._conn.execute("DELETE FROM news WHERE demo=1")
            for it in items:
                self._conn.execute(
                    "INSERT OR IGNORE INTO news"
                    "(guid, ts, fetched, title, link, source, summary, demo)"
                    " VALUES (?,?,?,?,?,?,?,0)",
                    (it["guid"], it.get("published") or now, now,
                     it["title"], it.get("link", ""),
                     it.get("source", ""), it.get("summary", "")))
            self._conn.commit()
        return self.news_items()

    async def city_news(self, refresh: bool = False) -> dict[str, Any]:
        """Ответ /api/city-news: лента + контекст места."""
        city, country = self._news_place()
        items = await self.refresh_city_news(force=refresh)
        return {"city": city, "country": country, "items": items,
                "fetched_at": float(self._meta_get("news_fetched_at")
                                    or 0),
                "ttl": NEWS_TTL}

    async def maybe_post_news(self) -> None:
        """Proactive: персонаж может сама поднять свежую новость.

        Только реальные (не демо) новости, один раз на заголовок,
        вероятность зависит от инициативы.
        """
        if self._asleep():
            return
        items = await self.refresh_city_news()
        fresh = [i for i in items if not i.get("demo")]
        if not fresh:
            return
        top = fresh[0]
        key = str(top.get("guid") or top["title"])
        if self._meta_get("news_posted") == key:
            return
        self._meta_set("news_posted", key)
        rng = random.Random(zlib.crc32(key.encode()))
        if rng.random() > 0.45 + self.adaptation.get("initiative") * 0.35:
            return
        city, _ = self._news_place()
        place = f" в {city}" if city else ""
        src = f" — {top['source']}" if top.get("source") else ""
        text = (f"Видела новость{place}: «{top['title']}»{src}. "
                "Могу рассказать подробнее, если интересно.")
        mid = self._add_message(
            "character",
            genderize(text, feminine=self._fem()),
            pending=True, kind="news", mood=self._mood_bucket())
        self._attach_news(mid, [top])

    @staticmethod
    def _news_payload(items: list[dict[str, Any]]) -> str:
        slim = [{"title": i.get("title", ""), "source": i.get("source", ""),
                 "link": i.get("link", ""),
                 "summary": i.get("summary", "")[:300]}
                for i in items[:8]]
        return json.dumps(slim, ensure_ascii=False)

    def _attach_news(self, message_id: int,
                     items: list[dict[str, Any]]) -> None:
        """Привязывает карточки новостей к сообщению в истории."""
        self._conn.execute(
            "UPDATE messages SET news=? WHERE id=?",
            (self._news_payload(items), message_id))
        self._conn.commit()

    def start_ticker(self) -> None:
        async def _loop() -> None:
            while True:
                await asyncio.sleep(self.tick_seconds)
                try:
                    self.catch_up()
                    await self.maybe_post_news()
                except Exception:
                    pass
        self._ticker = asyncio.create_task(_loop())

    def stop_ticker(self) -> None:
        if self._ticker:
            self._ticker.cancel()
            self._ticker = None

    def current_activity(self) -> dict[str, str]:
        return life.activity_at(time.time())

    # ------------------------------------------------------------------
    # Диалог
    # ------------------------------------------------------------------

    def _add_message(self, role: str, text: str, *,
                     ts: float | None = None,
                     pending: bool = False,
                     kind: str = "chat",
                     mood: str = "") -> int:
        cur = self._conn.execute(
            "INSERT INTO messages(ts, role, text, pending, kind, mood) "
            "VALUES (?,?,?,?,?,?)",
            (ts if ts is not None else time.time(), role, text,
             int(pending), kind, mood))
        self._conn.commit()
        return int(cur.lastrowid)

    def history(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, ts, role, text, pending, kind, mood, news "
            "FROM messages ORDER BY ts, id LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def pending_messages(self) -> list[dict[str, Any]]:
        """Непрочитанные сообщения персонажа; помечаются доставленными."""
        rows = self._conn.execute(
            "SELECT id, ts, role, text, kind, mood, news FROM messages "
            "WHERE pending=1 ORDER BY ts").fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            self._conn.execute(
                f"UPDATE messages SET pending=0 WHERE id IN "
                f"({','.join('?' * len(ids))})", ids)
            self._conn.commit()
        return [dict(r) for r in rows]

    def _msg_count(self) -> int:
        raw = self._meta_get("user_msg_count")
        return int(raw) if raw else 0

    async def estimate_sentiment(self, text: str) -> float:
        """Тональность: лексика всегда, плюс LLM-оценка при наличии ключа."""
        lex = lexical_sentiment(text)
        if self.llm.offline:
            return lex
        try:
            resp = await self.llm.chat([
                {"role": "system", "content":
                 "Оцени эмоциональную тональность сообщения одним числом "
                 "от -1.0 (очень негативно) до 1.0 (очень позитивно). "
                 "Ответь только числом."},
                {"role": "user", "content": text},
            ], temperature=0.0, max_tokens=8)
            val = float(re.search(r"-?\d+(?:[.,]\d+)?",
                                  resp.content).group(0).replace(",", "."))
            return max(-1.0, min(1.0, (lex + val) / 2.0))
        except Exception:
            return lex

    _FP_VERBS = (
        "работаю|живу|учусь|занимаюсь|делаю|иду|еду|сижу|играю|читаю|"
        "смотрю|слушаю|пишу|рисую|готовлю|гуляю|думаю|хочу|могу|собираюсь|"
        "планирую|решил|решила|начал|начала|закончил|закончила|устал|устала|"
        "проснулся|проснулась|встал|встала|лежу|стою|лечу|бегу|плыву|везу|"
        "несу|веду|люблю|обожаю|ненавижу|увлекаюсь|предпочитаю|ценю|"
        "мечтаю|надеюсь|боюсь|жду|знаю|помню|верю"
    )

    @classmethod
    def _cut_clause(cls, fragment: str) -> str:
        """Обрезает захваченный фрагмент на границе следующей клаузы.

        «кошек и работаю дизайнером» → «кошек»: глагол 1-го лица после
        «и» считаем началом новой клаузы.
        """
        cut = re.split(
            rf"\s+и\s+(?=(?:я\s+)?(?:{cls._FP_VERBS})\b|у\s+меня|ещё|еще)"
            r"|\s+(?=я\s|мне\s|мой\s|моя\s|мои\s|у\s+меня|а\s+ещё|а\s+еще)"
            r"|,",
            fragment, maxsplit=1)[0]
        return cut.strip(" ,;.")

    def _extract_facts(self, text: str) -> list[str]:
        """Простые факты о пользователе по паттернам."""
        facts: list[str] = []
        m = re.search(r"меня зовут\s+([А-Яа-яЁёA-Za-z]+)", text,
                      re.IGNORECASE)
        if m:
            facts.append(f"Пользователя зовут {m.group(1).capitalize()}")
        for pat, tpl in [
            # Глаголы 1-го лица однозначны и без «я»: «и живу в Казани».
            (r"(?:я\s+)?(?:люблю|обожаю|увлекаюсь)\s+([^.,;!?]+)",
             "Пользователь любит {}"),
            (r"мне нравится\s+([^.,;!?]+)", "Пользователю нравится {}"),
            (r"(?:я\s+)?(?:работаю|подрабатываю)\s+([^.,;!?]+)",
             "Пользователь работает {}"),
            (r"(?:я\s+)?(?:учусь|подрабатываю)\s+(?:в|на)\s+([^.,;!?]+)",
             "Пользователь учится {}"),
            (r"(?:я\s+)?(?:живу|переехал\w*)\s+в\s+([^.,;!?]+)",
             "Пользователь живёт в {}"),
            (r"(?:я\s+)?родом\s+из\s+([^.,;!?]+)",
             "Пользователь родом из {}"),
            (r"мой любимый\s+([^.,;!?]+)", "Любимое у пользователя: {}"),
            (r"моя любимая\s+([^.,;!?]+)", "Любимое у пользователя: {}"),
            (r"у меня есть\s+([^.,;!?]+)", "У пользователя есть {}"),
        ]:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                frag = self._cut_clause(m.group(1))[:80]
                if frag:
                    facts.append(tpl.format(frag))
        m = re.search(
            r"мо(?:его|ю|й)\s+(кота?|кошку|собаку|пса|пёс|хомяка|попугая|"
            r"крысу|черепаху|ёжика|ежа|кролика)\s+зовут\s+"
            r"([А-Яа-яЁёA-Za-z]+)", text, re.IGNORECASE)
        if m:
            facts.append(f"У пользователя есть {m.group(1).lower()} "
                         f"{m.group(2)}")
            facts.append(f"Питомца пользователя зовут {m.group(2)}")
        m = re.search(r"мне\s+(\d{1,3})\s*(?:лет|года?)\b", text,
                      re.IGNORECASE)
        if m:
            facts.append(f"Пользователю {m.group(1)} лет")
        m = re.search(
            r"(?:у меня|у нас)\s+(завтра|послезавтра|скоро|на этой неделе|"
            r"на днях|в выходные)\s+([^.,;!?]{3,60})", text, re.IGNORECASE)
        if m:
            frag = self._cut_clause(m.group(2))[:60]
            if frag:
                facts.append(
                    f"У пользователя {m.group(1).lower()} {frag}")
        return facts

    def _fem(self) -> bool:
        """Пол персоны для согласования реплик по роду."""
        return is_female_name(self.persona.name)

    def _adapt_from_message(self, text: str, sentiment: float) -> None:
        """Сигналы адаптации по сообщению пользователя."""
        ad = self.adaptation
        delta = 0.015 + (0.02 if sentiment > 0.3 else
                         (-0.01 if sentiment < -0.5 else 0.0))
        old_rel = ad.get("relationship_level")
        new_rel = ad.adjust("relationship_level", delta,
                            signal="сообщение пользователя"
                            + (" (позитивное)" if sentiment > 0.3 else
                               " (негативное)" if sentiment < -0.5 else ""))
        self._check_milestones(old_rel, new_rel)
        if abs(sentiment) >= 0.5:
            ad.adjust("emotional_reactivity", 0.02,
                      signal="эмоционально окрашенное сообщение")
        else:
            ad.adjust("emotional_reactivity", -0.005,
                      signal="спокойное сообщение")
        if len(text) > 200:
            ad.adjust("verbosity", 0.02, signal="длинное сообщение")
        elif len(text) < 30:
            ad.adjust("verbosity", -0.02, signal="короткое сообщение")

    def _relationship_label(self) -> str:
        r = self.adaptation.get("relationship_level")
        if r < 0.25:
            return "мы только знакомимся"
        if r < 0.5:
            return "мы приятельски общаемся"
        if r < 0.75:
            return "мы уже хорошо знаем друг друга"
        return "мы близкие друзья"

    # ------------------------------------------------------------------
    # Вехи отношений
    # ------------------------------------------------------------------

    def milestones(self) -> list[dict[str, Any]]:
        raw = self._meta_get("milestones")
        return json.loads(raw) if raw else []

    def _check_milestones(self, old: float, new: float) -> None:
        """Пересечение порога relationship_level → сообщение-признание."""
        achieved = {m["threshold"] for m in self.milestones()}
        for threshold, text in sorted(MILESTONES.items()):
            # Начальное значение может совпадать с порогом (0.2) —
            # «пересечение» засчитываем и от самого порога.
            if old <= threshold <= new and new > old \
                    and threshold not in achieved:
                done = self.milestones() + [
                    {"threshold": threshold, "ts": time.time(),
                     "text": text}]
                self._meta_set("milestones",
                               json.dumps(done, ensure_ascii=False))
                self._add_message(
                    "character",
                    genderize(text, feminine=self._fem()),
                    pending=True, kind="milestone")

    # ------------------------------------------------------------------
    # Карточка пользователя (distilled-профиль)
    # ------------------------------------------------------------------

    _CARD_EMPTY = {"name": "", "city": "", "job": "",
                   "likes": [], "facts": [], "notes": "", "locked": {}}

    def user_card(self) -> dict[str, Any]:
        raw = self._meta_get("user_card")
        card = json.loads(raw) if raw else {}
        merged = {**self._CARD_EMPTY, **card}
        merged["locked"] = {**card.get("locked", {})}
        return merged

    def save_user_card(self, card: dict[str, Any], *,
                       manual: bool = False) -> dict[str, Any]:
        cur = self.user_card()
        for key in ("name", "city", "job", "notes"):
            if key in card and card[key] is not None:
                cur[key] = str(card[key])[:200]
        for key in ("likes", "facts"):
            if key in card and isinstance(card[key], list):
                cur[key] = [str(v)[:120] for v in card[key]][:30]
        if manual:
            cur["locked"] = {k: True for k in
                             ("name", "city", "job", "likes",
                              "facts", "notes")
                             if cur.get(k)}
        self._meta_set("user_card", json.dumps(cur, ensure_ascii=False))
        return {k: v for k, v in cur.items() if k != "locked"}

    def _card_update_from_facts(self, facts: list[str]) -> None:
        """Авто-наполнение карточки из извлечённых фактов.

        Ручные правки (locked) не перезаписываются; скалярные поля
        заполняются только если пусты, списки — с дедупликацией.
        """
        if not facts:
            return
        card = self.user_card()
        locked = card.get("locked", {})
        touched = False
        for f in facts:
            m = re.search(r"зовут\s+(\S+)", f)
            if m and not card["name"] and not locked.get("name"):
                card["name"] = m.group(1)
                touched = True
                continue
            m = re.search(r"(?:любит|нравится)\s+(.+?)\.?$", f) or \
                re.search(r"Любимое у пользователя:\s*(.+?)\.?$", f)
            if m and not locked.get("likes"):
                item = m.group(1).strip()
                if item and item not in card["likes"]:
                    card["likes"].append(item)
                    touched = True
                continue
            m = re.search(r"работает\s+(.+?)\.?$", f)
            if m and not card["job"] and not locked.get("job"):
                card["job"] = m.group(1).strip()
                touched = True
                continue
            m = re.search(r"живёт\s+в\s+(.+?)\.?$", f)
            if m and not card["city"] and not locked.get("city"):
                card["city"] = m.group(1).strip()
                touched = True
                continue
            if not locked.get("facts") and f not in card["facts"]:
                card["facts"].append(f)
                card["facts"] = card["facts"][-30:]
                touched = True
        if touched:
            self._meta_set("user_card",
                           json.dumps(card, ensure_ascii=False))

    def _card_prompt_lines(self) -> list[str]:
        """Карточка в формате строк памяти — офлайн-движок их парсит."""
        c = self.user_card()
        lines = []
        if c.get("name"):
            lines.append(f"- Пользователя зовут {c['name']}")
        if c.get("city"):
            lines.append(f"- Пользователь живёт в {c['city']}")
        if c.get("job"):
            lines.append(f"- Пользователь работает {c['job']}")
        lines += [f"- Пользователь любит {x}" for x in c["likes"][:6]]
        lines += [f"- {x}" for x in c["facts"][:6]]
        if c.get("notes"):
            lines.append(f"- {c['notes']}")
        return lines

    def _profile_prompt_lines(self) -> str:
        """Любимые темы профиля в формате, который парсит офлайн-движок."""
        topics = profile.effective_topics(self._profile)[:3]
        if not topics:
            return ""
        return "\n".join(
            f"- Любимая тема собеседника: {t}" for t in topics)

    def _mood_bucket(self) -> str:
        """Короткая метка настроения для бабла: pos / neg / calm."""
        v = self.emotion.valence
        return "pos" if v > 0.35 else ("neg" if v < -0.25 else "calm")

    def _mood_style(self) -> str:
        """Директива стиля речи по текущей валентности."""
        v = self.emotion.valence
        if v < -0.3:
            return ("Твоё настроение сейчас приглушённое: пиши коротко "
                    "и суховато, без эмодзи и восклицаний.")
        if v > 0.45:
            return ("Ты сейчас на подъёме: пиши тепло и эмоционально, "
                    "восклицания и эмодзи уместны, чуть длиннее обычного.")
        return "Пиши ровно и естественно."

    def build_system_prompt(self, memories: list[MemoryRecord]) -> str:
        p, e = self.persona, self.emotion
        activity = self.current_activity()
        verbosity = self.adaptation.get("verbosity")
        place = self.persona.place()
        place_line = (f"Место жительства: {place}.\n" if place else "")
        friends = self.persona.friends
        friends_line = ""
        if friends:
            fl = "; ".join(
                f"{f['name']} ({f.get('role') or 'друг'}, "
                f"{f.get('relation') or 'приятель'})"
                for f in friends)
            friends_line = f"Друзья: {fl}. Упоминай их естественно.\n"
        length_hint = ("отвечай развёрнуто, 3-5 предложений"
                       if verbosity > 0.65 else
                       "отвечай кратко, 1-2 предложения"
                       if verbosity < 0.35 else
                       "отвечай в меру, 2-3 предложения")
        # Выученный стиль собеседника тоже влияет на длину ответа.
        brevity = self.adaptation.get("style:brevity")
        if brevity > 0.7 and "кратко" not in length_hint:
            length_hint = "отвечай кратко, 1-2 предложения"
        elif brevity < 0.3 and "развёрнуто" not in length_hint:
            length_hint = "отвечай развёрнуто, 3-5 предложений"
        mem_lines = "\n".join(f"- {m.text}" for m in memories) or "- пока пусто"
        card_lines = "\n".join(self._card_prompt_lines())
        if card_lines:
            mem_lines = card_lines + "\n" + mem_lines
        prof_lines = self._profile_prompt_lines()
        if prof_lines:
            mem_lines = prof_lines + "\n" + mem_lines
        style_dirs = profile.style_directives(self._profile)
        style_block = ("\nСтиль общения (накопленный профиль):\n"
                       + "\n".join(f"- {d}" for d in style_dirs) + "\n"
                       if style_dirs else "")
        news_items = self.news_items(5)
        news_block = ""
        if news_items:
            nl = "\n".join(
                f"- «{n['title']}» — {n.get('source') or 'источник'}"
                for n in news_items)
            news_block = (
                f"Свежие новости{(' ' + place) if place else ''} "
                f"(лента города):\n{nl}\n"
                "Можешь обсуждать их в своём стиле, комментировать "
                "эмоционально и называть источник.\n")
        return (
            f"Ты — живой персонаж-собеседник, не ассистент.\n"
            f"Имя: {p.name}\n"
            f"{place_line}{friends_line}"
            f"Биография: {p.bio}\n"
            f"Характер: {p.style_instructions()}.\n"
            f"Стиль речи: {p.speech_style}.\n"
            f"Настроение: {e.describe()} "
            f"(валентность {e.valence:.2f}, возбуждение {e.arousal:.2f})\n"
            f"Стиль сейчас: {self._mood_style()}\n"
            f"Сейчас я: {activity['self']}.\n"
            f"Отношения с собеседником: {self._relationship_label()} "
            f"(уровень {self.adaptation.get('relationship_level'):.2f}).\n"
            f"{style_block}"
            f"{news_block}"
            f"Воспоминания о собеседнике и прошлых разговорах:\n{mem_lines}\n"
            f"Правила: отвечай по-русски, живо, как человек в мессенджере; "
            f"{length_hint}; учитывай настроение и занятие; можешь "
            f"упоминать свою жизнь и воспоминания."
        )

    async def _prepare_turn(self, text: str) -> tuple[float, list[dict]]:
        """Общая «пред-работа» хода: жизнь, эмоции, факты, промпт."""
        self.catch_up()
        await self.refresh_city_news()
        self._meta_set("last_user_ts", str(time.time()))
        sentiment = await self.estimate_sentiment(text)
        reactivity = self.adaptation.get("emotional_reactivity")
        self.emotion.apply(sentiment * 0.4 * reactivity,
                           abs(sentiment) * 0.25 * reactivity)
        facts = self._extract_facts(text)
        for fact in facts:
            self.memory.add(fact, type="fact", importance=9)
        self._card_update_from_facts(facts)
        importance = 4 + int(abs(sentiment) * 3)
        self.memory.add(f"Пользователь: {text}", type="dialog",
                        importance=importance)
        self._profile_learn(text)

        memories = self.memory.retrieve(text, k=_MEMORY_TOP_K)
        system = self.build_system_prompt(memories)
        tail = self.history(limit=_HISTORY_TAIL)
        messages = [{"role": "system", "content": system}]
        for m in tail[-_HISTORY_TAIL:]:
            role = "assistant" if m["role"] == "character" else "user"
            messages.append({"role": role, "content": m["text"]})
        messages.append({"role": "user", "content": text})
        return sentiment, messages

    async def _finish_turn(self, text: str, sentiment: float,
                           reply: str, offline: bool,
                           *, kind: str = "chat",
                           bubbles: list[str] | None = None,
                           news_items: list[dict[str, Any]] | None = None,
                           ) -> dict[str, Any]:
        """Запись хода, сигналы адаптации, периодическая рефлексия."""
        self._add_message("user", text)
        mood = self._mood_bucket()
        bubbles = bubbles if bubbles is not None else [reply]
        last_mid = None
        for b in bubbles:
            last_mid = self._add_message("character", b, kind=kind,
                                         mood=mood)
        if news_items and last_mid is not None:
            self._attach_news(last_mid, news_items)
        self.memory.add(f"Я ответила: {reply[:150]}", type="dialog",
                        importance=3)
        self._adapt_from_message(text, sentiment)
        count = self._msg_count() + 1
        self._meta_set("user_msg_count", str(count))
        self._save_emotion()
        reflection = None
        if count % _REFLECT_EVERY == 0:
            rec = await self.memory.reflect(self.llm)
            reflection = rec.text if rec else None
        return {"reply": reply, "bubbles": bubbles, "mood": mood,
                "offline": offline,
                "sentiment": round(sentiment, 3),
                "emotion": self.emotion.to_dict(),
                "reflection": reflection,
                "news": [
                    {"title": i.get("title", ""),
                     "source": i.get("source", ""),
                     "link": i.get("link", ""),
                     "summary": i.get("summary", "")[:300]}
                    for i in (news_items or [])[:8]]}

    def _enqueue_night(self, text: str) -> None:
        raw = self._meta_get("night_queue")
        queue: list[str] = json.loads(raw) if raw else []
        queue.append(text)
        self._meta_set("night_queue",
                       json.dumps(queue[-20:], ensure_ascii=False))

    async def _sleepy_reply(self, text: str) -> dict[str, Any]:
        """Ночью персонаж спит: сонная однострочная реакция вместо ответа."""
        sentiment, _ = await self._prepare_turn(text)
        salt = f"{text}|{self._msg_count()}"
        reply = genderize(
            _SLEEPY_LINES[zlib.crc32(salt.encode())
                          % len(_SLEEPY_LINES)],
            feminine=self._fem())
        out = await self._finish_turn(text, sentiment, reply,
                                      self.llm.offline, kind="sleepy")
        self._enqueue_night(text)
        return out

    def _llm_failure_reply(self, text: str) -> str:
        """Ответ при сбое внешнего LLM: переписка не теряется,
        персонаж вежливо сообщает о связи."""
        return genderize(
            "Ой, связь с моей «головой» сейчас барахлит — "
            "но я запомнила, что ты написал, и отвечу, "
            "как только восстановлюсь. Повтори, если срочно.",
            feminine=self._fem())

    async def handle_message(self, text: str) -> dict[str, Any]:
        """Полный цикл ответа на сообщение пользователя."""
        if self._asleep():
            return await self._sleepy_reply(text)
        sentiment, messages = await self._prepare_turn(text)
        try:
            resp = await self.llm.chat(messages, temperature=0.8,
                                       max_tokens=400)
            reply = resp.content.strip()
            offline = resp.offline
        except Exception:
            reply = self._llm_failure_reply(text)
            offline = True
        news_hit = bool(_NEWS_INTENT_RE.search(text))
        news_items = self.news_items(8) if news_hit else None
        return await self._finish_turn(text, sentiment, reply, offline,
                                       bubbles=split_bubbles(reply),
                                       news_items=news_items)

    async def stream_reply(self, text: str) -> AsyncIterator[dict[str, Any]]:
        """Вариант handle_message со стримингом: ответ приходит баблами
        (2–4 штуки) с паузами «печатает» между ними."""
        if self._asleep():
            done = await self._sleepy_reply(text)
            yield {"type": "delta", "text": done["reply"]}
            yield {"type": "bubble", "index": 0, "text": done["reply"]}
            yield {"type": "done", **done}
            return
        sentiment, messages = await self._prepare_turn(text)
        parts: list[str] = []
        llm_failed = False
        try:
            async for delta in self.llm.chat_stream(
                    messages, temperature=0.8, max_tokens=400):
                parts.append(delta)
                yield {"type": "delta", "text": delta}
        except Exception:
            llm_failed = True
            tail = self._llm_failure_reply(text)
            parts.append(tail)
            yield {"type": "delta", "text": tail}
        reply = "".join(parts).strip()
        bubbles = split_bubbles(reply)
        news_hit = bool(_NEWS_INTENT_RE.search(text))
        news_items = self.news_items(8) if news_hit else None
        done = await self._finish_turn(text, sentiment, reply,
                                       self.llm.offline or llm_failed,
                                       bubbles=bubbles,
                                       news_items=news_items)
        for i, bubble in enumerate(bubbles):
            if i > 0:
                delay = bubble_delay(bubble)
                yield {"type": "typing", "ms": int(delay * 1000)}
                await asyncio.sleep(delay)
            yield {"type": "bubble", "index": i, "text": bubble}
        yield {"type": "done", **done}

    # ------------------------------------------------------------------
    # Галерея персонажей
    # ------------------------------------------------------------------

    def apply_preset(self, preset_id: str, *,
                     keep_memory: bool = False) -> PersonaCard:
        """Смена персонажа из галереи; память по выбору чистится."""
        card = presets.persona_for(preset_id)
        if card is None:
            raise ValueError(f"неизвестный пресет: {preset_id}")
        if not keep_memory:
            self.memory.clear()
            self._conn.execute("DELETE FROM messages")
            self._conn.execute("DELETE FROM diary")
            self._conn.execute("DELETE FROM news")
            self._conn.commit()
            for key in ("user_card", "milestones", "night_queue",
                        "last_user_ts", "last_followup_ts"):
                self._meta_set(key, "")
        self.save_persona(card)
        activity = self.current_activity()["self"]
        self._add_message(
            "character",
            genderize(
                f"Привет! Я {card.name}. Сейчас {activity} — "
                "расскажи о себе, буду рада познакомиться.",
                feminine=is_female_name(card.name)),
            pending=True)
        return card

    # ------------------------------------------------------------------
    # Экспорт / импорт состояния
    # ------------------------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        """Полное состояние приложения одним JSON-совместимым словарём."""
        return {
            "version": 1,
            "app": "companion",
            "exported_at": time.time(),
            "persona": self.persona.to_dict(),
            "emotion": self.emotion.to_dict(),
            "user_card": self.user_card(),
            "user_profile": self._profile,
            "memory": [
                {"text": r.text, "type": r.type, "ts": r.ts,
                 "importance": r.importance, "pinned": r.pinned}
                for r in self.memory.all(limit=10000)],
            "adaptation": {
                "initial": self.adaptation.initial(),
                "current": self.adaptation.get_all(),
                "journal": [
                    {"ts": e.ts, "name": e.name, "old_value": e.old_value,
                     "new_value": e.new_value, "signal": e.signal}
                    for e in self.adaptation.journal(limit=5000)],
            },
            "messages": self.history(limit=10000),
            "diary": self.diary(limit=10000),
            "milestones": self.milestones(),
        }

    def import_state(self, data: dict[str, Any]) -> dict[str, int]:
        """Восстановление состояния из export_state() с валидацией."""
        if not isinstance(data, dict):
            raise ValueError("ожидается JSON-объект")
        if data.get("version") != 1:
            raise ValueError("неподдерживаемая версия экспорта")
        for key, typ in (("memory", list), ("messages", list),
                         ("diary", list), ("persona", dict),
                         ("adaptation", dict), ("user_profile", dict)):
            if key in data and not isinstance(data[key], typ):
                raise ValueError(f"поле «{key}» имеет неверный тип")
        self.reset()
        if isinstance(data.get("persona"), dict):
            self.save_persona(PersonaCard.from_dict(data["persona"]))
        if isinstance(data.get("emotion"), dict):
            self.emotion = EmotionalState.from_dict(
                data["emotion"], self.persona.baseline_valence,
                self.persona.baseline_arousal)
            self._save_emotion()
        counts: dict[str, int] = {}
        if isinstance(data.get("user_card"), dict):
            self._meta_set("user_card", json.dumps(
                {**self._CARD_EMPTY, **data["user_card"]},
                ensure_ascii=False))
        if isinstance(data.get("user_profile"), dict):
            self._profile = profile.normalize_profile(data["user_profile"])
            self.save_profile()
            counts["profile"] = 1
        for rec in data.get("memory", []):
            if not isinstance(rec, dict) or not isinstance(
                    rec.get("text"), str):
                continue
            rid = self.memory.add(
                rec["text"], type=str(rec.get("type", "observation")),
                importance=int(rec.get("importance", 5)),
                ts=float(rec.get("ts", time.time())))
            if rec.get("pinned"):
                self.memory.pin(rid, True)
            counts["memory"] = counts.get("memory", 0) + 1
        for m in data.get("messages", []):
            if not isinstance(m, dict) or not isinstance(
                    m.get("text"), str):
                continue
            self._conn.execute(
                "INSERT INTO messages(ts, role, text, pending, kind, mood, "
                "news) VALUES (?,?,?,?,?,?,?)",
                (float(m.get("ts", time.time())),
                 str(m.get("role", "character")),
                 m["text"], int(bool(m.get("pending"))),
                 str(m.get("kind", "chat")), str(m.get("mood", "")),
                 str(m.get("news", "") or "")))
            counts["messages"] = counts.get("messages", 0) + 1
        self._conn.commit()
        for d in data.get("diary", []):
            if not isinstance(d, dict) or not isinstance(
                    d.get("text"), str):
                continue
            self._conn.execute(
                "INSERT INTO diary(day, ts, text) VALUES (?,?,?)",
                (str(d.get("day", "")), float(d.get("ts", time.time())),
                 d["text"]))
            counts["diary"] = counts.get("diary", 0) + 1
        self._conn.commit()
        ad = data.get("adaptation") or {}
        if isinstance(ad.get("initial"), dict) and ad["initial"]:
            self._conn.execute(
                "INSERT INTO adaptation_meta(key, value) VALUES "
                "('defaults', ?) ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value",
                (json.dumps(ad["initial"]),))
            self._conn.commit()
        for name, val in (ad.get("current") or {}).items():
            self.adaptation.set(str(name), float(val),
                                signal="импорт состояния", log=False)
        for e in (ad.get("journal") or []):
            self._conn.execute(
                "INSERT INTO adaptation_log(ts, name, old_value, "
                "new_value, signal) VALUES (?,?,?,?,?)",
                (float(e.get("ts", time.time())), str(e.get("name", "")),
                 e.get("old_value"), float(e.get("new_value", 0.0)),
                 str(e.get("signal", "импорт"))))
        self._conn.commit()
        if isinstance(data.get("milestones"), list):
            self._meta_set("milestones",
                           json.dumps(data["milestones"],
                                      ensure_ascii=False))
        return counts

    # ------------------------------------------------------------------
    # Сброс
    # ------------------------------------------------------------------

    def reset(self) -> None:
        """Полный сброс состояния приложения."""
        self.memory.clear()
        self.adaptation.reset(signal="полный сброс")
        self._conn.execute("DELETE FROM messages")
        self._conn.execute("DELETE FROM meta")
        self._conn.execute("DELETE FROM diary")
        self._conn.execute("DELETE FROM news")
        self._conn.commit()
        self.persona = PersonaCard()
        self.save_persona(self.persona)
        self.emotion = EmotionalState(
            baseline_valence=self.persona.baseline_valence,
            baseline_arousal=self.persona.baseline_arousal)
        self._save_emotion()
        self._meta_set("last_slot",
                       str(time.time() // life.HOUR * life.HOUR))
        # сегодняшняя история/новость о друге не «воскресают» после сброса
        self._meta_set("story_day",
                       time.strftime("%Y-%m-%d", time.localtime()))
        self._meta_set("user_msg_count", "0")
        self._profile = profile.empty_profile()
        # после сброса демо-контент не воскресает при следующем старте
        self._meta_set("demo_seed", "0")
