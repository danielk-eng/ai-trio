"""Движок «Живого собеседника»: склеивает ядро (LLM, память, адаптация,
персона) с фоновой жизнью персонажа и хранением диалога в SQLite."""

from __future__ import annotations

import asyncio
import json
import random
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, AsyncIterator

from core.adaptation import AdaptationStore
from core.llm import LLMClient, LLMSettings
from core.memory import MemoryRecord, MemoryStream
from core.persona import EmotionalState, PersonaCard
from core.text import lexical_sentiment

from . import life

DATA_DIR = Path(__file__).parent / "data"

# Параметры адаптации: начальные значения и допустимые границы.
ADAPTATION_DEFAULTS: dict[str, float] = {
    "relationship_level": 0.2,      # уровень отношений с пользователем
    "emotional_reactivity": 1.0,    # сила эмоциональной реакции на сообщения
    "verbosity": 0.5,               # развёрнутость ответов
    "initiative": 0.4,              # склонность писать первым
}
ADAPTATION_BOUNDS: dict[str, tuple[float, float]] = {
    "relationship_level": (0.0, 1.0),
    "emotional_reactivity": (0.5, 1.8),
    "verbosity": (0.1, 1.0),
    "initiative": (0.0, 1.0),
}

_REFLECT_EVERY = 8      # рефлексия раз в K сообщений пользователя
_HISTORY_TAIL = 12      # сколько последних реплик идёт в контекст
_MEMORY_TOP_K = 5       # сколько воспоминаний подмешивается в промпт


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
    pending INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class CompanionEngine:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        llm: LLMClient | None = None,
        tick_seconds: float = 60.0,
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
        self.tick_seconds = tick_seconds
        self._ticker: asyncio.Task | None = None
        self.persona = self._load_persona()
        self.emotion = self._load_emotion()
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
                f"[жизнь] {ev.text} (занятие: {ev.activity})",
                type="life", importance=4, ts=ev.ts,
            )
            rng = random.Random(int(ev.ts) ^ 0x5F3759DF)
            wants_message = abs(ev.d_valence) >= 0.2 or \
                rng.random() < initiative * 0.4
            # Пишем первым только про свежие события (последние 2 слота)
            if wants_message and ev.ts > now - 2 * life.HOUR:
                self._add_message("character",
                                  life.proactive_text(ev, self.persona.name),
                                  ts=ev.ts, pending=True)
        self.emotion.decay(now)
        self._save_emotion()
        self._meta_set("last_slot", str(cur_slot))
        return events[-12:]

    def start_ticker(self) -> None:
        async def _loop() -> None:
            while True:
                await asyncio.sleep(self.tick_seconds)
                try:
                    self.catch_up()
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
                     pending: bool = False) -> int:
        cur = self._conn.execute(
            "INSERT INTO messages(ts, role, text, pending) VALUES (?,?,?,?)",
            (ts if ts is not None else time.time(), role, text,
             int(pending)))
        self._conn.commit()
        return int(cur.lastrowid)

    def history(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, ts, role, text, pending FROM messages "
            "ORDER BY ts, id LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def pending_messages(self) -> list[dict[str, Any]]:
        """Непрочитанные сообщения персонажа; помечаются доставленными."""
        rows = self._conn.execute(
            "SELECT id, ts, role, text FROM messages WHERE pending=1 "
            "ORDER BY ts").fetchall()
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
            rf"\s+и\s+(?=(?:я\s+)?(?:{cls._FP_VERBS})\b)"
            r"|\s+(?=я\s|мне\s|мой\s|моя\s|мои\s)|,",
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
            (r"я люблю\s+([^.,;!?]+)", "Пользователь любит {}"),
            (r"мне нравится\s+([^.,;!?]+)", "Пользователю нравится {}"),
            (r"я работаю\s+([^.,;!?]+)", "Пользователь работает {}"),
            (r"я живу в\s+([^.,;!?]+)", "Пользователь живёт в {}"),
            (r"мой любимый\s+([^.,;!?]+)", "Любимое у пользователя: {}"),
        ]:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                frag = self._cut_clause(m.group(1))[:80]
                if frag:
                    facts.append(tpl.format(frag))
        return facts

    def _adapt_from_message(self, text: str, sentiment: float) -> None:
        """Сигналы адаптации по сообщению пользователя."""
        ad = self.adaptation
        delta = 0.015 + (0.02 if sentiment > 0.3 else
                         (-0.01 if sentiment < -0.5 else 0.0))
        ad.adjust("relationship_level", delta,
                  signal="сообщение пользователя"
                  + (" (позитивное)" if sentiment > 0.3 else
                     " (негативное)" if sentiment < -0.5 else ""))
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

    def build_system_prompt(self, memories: list[MemoryRecord]) -> str:
        p, e = self.persona, self.emotion
        activity = self.current_activity()
        verbosity = self.adaptation.get("verbosity")
        length_hint = ("отвечай развёрнуто, 3-5 предложений"
                       if verbosity > 0.65 else
                       "отвечай кратко, 1-2 предложения"
                       if verbosity < 0.35 else
                       "отвечай в меру, 2-3 предложения")
        mem_lines = "\n".join(f"- {m.text}" for m in memories) or "- пока пусто"
        return (
            f"Ты — живой персонаж-собеседник, не ассистент.\n"
            f"Имя: {p.name}\n"
            f"Биография: {p.bio}\n"
            f"Характер: {p.style_instructions()}.\n"
            f"Стиль речи: {p.speech_style}.\n"
            f"Настроение: {e.describe()} "
            f"(валентность {e.valence:.2f}, возбуждение {e.arousal:.2f})\n"
            f"Сейчас я: {activity['self']}.\n"
            f"Отношения с собеседником: {self._relationship_label()} "
            f"(уровень {self.adaptation.get('relationship_level'):.2f}).\n"
            f"Воспоминания о собеседнике и прошлых разговорах:\n{mem_lines}\n"
            f"Правила: отвечай по-русски, живо, как человек в мессенджере; "
            f"{length_hint}; учитывай настроение и занятие; можешь "
            f"упоминать свою жизнь и воспоминания."
        )

    async def _prepare_turn(self, text: str) -> tuple[float, list[dict]]:
        """Общая «пред-работа» хода: жизнь, эмоции, факты, промпт."""
        self.catch_up()
        sentiment = await self.estimate_sentiment(text)
        reactivity = self.adaptation.get("emotional_reactivity")
        self.emotion.apply(sentiment * 0.4 * reactivity,
                           abs(sentiment) * 0.25 * reactivity)
        for fact in self._extract_facts(text):
            self.memory.add(fact, type="fact", importance=9)
        importance = 4 + int(abs(sentiment) * 3)
        self.memory.add(f"Пользователь: {text}", type="dialog",
                        importance=importance)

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
                           reply: str, offline: bool) -> dict[str, Any]:
        """Запись хода, сигналы адаптации, периодическая рефлексия."""
        self._add_message("user", text)
        self._add_message("character", reply)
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
        return {"reply": reply, "offline": offline,
                "sentiment": round(sentiment, 3),
                "emotion": self.emotion.to_dict(),
                "reflection": reflection}

    async def handle_message(self, text: str) -> dict[str, Any]:
        """Полный цикл ответа на сообщение пользователя."""
        sentiment, messages = await self._prepare_turn(text)
        resp = await self.llm.chat(messages, temperature=0.8,
                                   max_tokens=400)
        return await self._finish_turn(text, sentiment,
                                       resp.content.strip(), resp.offline)

    async def stream_reply(self, text: str) -> AsyncIterator[dict[str, Any]]:
        """Вариант handle_message со стримингом дельт для SSE."""
        sentiment, messages = await self._prepare_turn(text)
        parts: list[str] = []
        async for delta in self.llm.chat_stream(messages, temperature=0.8,
                                                max_tokens=400):
            parts.append(delta)
            yield {"type": "delta", "text": delta}
        reply = "".join(parts).strip()
        done = await self._finish_turn(text, sentiment, reply,
                                       self.llm.offline)
        yield {"type": "done", **done}

    # ------------------------------------------------------------------
    # Сброс
    # ------------------------------------------------------------------

    def reset(self) -> None:
        """Полный сброс состояния приложения."""
        self.memory.clear()
        self.adaptation.reset(signal="полный сброс")
        self._conn.execute("DELETE FROM messages")
        self._conn.execute("DELETE FROM meta")
        self._conn.commit()
        self.persona = PersonaCard()
        self.save_persona(self.persona)
        self.emotion = EmotionalState(
            baseline_valence=self.persona.baseline_valence,
            baseline_arousal=self.persona.baseline_arousal)
        self._save_emotion()
        self._meta_set("last_slot",
                       str(time.time() // life.HOUR * life.HOUR))
        self._meta_set("user_msg_count", "0")
        # после сброса демо-контент не воскресает при следующем старте
        self._meta_set("demo_seed", "0")
