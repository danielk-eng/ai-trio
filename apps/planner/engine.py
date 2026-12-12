"""Движок «Личного календаря и новостей»: лента с бандитом LinUCB,
календарь с повторяющимися событиями, трекер привычек.

Ядро: core.bandit.LinUCB (ранжирование новостей), core.adaptation
(веса + журнал сигналов), core.memory (заметки о действиях
пользователя), core.llm (резюме новостей, NLU календаря).
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from core.adaptation import AdaptationStore
from core.bandit import LinUCB
from core.llm import LLMClient, LLMSettings
from core.memory import MemoryStream

from . import calparse, entertainment, feeds, profile as user_profile
from .config import (ARTICLE_FEED_SIZE, ARTICLE_MAX, FEED_INTERVAL_MIN,
                     FEED_TIMEOUT_SEC, RSS_SOURCES)
from .habits import DOW_NAMES, HabitTracker
from .topics import ALL_TOPICS, detect_topic

DATA_DIR = Path(__file__).parent / "data"

# Признаки контекста статьи для LinUCB.
# "source:custom" — one-hot для пользовательских RSS (имена не известны
# заранее), "fav" — статья содержит любимое слово.
BANDIT_FEATURES = (
    ["bias", "freshness", "length", "fav", "source:custom"]
    + [f"source:{s['name']}" for s in RSS_SOURCES]
    + [f"topic:{t}" for t in ALL_TOPICS]
)
FEATURE_LABELS = {"bias": "общий интерес", "freshness": "свежесть",
                  "length": "размер заметки",
                  "fav": "любимое слово",
                  "source:custom": "пользовательский источник"}
for s in RSS_SOURCES:
    FEATURE_LABELS[f"source:{s['name']}"] = f"источник «{s['name']}»"
for t in ALL_TOPICS:
    FEATURE_LABELS[f"topic:{t}"] = f"тема «{t}»"

# Параметры адаптации: веса бандита зеркалятся сюда (начальные = 0),
# плюс норма θ, порог подсказки по привычкам и суммарный XP привычек.
ADAPTATION_DEFAULTS: dict[str, float] = {
    **{f"bandit:{f}": 0.0 for f in BANDIT_FEATURES},
    "bandit_theta_norm": 0.0,
    "habit_remind_threshold": 0.55,
    "habit_xp_total": 0.0,
}
ADAPTATION_BOUNDS: dict[str, tuple[float, float]] = {
    **{f"bandit:{f}": (-50.0, 50.0) for f in BANDIT_FEATURES},
    "bandit_theta_norm": (0.0, 1e6),
    "habit_remind_threshold": (0.0, 1.0),
    "habit_xp_total": (0.0, 1e9),
}

REWARDS = {"like": 1.0, "read": 0.5, "dislike": -0.6, "hide": -1.0}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guid TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT,
    summary TEXT,
    topic TEXT NOT NULL,
    published REAL NOT NULL,
    fetched_at REAL NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0,
    saved INTEGER NOT NULL DEFAULT 0,
    feedback TEXT
);
CREATE TABLE IF NOT EXISTS feed_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT UNIQUE NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    builtin INTEGER NOT NULL DEFAULT 0,
    created_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL,
    kind TEXT NOT NULL,
    UNIQUE(word, kind)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL,
    repeat_weekdays TEXT,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fun (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    payload TEXT NOT NULL,
    ts REAL NOT NULL
);
"""


class PlannerEngine:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        llm: LLMClient | None = None,
        feed_interval_min: float = FEED_INTERVAL_MIN,
        sources: list[dict[str, str]] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        db = str(self.data_dir / "planner.db")
        self.llm = llm or LLMClient(LLMSettings.from_env())
        self.memory = MemoryStream(db)
        self.adaptation = AdaptationStore(db, ADAPTATION_DEFAULTS,
                                        ADAPTATION_BOUNDS)
        self._conn = sqlite3.connect(db, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self.sources = sources or RSS_SOURCES
        self.feed_interval = feed_interval_min * 60
        self.bandit = LinUCB(BANDIT_FEATURES, alpha=0.4)
        self.habits = HabitTracker(self._conn)
        self._seed_feed_sources()
        raw = self._meta_get("bandit")
        if raw:
            self.bandit.load_state(json.loads(raw))
        self._seed_demo()

    def _migrate(self) -> None:
        """Лёгкие миграции для БД, созданных до новых колонок."""
        cols = {r["name"] for r in
                self._conn.execute("PRAGMA table_info(articles)")}
        if "saved" not in cols:
            self._conn.execute(
                "ALTER TABLE articles "
                "ADD COLUMN saved INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()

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
    # Экспорт/импорт состояния (как в companion: весь слепок в JSON)
    # ------------------------------------------------------------------

    _STATE_TABLES = (
        "articles", "feed_sources", "keywords", "events",
        "habits", "habit_marks", "meta", "memory", "fun",
        "adaptation_params", "adaptation_meta", "adaptation_log",
    )

    def export_state(self) -> dict[str, Any]:
        """Всё состояние приложения: построчный дамп таблиц в JSON."""
        tables: dict[str, list[dict]] = {}
        for t in self._STATE_TABLES:
            try:
                tables[t] = [dict(r) for r in self._conn.execute(
                    f"SELECT * FROM {t}")]
            except sqlite3.OperationalError:
                continue        # таблицы ещё нет — пропускаем
        return {"version": 1, "app": "planner",
                "exported_at": time.time(), "tables": tables}

    def import_state(self, data: dict[str, Any]) -> dict[str, int]:
        """Восстановление из export_state(): таблицы перезаписываются."""
        if not isinstance(data, dict):
            raise ValueError("ожидается JSON-объект")
        if data.get("version") != 1 or data.get("app") != "planner":
            raise ValueError("это не экспорт planner версии 1")
        tables = data.get("tables")
        if not isinstance(tables, dict):
            raise ValueError("нет раздела «tables»")
        counts: dict[str, int] = {}
        with self._conn:
            for t, rows in tables.items():
                if t not in self._STATE_TABLES or \
                        not isinstance(rows, list):
                    continue
                cols = [r[1] for r in self._conn.execute(
                    f"PRAGMA table_info({t})")]
                if not cols:
                    continue
                self._conn.execute(f"DELETE FROM {t}")
                ph = ",".join("?" * len(cols))
                n = 0
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    self._conn.execute(
                        f"INSERT INTO {t}({','.join(cols)}) "
                        f"VALUES ({ph})",
                        [row.get(c) for c in cols])
                    n += 1
                counts[t] = n
        # Бандит и счётчики живут в памяти — перечитать из meta.
        raw = self._meta_get("bandit")
        self.bandit = LinUCB(BANDIT_FEATURES, alpha=0.4)
        if raw:
            self.bandit.load_state(json.loads(raw))
        return counts

    # ------------------------------------------------------------------
    # Демо-контент первого запуска
    # ------------------------------------------------------------------

    @property
    def demo_content(self) -> bool:
        """Признак, что в приложении лежат стартовые демо-данные."""
        return self._meta_get("demo_seed") == "1"

    def _seed_demo(self) -> None:
        """На первом старте (пустая БД) приложение уже «живое»:

        три привычки с недельной историей отметок и пара событий
        в календаре на сегодня/завтра. Идентификаторы демо-строк
        хранятся в meta — кнопка «Убрать демо-контент» удаляет их,
        не трогая данные пользователя.
        """
        if self._meta_get("demo_seed") is not None:
            return
        n_habits = self._conn.execute(
            "SELECT COUNT(*) c FROM habits").fetchone()["c"]
        n_events = self._conn.execute(
            "SELECT COUNT(*) c FROM events").fetchone()["c"]
        if n_habits or n_events:
            self._meta_set("demo_seed", "0")
            return
        today = date.today()
        habit_ids = []
        done_cnt = 0
        # (имя, отметки по дням назад: True выполнено, False пропуск)
        for name, marks in [
            ("Вода — 8 стаканов", {0: 1, 1: 1, 2: 1, 3: 1, 4: 1,
                                   5: 1, 6: 1}),
            ("Прогулка 30 минут", {1: 1, 2: 1, 3: 0, 4: 1,
                                     5: 1, 6: 0}),
            ("Чтение перед сном", {0: 0, 1: 1, 2: 1, 4: 1, 5: 0, 6: 1}),
        ]:
            hid = self.habits.create(name)
            habit_ids.append(hid)
            for days_ago, done in marks.items():
                d = today - timedelta(days=days_ago)
                self.habits.mark(hid, d.isoformat(), bool(done))
                done_cnt += int(done)
        # XP за демо-историю: шкала уровня не пустая с первого запуска.
        # Засеянная сумма хранится в meta — «Убрать демо-контент» её снимет.
        demo_xp = float(self.XP_BASE * done_cnt)
        self.adaptation.set("habit_xp_total", demo_xp,
                            signal="демо-история привычек", log=False)
        self._meta_set("demo_xp", str(demo_xp))

        def at(d: date, h: int, m: int = 0) -> float:
            return datetime(d.year, d.month, d.day, h, m).timestamp()

        tomorrow = today + timedelta(days=1)
        run_day = today if datetime.now().hour < 19 else tomorrow
        event_ids = [
            self._insert_event("Пробежка в парке", at(run_day, 19, 0),
                               duration=2700, notes="демо"),
            self._insert_event("Планёрка с командой", at(tomorrow, 10, 0),
                               duration=1800, notes="демо"),
            self._insert_event("Английский — онлайн", at(today, 18, 30),
                               duration=3600,
                               repeat=sorted({0, 2, 4, today.weekday()}),
                               notes="демо"),
        ]
        self.memory.add(
            "[привычки] демо-история: отметки за неделю для трёх привычек",
            type="demo", importance=3)
        self.memory.add(
            "[календарь] демо-события на сегодня и завтра",
            type="demo", importance=3)
        self._meta_set("demo_seed", "1")
        self._meta_set("demo_ids", json.dumps(
            {"habits": habit_ids, "events": event_ids}))

    def _insert_event(self, title: str, start_ts: float,
                      duration: float | None = None,
                      repeat: list[int] | None = None,
                      notes: str = "") -> int:
        cur = self._conn.execute(
            "INSERT INTO events(title, start_ts, end_ts, repeat_weekdays, "
            "notes) VALUES (?,?,?,?,?)",
            (title, start_ts,
             start_ts + duration if duration else None,
             json.dumps(sorted(repeat)) if repeat else None, notes))
        self._conn.commit()
        return int(cur.lastrowid)

    def clear_demo(self) -> dict[str, Any]:
        """Удаляет демо-данные (привычки, события, демо-записи памяти)."""
        raw = self._meta_get("demo_ids")
        if self.demo_content and raw:
            ids = json.loads(raw)
            for hid in ids.get("habits", []):
                self._conn.execute(
                    "DELETE FROM habit_marks WHERE habit_id=?", (hid,))
                self._conn.execute(
                    "DELETE FROM habits WHERE id=?", (hid,))
            for eid in ids.get("events", []):
                self._conn.execute("DELETE FROM events WHERE id=?", (eid,))
        self._conn.execute("DELETE FROM memory WHERE type='demo'")
        self._conn.commit()
        demo_xp = float(self._meta_get("demo_xp") or 0)
        if demo_xp:
            self.adaptation.set(
                "habit_xp_total",
                max(0.0, self.adaptation.get("habit_xp_total", 0.0) - demo_xp),
                signal="убран демо-контент: снят стартовый XP", log=False)
            self._meta_set("demo_xp", "0")
        self._meta_set("demo_seed", "0")
        return {"ok": True, "demo": False}

    # ------------------------------------------------------------------
    # Источники новостей (управляются из UI, хранятся в БД)
    # ------------------------------------------------------------------

    def _seed_feed_sources(self) -> None:
        """При первом запуске переносит конфиг RSS_SOURCES в таблицу
        feed_sources (builtin=1), дальше список живёт в БД."""
        n = self._conn.execute(
            "SELECT COUNT(*) c FROM feed_sources").fetchone()["c"]
        if n:
            return
        for s in self.sources:
            self._conn.execute(
                "INSERT OR IGNORE INTO feed_sources(name, url, active, "
                "builtin, created_ts) VALUES (?,?,1,1,?)",
                (s["name"], s["url"], time.time()))
        self._conn.commit()

    def feed_sources(self, active_only: bool = True) -> list[dict[str, Any]]:
        q = "SELECT * FROM feed_sources"
        if active_only:
            q += " WHERE active=1"
        rows = self._conn.execute(q + " ORDER BY id").fetchall()
        return [{"id": r["id"], "name": r["name"], "url": r["url"],
                 "active": bool(r["active"]), "builtin": bool(r["builtin"])}
                for r in rows]

    async def add_feed_source(self, url: str, name: str | None = None,
                              validate: bool = True) -> dict[str, Any]:
        """Добавляет RSS-источник: валидация URL + пробный fetch."""
        url = (url or "").strip()
        if not re.match(r"^https?://", url):
            raise ValueError("URL должен начинаться с http:// или https://")
        exists = self._conn.execute(
            "SELECT id, active FROM feed_sources WHERE url=?",
            (url,)).fetchone()
        if exists:
            if not exists["active"]:
                self._conn.execute(
                    "UPDATE feed_sources SET active=1 WHERE id=?",
                    (exists["id"],))
                self._conn.commit()
                return {"ok": True, "id": exists["id"], "restored": True}
            raise ValueError("Такой источник уже подключён")
        title, articles, err = (None, [], None)
        if validate:
            title, articles, err = await feeds.fetch_feed(
                url, timeout=FEED_TIMEOUT_SEC)
            if err:
                raise ValueError(f"Не удалось прочитать ленту: {err}")
            if not articles:
                raise ValueError("Лента отвечает, но статей в ней нет")
        name = (name or title or url).strip()[:80]
        cur = self._conn.execute(
            "INSERT INTO feed_sources(name, url, active, builtin, "
            "created_ts) VALUES (?,?,1,0,?)",
            (name, url, time.time()))
        self._conn.commit()
        self.memory.add(f"[новости] подключён источник «{name}» ({url})",
                        type="feeds", importance=4)
        return {"ok": True, "id": int(cur.lastrowid), "name": name,
                "items": len(articles)}

    def remove_feed_source(self, feed_id: int) -> dict[str, Any]:
        """Отключает источник (записи статей остаются в кэше)."""
        self._conn.execute(
            "UPDATE feed_sources SET active=0 WHERE id=?", (feed_id,))
        self._conn.commit()
        return {"ok": True}

    def export_opml(self) -> str:
        return feeds.export_opml(self.feed_sources(active_only=True))

    def import_opml(self, data: str | bytes) -> dict[str, Any]:
        """Импорт подписок из OPML: добавляет новые url без пробного
        fetch (как в ридерах — источники проверятся при обновлении)."""
        try:
            items = feeds.parse_opml(data)
        except Exception:
            raise ValueError("Файл не похож на OPML (битый XML)")
        added, skipped = 0, 0
        for it in items:
            url = it["url"]
            if not re.match(r"^https?://", url):
                skipped += 1
                continue
            exists = self._conn.execute(
                "SELECT id, active FROM feed_sources WHERE url=?",
                (url,)).fetchone()
            if exists:
                if not exists["active"]:
                    self._conn.execute(
                        "UPDATE feed_sources SET active=1 WHERE id=?",
                        (exists["id"],))
                    added += 1
                else:
                    skipped += 1
                continue
            self._conn.execute(
                "INSERT INTO feed_sources(name, url, active, builtin, "
                "created_ts) VALUES (?,?,1,0,?)",
                (it["name"][:80], url, time.time()))
            added += 1
        self._conn.commit()
        if added:
            self.memory.add(
                f"[новости] импорт OPML: +{added} источников",
                type="feeds", importance=4)
        return {"ok": True, "added": added, "skipped": skipped,
                "total": len(items)}

    # ------------------------------------------------------------------
    # Мьют- и любимые слова
    # ------------------------------------------------------------------

    def list_keywords(self, kind: str | None = None) -> list[dict[str, Any]]:
        if kind:
            rows = self._conn.execute(
                "SELECT * FROM keywords WHERE kind=? ORDER BY word",
                (kind,)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM keywords ORDER BY kind, word").fetchall()
        return [{"id": r["id"], "word": r["word"], "kind": r["kind"]}
                for r in rows]

    def _words(self, kind: str) -> list[str]:
        return [k["word"].lower() for k in self.list_keywords(kind)]

    def add_keyword(self, word: str, kind: str) -> dict[str, Any]:
        """Новое слово: 'mute' — скрывает новости из ленты,
        'fav' — положительный сигнал бандиту (через признак fav)."""
        word = " ".join((word or "").lower().split())[:60]
        if not word:
            raise ValueError("Пустое слово")
        if kind not in ("mute", "fav"):
            raise ValueError("kind: 'mute' или 'fav'")
        self._conn.execute(
            "INSERT OR IGNORE INTO keywords(word, kind) VALUES (?,?)",
            (word, kind))
        self._conn.commit()
        if kind == "fav":
            # Разовый положительный апдейт: статьи с fav-признаком
            # сразу получают плюс к скору; дальше бандит доучивается сам.
            prev = self.bandit.theta()
            self.bandit.update({"bias": 1.0, "fav": 1.0}, reward=0.6)
            self._meta_set("bandit", json.dumps(self.bandit.state()))
            self._log_bandit(f"любимое слово «{word}»", prev)
        self.memory.add(
            f"[новости] {'мьют' if kind == 'mute' else 'любимое'} "
            f"слово «{word}»", type="keywords", importance=3)
        return {"ok": True, "word": word, "kind": kind}

    def delete_keyword(self, keyword_id: int) -> dict[str, Any]:
        self._conn.execute("DELETE FROM keywords WHERE id=?",
                           (keyword_id,))
        self._conn.commit()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Профиль пользователя: дата рождения → возраст и знак зодиака,
    # интересы-теги, влияющие на подборку новостей.
    # ------------------------------------------------------------------

    PROFILE_KEY = "profile"
    MAX_INTERESTS = 30
    INTEREST_MAX_LEN = 60
    # Детерминированный буст ленты за совпадение с интересами профиля
    # (не часть бандита: пересчёт мгновенный при смене интересов).
    PROFILE_BOOST_PER = 0.3
    PROFILE_BOOST_MAX = 0.6

    def get_profile(self) -> dict[str, Any]:
        raw = self._meta_get(self.PROFILE_KEY)
        data = json.loads(raw) if raw else {}
        birth_raw = data.get("birthdate")
        birth = None
        try:
            birth = date.fromisoformat(birth_raw) if birth_raw else None
        except (TypeError, ValueError):
            birth = None
        out: dict[str, Any] = {
            "birthdate": birth.isoformat() if birth else None,
            "interests": [str(i) for i in (data.get("interests") or [])],
            "set": birth is not None,
        }
        if birth:
            out["age"] = user_profile.age_years(birth)
            out["zodiac"] = user_profile.zodiac_info(birth)
        return out

    def set_profile(self, birthdate: str,
                    interests: list[str] | None = None) -> dict[str, Any]:
        """Сохраняет профиль; birthdate валидируется (422 при ошибке)."""
        birth = user_profile.validate_birthdate(birthdate)
        clean = self._clean_interests(interests or [])
        old = self.get_profile()
        self._meta_set(self.PROFILE_KEY, json.dumps(
            {"birthdate": birth.isoformat(), "interests": clean},
            ensure_ascii=False))
        if (old.get("birthdate") != birth.isoformat()
                or old["interests"] != clean):
            self.memory.add(
                f"[профиль] дата рождения {birth.isoformat()}, "
                f"интересы: {', '.join(clean) or '—'}",
                type="profile", importance=4)
        return self.get_profile()

    def _clean_interests(self, interests: list) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in interests:
            w = " ".join(str(raw).split())[:self.INTEREST_MAX_LEN]
            lw = w.lower()
            if not w or lw in seen:
                continue
            seen.add(lw)
            out.append(w)
            if len(out) >= self.MAX_INTERESTS:
                break
        return out

    def profile_interests(self) -> list[str]:
        return self.get_profile()["interests"]

    def _profile_boost(self, row: sqlite3.Row,
                       interests: list[str]) -> tuple[float, list[str]]:
        """Буст оценки статьи за вхождение интересов профиля в текст.
        Возвращает (boost, совпавшие интересы)."""
        if not interests:
            return 0.0, []
        text = f"{row['title']} {row['summary'] or ''}".lower()
        matched = [i for i in interests if i.lower() in text]
        return (min(self.PROFILE_BOOST_MAX,
                    self.PROFILE_BOOST_PER * len(matched)), matched)

    # ------------------------------------------------------------------
    # Новости: загрузка и кэш
    # ------------------------------------------------------------------

    async def refresh_news(self, force: bool = False) -> dict[str, Any]:
        """Обновляет кэш лент, если устарел (или force)."""
        last = float(self._meta_get("last_fetch") or 0)
        if not force and time.time() - last < self.feed_interval:
            return {"skipped": True, "demo": self._meta_get("demo") == "1"}
        articles, errors = await feeds.fetch_sources(
            self.feed_sources(), timeout=FEED_TIMEOUT_SEC)
        demo = False
        if not articles:
            articles = feeds.load_demo_articles()
            demo = True
        now = time.time()
        for a in articles:
            topic = detect_topic(a.title, a.summary, *a.categories)
            # Upsert: обновляем текст/ссылку/дату, но сохраняем
            # пользовательское состояние (hidden/saved/feedback).
            self._conn.execute(
                "INSERT INTO articles(guid, source, title, link, "
                "summary, topic, published, fetched_at) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(guid) DO UPDATE SET "
                "source=excluded.source, title=excluded.title, "
                "link=excluded.link, summary=excluded.summary, "
                "topic=excluded.topic, published=excluded.published, "
                "fetched_at=excluded.fetched_at",
                (a.guid, a.source, a.title, a.link, a.summary, topic,
                 a.published, now))
        self._conn.execute(
            "DELETE FROM articles WHERE id NOT IN "
            "(SELECT id FROM articles ORDER BY published DESC LIMIT ?)",
            (ARTICLE_MAX,))
        self._conn.commit()
        self._meta_set("last_fetch", str(now))
        self._meta_set("demo", "1" if demo else "0")
        self._meta_set("fetch_errors", json.dumps(errors, ensure_ascii=False))
        return {"skipped": False, "demo": demo, "new": len(articles),
                "errors": errors}

    def _article_features(self, row: sqlite3.Row, now: float) -> dict[str, float]:
        age_h = max(0.0, (now - row["published"]) / 3600.0)
        src = row["source"]
        feats = {
            "bias": 1.0,
            "freshness": 0.5 ** (age_h / 24.0),
            "length": min(1.0, len(row["summary"] or "") / 800.0),
            f"topic:{row['topic']}": 1.0,
        }
        known = f"source:{src}"
        feats[known if known in FEATURE_LABELS else "source:custom"] = 1.0
        text = f"{row['title']} {row['summary'] or ''}".lower()
        if any(w in text for w in self._fav_words):
            feats["fav"] = 1.0
        return feats

    @property
    def _fav_words(self) -> list[str]:
        return self._words("fav")

    async def ranked_news(self, q: str | None = None,
                          saved: bool = False) -> dict[str, Any]:
        """Лента: статьи по LinUCB-оценке, без мьют-слов, с группировкой
        дубль-новостей в одну карточку и поиском по кэшу."""
        await self.refresh_news()
        now = time.time()
        cond = "hidden=0" + (" AND saved=1" if saved else "")
        rows = self._conn.execute(
            f"SELECT * FROM articles WHERE {cond} "
            "ORDER BY published DESC LIMIT ?", (ARTICLE_MAX,)).fetchall()
        mute = self._words("mute")
        needle = (q or "").strip().lower()

        def keep(r: sqlite3.Row) -> bool:
            text = f"{r['title']} {r['summary'] or ''}".lower()
            if any(w in text for w in mute):
                return False
            return not needle or needle in text

        items = []
        interests = self.profile_interests()
        for r in rows:
            if not keep(r):
                continue
            feats = self._article_features(r, now)
            mean, bonus = self.bandit.score_parts(feats)
            pboost, matched = self._profile_boost(r, interests)
            why = [{"feature": f,
                    "label": FEATURE_LABELS.get(f, f),
                    "contrib": round(c, 3)}
                   for f, c in self.bandit.explain(feats)[:3]]
            if matched:
                why.append({
                    "feature": "profile",
                    "label": "интересы профиля: " + ", ".join(
                        f"«{m}»" for m in matched[:3]),
                    "contrib": round(pboost, 3)})
                why = why[:4]
            if not why:
                why = [{"feature": "cold_start",
                        "label": "лента ещё не знает ваших оценок",
                        "contrib": round(bonus, 3)}]
            items.append({
                "id": r["id"], "ids": [r["id"]],
                "title": r["title"], "link": r["link"],
                "source": r["source"], "topic": r["topic"],
                "summary": feeds.truncate_text(r["summary"] or ""),
                "published": r["published"],
                "feedback": r["feedback"], "saved": bool(r["saved"]),
                "score": round(mean + bonus + pboost, 3),
                "mean": round(mean, 3),
                "bonus": round(bonus, 3),
                "profile_boost": round(pboost, 3),
                "why": why,
            })
        items = self._dedup(items)
        items.sort(key=lambda x: (-x["score"], -x["published"]))
        items = items[:ARTICLE_FEED_SIZE]
        return {"articles": items, "demo": self._meta_get("demo") == "1",
                "q": q or "", "saved": saved,
                "last_fetch": float(self._meta_get("last_fetch") or 0),
                "errors": json.loads(self._meta_get("fetch_errors") or "{}")}

    @staticmethod
    def _dedup(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Группирует одинаковые новости из разных источников: одна
        карточка, бейджи всех источников. Склейка по нормализованному
        заголовку или Jaccard-похожести значимых слов."""
        clusters: list[dict[str, Any]] = []
        for it in items:
            key = feeds.normalize_title(it["title"])
            hit = None
            for c in clusters:
                if c["key"] == key or feeds.titles_similar(
                        it["title"], c["rep"]["title"]):
                    hit = c
                    break
            if hit is None:
                clusters.append({"key": key, "rep": it, "items": [it]})
            else:
                hit["items"].append(it)
                if it["score"] > hit["rep"]["score"]:
                    hit["rep"] = it
        out = []
        for c in clusters:
            rep = dict(c["rep"])
            members = sorted({m["source"] for m in c["items"]})
            rep["sources"] = members
            rep["dups"] = len(c["items"]) - 1
            rep["ids"] = sorted(m["id"] for m in c["items"])
            rep["variants"] = [{"id": m["id"], "source": m["source"],
                                "link": m["link"], "title": m["title"]}
                               for m in c["items"] if m["id"] != rep["id"]]
            out.append(rep)
        return out

    def toggle_saved(self, article_id: int) -> dict[str, Any]:
        """«Прочитать позже»: закладка на статье."""
        row = self._conn.execute(
            "SELECT saved FROM articles WHERE id=?", (article_id,)).fetchone()
        if row is None:
            raise KeyError("Новость не найдена")
        new = 0 if row["saved"] else 1
        self._conn.execute("UPDATE articles SET saved=? WHERE id=?",
                           (new, article_id))
        self._conn.commit()
        return {"ok": True, "saved": bool(new)}

    def feedback(self, article_id: int, action: str,
                 also_ids: list[int] | None = None) -> dict[str, Any]:
        """Сигнал пользователя по новости → награда бандита.
        also_ids — остальные статьи той же дубль-группы: помечаются тем
        же действием, но награда бандита считается один раз."""
        if action not in REWARDS:
            raise ValueError(f"Неизвестное действие: {action}")
        row = self._conn.execute(
            "SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        if row is None:
            raise KeyError("Новость не найдена")
        feats = self._article_features(row, time.time())
        reward = REWARDS[action]
        repeated = row["feedback"] == action
        if not repeated:
            prev = self.bandit.theta()
            self.bandit.update(feats, reward)
            self._meta_set("bandit", json.dumps(self.bandit.state()))
            signal = f"{_action_label(action)} «{row['title'][:60]}»"
            self._log_bandit(signal, prev)
            self.memory.add(
                f"[новости] {signal} (тема: {row['topic']}, "
                f"источник: {row['source']}, награда {reward:+.1f})",
                type="news_feedback", importance=5)
        hidden = 1 if action == "hide" else row["hidden"]
        fb = None if action == "hide" else action
        ids = [article_id] + [i for i in (also_ids or [])
                              if i != article_id]
        self._conn.execute(
            f"UPDATE articles SET hidden=?, feedback=? "
            f"WHERE id IN ({','.join('?' * len(ids))})",
            (hidden, fb, *ids))
        self._conn.commit()
        return {"ok": True, "reward": reward, "repeated": repeated,
                "theta_norm": round(self.bandit.theta_norm(), 4)}

    def _log_bandit(self, signal: str, prev_theta: dict[str, float]) -> None:
        """Зеркалит θ в параметры адаптации; журналирует топ-изменения."""
        theta = self.bandit.theta()
        changed = sorted(BANDIT_FEATURES,
                         key=lambda f: -abs(theta[f] - prev_theta.get(f, 0)))
        for rank, f in enumerate(changed):
            self.adaptation.set(f"bandit:{f}", theta[f], signal=signal,
                                log=rank < 3)
        self.adaptation.set("bandit_theta_norm", self.bandit.theta_norm(),
                            signal=signal)

    async def summarize(self, article_id: int) -> dict[str, Any]:
        """Резюме новости в один абзац: LLM или офлайн-пересказ."""
        row = self._conn.execute(
            "SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        if row is None:
            raise KeyError("Новость не найдена")
        text = f"{row['title']}. {row['summary'] or ''}".strip()
        try:
            # В офлайне core/llm отвечает пересказом первых предложений.
            resp = await self.llm.chat([
                {"role": "system", "content":
                 "Суммируй новость одним абзацем (2-3 предложения) "
                 "по-русски, без воды."},
                {"role": "user", "content": text},
            ], temperature=0.3, max_tokens=250)
            if resp.content.strip():
                return {"summary": resp.content.strip(),
                        "offline": resp.offline}
        except Exception:
            pass
        sentences = re.split(r"(?<=[.!?])\s+", text)
        return {"summary": " ".join(sentences[:2]).strip(),
                "offline": True}

    # ------------------------------------------------------------------
    # Календарь
    # ------------------------------------------------------------------

    def add_event(self, title: str, start_ts: float,
                  end_ts: float | None = None,
                  repeat_weekdays: list[int] | None = None,
                  notes: str = "") -> int:
        cur = self._conn.execute(
            "INSERT INTO events(title, start_ts, end_ts, repeat_weekdays, "
            "notes) VALUES (?,?,?,?,?)",
            (title.strip()[:120], start_ts, end_ts,
             json.dumps(sorted(set(repeat_weekdays))) if repeat_weekdays
             else None, notes))
        self._conn.commit()
        self.memory.add(f"[календарь] добавлено событие «{title}»",
                        type="calendar", importance=4)
        return int(cur.lastrowid)

    def update_event(self, event_id: int, **fields: Any) -> None:
        allowed = {"title", "start_ts", "end_ts", "repeat_weekdays", "notes"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed or v is None:
                continue
            if k == "repeat_weekdays":
                v = json.dumps(sorted(set(v))) if v else None
            sets.append(f"{k}=?")
            vals.append(v)
        if sets:
            vals.append(event_id)
            self._conn.execute(
                f"UPDATE events SET {', '.join(sets)} WHERE id=?", vals)
            self._conn.commit()

    def delete_event(self, event_id: int) -> None:
        self._conn.execute("DELETE FROM events WHERE id=?", (event_id,))
        self._conn.commit()

    def events_between(self, t0: float, t1: float) -> list[dict[str, Any]]:
        """Все вхождения событий в окне [t0, t1], включая повторы."""
        rows = self._conn.execute(
            "SELECT * FROM events WHERE (repeat_weekdays IS NULL AND "
            "start_ts < ?) OR repeat_weekdays IS NOT NULL",
            (t1,)).fetchall()
        out = []
        d0 = datetime.fromtimestamp(t0).date()
        d1 = datetime.fromtimestamp(t1).date()
        for r in rows:
            duration = (r["end_ts"] - r["start_ts"]) if r["end_ts"] else 3600.0
            repeats = json.loads(r["repeat_weekdays"]) \
                if r["repeat_weekdays"] else None
            if repeats is None:
                if r["start_ts"] < t1 and r["start_ts"] + duration > t0:
                    out.append(self._occ(r, r["start_ts"], duration))
                continue
            tod = datetime.fromtimestamp(r["start_ts"])
            cur = d0
            while cur <= d1:
                if cur.weekday() in repeats and cur >= tod.date():
                    start = datetime.combine(cur, tod.time()).timestamp()
                    if start < t1 and start + duration > t0:
                        out.append(self._occ(r, start, duration))
                cur += timedelta(days=1)
        out.sort(key=lambda e: e["start_ts"])
        return out

    @staticmethod
    def _occ(row: sqlite3.Row, start: float, duration: float) -> dict:
        return {"id": row["id"], "title": row["title"],
                "start_ts": start, "end_ts": start + duration,
                "repeat": bool(row["repeat_weekdays"]),
                "notes": row["notes"] or ""}

    def upcoming(self, hours: float = 48) -> list[dict[str, Any]]:
        now = time.time()
        return [e for e in self.events_between(now, now + hours * 3600)
                if e["start_ts"] >= now - 300]

    def busy_stats(self, days: int = 7) -> list[dict[str, Any]]:
        """Занятость по дням: число событий и суммарные часы."""
        today = date.today()
        out = []
        for i in range(days):
            d = today + timedelta(days=i)
            t0 = datetime.combine(d, datetime.min.time()).timestamp()
            evs = self.events_between(t0, t0 + 86400)
            hours = sum((e["end_ts"] - e["start_ts"]) / 3600 for e in evs)
            out.append({"date": d.isoformat(), "dow": DOW_NAMES[d.weekday()],
                        "count": len(evs), "hours": round(hours, 1)})
        return out

    def free_slots(self, day: str | None = None,
                   win_start_h: int = 7, win_end_h: int = 22
                   ) -> dict[str, Any]:
        """Свободные окна дня: интервалы без событий в рамках дневного
        окна (по умолчанию 07:00–22:00). Для сегодня — ещё и «сейчас
        свободно до …»."""
        try:
            d = date.fromisoformat(day) if day else date.today()
        except ValueError:
            raise ValueError("day должен быть YYYY-MM-DD")
        t0 = datetime(d.year, d.month, d.day, win_start_h).timestamp()
        t1 = datetime(d.year, d.month, d.day, win_end_h).timestamp()
        busy = self.events_between(t0, t1)
        gaps, cur = [], t0
        for e in sorted(busy, key=lambda x: x["start_ts"]):
            s, en = max(e["start_ts"], t0), min(e["end_ts"], t1)
            if s > cur + 60:                       # зазор < минуты — не окно
                gaps.append((cur, s))
            cur = max(cur, en)
        if t1 > cur + 60:
            gaps.append((cur, t1))
        free = [{"start_ts": a, "end_ts": b,
                 "minutes": round((b - a) / 60)} for a, b in gaps]
        now = time.time() if d == date.today() else None
        free_now = None
        if now:
            gap = next((g for g in gaps if g[0] <= now < g[1]), None)
            nxt = next((g for g in gaps if g[0] > now), None)
            if gap:
                free_now = {"until": gap[1], "minutes": round((gap[1] - now) / 60)}
            elif nxt:
                free_now = {"until": nxt[1], "minutes": round((nxt[1] - nxt[0]) / 60),
                            "starts": nxt[0]}
        return {"day": d.isoformat(), "window": [t0, t1],
                "busy": busy, "free": free,
                "total_free_min": round(sum(g["minutes"] for g in free)),
                "now": now, "free_now": free_now}

    async def parse_event(self, text: str) -> dict[str, Any]:
        """NLU события: LLM-разбор в JSON, фолбэк — regex-парсер.

        В офлайн-режиме core/llm отвечает JSON той же схемы (внутри —
        тот же core.calparse), поэтому ветка едина для сети и офлайна;
        результат тогда помечается parsed_by="offline".
        """
        try:
            now_dt = datetime.now()
            resp = await self.llm.chat([
                {"role": "system", "content":
                 "Разбери фразу в событие календаря. Сегодня "
                 f"{now_dt.date().isoformat()} ({DOW_NAMES[now_dt.weekday()]}). "
                 "Ответь ТОЛЬКО JSON без пояснений: {\"title\": str, "
                 "\"date\": \"YYYY-MM-DD\" или null (null = сегодня), "
                 "\"time\": \"HH:MM\" или null (null = 09:00), "
                 "\"weekdays\": [0..6, пн=0] или null}."},
                {"role": "user", "content": text},
            ], temperature=0.0, max_tokens=150)
            m = re.search(r"\{.*\}", resp.content, re.DOTALL)
            if m:
                d = json.loads(m.group(0))
                if d.get("title"):
                    day = date.fromisoformat(d["date"]) \
                        if d.get("date") else date.today()
                    hh, mm = (d.get("time") or "09:00").split(":")
                    start = datetime(day.year, day.month, day.day,
                                     int(hh), int(mm))
                    return {"event": {
                        "title": str(d["title"])[:120],
                        "start_ts": start.timestamp(),
                        "repeat_weekdays": sorted(set(
                            int(x) for x in (d.get("weekdays") or [])
                            if 0 <= int(x) <= 6)),
                    }, "parsed_by": "offline" if resp.offline else "llm"}
        except Exception:
            pass
        parsed = calparse.parse_event_text(text)
        if parsed is None:
            return {"event": None, "parsed_by": "none"}
        return {"event": {"title": parsed.title,
                          "start_ts": parsed.start_ts,
                          "repeat_weekdays": parsed.repeat_weekdays},
                "parsed_by": "regex"}

    # ------------------------------------------------------------------
    # Привычки
    # ------------------------------------------------------------------

    # XP за привычки (Habitica-lite): выполнение даёт XP, больше за
    # длинную серию; пропуски XP не сжигают.
    XP_BASE = 10.0
    XP_STREAK_BONUS = 2.0    # за каждый день серии сверх первого
    XP_MAX_GAIN = 50.0

    def xp_status(self) -> dict[str, Any]:
        """Суммарный XP и уровень: переход на уровень l стоит 100·l XP
        (темп растёт, прогресс линеен внутри уровня)."""
        total = self.adaptation.get("habit_xp_total", 0.0)
        level, cum = 1, 0.0
        while total >= cum + 100.0 * level:
            cum += 100.0 * level
            level += 1
        return {"total": round(total, 1), "level": level,
                "into": round(total - cum, 1), "span": 100.0 * level,
                "progress": round((total - cum) / (100.0 * level), 3)}

    def mark_habit(self, habit_id: int, day: str, done: bool) -> dict[str, Any]:
        habit = next((h for h in self.habits.list() if h["id"] == habit_id),
                     None)
        if habit is None:
            raise KeyError("Привычка не найдена")
        prev_done = self._conn.execute(
            "SELECT done FROM habit_marks WHERE habit_id=? AND day=?",
            (habit_id, day)).fetchone()
        self.habits.mark(habit_id, day, done)
        habit = next(h for h in self.habits.list() if h["id"] == habit_id)
        xp_gain = 0.0
        if done and not (prev_done and prev_done["done"]):
            xp_gain = min(self.XP_MAX_GAIN,
                          self.XP_BASE + self.XP_STREAK_BONUS
                          * max(0, habit["streak"] - 1))
            total = self.adaptation.get("habit_xp_total", 0.0) + xp_gain
            self.adaptation.set(
                "habit_xp_total", total,
                signal=f"+{xp_gain:.0f} XP за «{habit['name']}» "
                       f"(серия {habit['streak']} дн)")
        dow = date.fromisoformat(day).weekday()
        p = habit["weekday"][dow]["p"]
        self.adaptation.set(
            f"habit_p:{habit['name']}:{DOW_NAMES[dow]}", round(p, 4),
            signal=f"отметка привычки «{habit['name']}» "
                   f"({'выполнено' if done else 'пропущено'}, {day})")
        self.memory.add(
            f"[привычка] «{habit['name']}» {day}: "
            f"{'выполнено' if done else 'пропущено'}"
            + (f" (+{xp_gain:.0f} XP)" if xp_gain else ""),
            type="habit", importance=4)
        return {"ok": True, "habit": habit, "xp_gain": xp_gain,
                "xp": self.xp_status()}

    # ------------------------------------------------------------------
    # Развлечения: цитата дня, гороскоп, Таро, кубик.
    # Всё офлайн из встроенных пулов; результаты — только после действия
    # пользователя. Дневные лимиты: Таро — 5 раскладов, кубик — 10 бросков.
    # ------------------------------------------------------------------

    TAROT_DAILY_DRAWS = 5
    DICE_DAILY_ROLLS = 10
    TAROT_RULE = ("До {limit} раскладов в день: карту выбираете вы сами "
                  "из колоды в 78 карт или просите случайную. "
                  "Лимит обновляется в полночь.")
    DICE_RULE = ("До {limit} бросков в день на любой кубик "
                 "(d4–d100). Лимит обновляется в полночь.")

    def _fun_rows(self, kind: str, day: str) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT payload, ts FROM fun WHERE kind=? AND day=? "
            "ORDER BY ts", (kind, day)).fetchall()

    def _fun_add(self, kind: str, day: str, payload: dict) -> None:
        self._conn.execute(
            "INSERT INTO fun(kind, day, payload, ts) VALUES (?,?,?,?)",
            (kind, day, json.dumps(payload, ensure_ascii=False),
             time.time()))
        self._conn.commit()

    def fun_overview(self) -> dict[str, Any]:
        """Снимок вкладки «Развлечения»: цитата, гороскоп по профилю,
        остатки лимитов Таро и кубика, история бросков."""
        today = date.today()
        prof = self.get_profile()
        horoscope: dict[str, Any] = {"available": False,
                                     "need_profile": not prof["set"]}
        if prof["set"]:
            horoscope = entertainment.horoscope_for(
                prof["zodiac"]["sign"], today)
            horoscope["available"] = True
        tarot_rows = self._fun_rows("tarot", today.isoformat())
        dice_rows = self._fun_rows("dice", today.isoformat())
        return {
            "day": today.isoformat(),
            "disclaimer": "Развлекательные элементы: это не гороскоп и "
                          "не предсказание, а способ разнообразить день.",
            "quote": entertainment.quote_of_day(today),
            "horoscope": horoscope,
            "tarot": {
                "limit": self.TAROT_DAILY_DRAWS,
                "used": len(tarot_rows),
                "remaining": max(0, self.TAROT_DAILY_DRAWS - len(tarot_rows)),
                "rule": self.TAROT_RULE.format(
                    limit=self.TAROT_DAILY_DRAWS),
                "draws": [
                    {**json.loads(r["payload"]),
                     "card": entertainment.tarot_card(
                         json.loads(r["payload"])["card_id"])}
                    for r in tarot_rows],
                "deck_size": len(entertainment.tarot_deck()),
            },
            "dice": {
                "limit": self.DICE_DAILY_ROLLS,
                "used": len(dice_rows),
                "remaining": max(0, self.DICE_DAILY_ROLLS - len(dice_rows)),
                "rule": self.DICE_RULE.format(
                    limit=self.DICE_DAILY_ROLLS),
                "sides_options": entertainment.DICE_SIDES,
                "default_sides": entertainment.DICE_DEFAULT,
                "history": [{"sides": json.loads(r["payload"])["sides"],
                             "value": json.loads(r["payload"])["value"],
                             "ts": r["ts"]}
                            for r in dice_rows[-10:]],
            },
        }

    def horoscope_for_day(self, day: str) -> dict[str, Any]:
        """Гороскоп на выбранный день; без даты рождения — подсказка
        заполнить профиль."""
        try:
            d = date.fromisoformat(day)
        except (TypeError, ValueError):
            raise ValueError("day должен быть в формате YYYY-MM-DD")
        prof = self.get_profile()
        if not prof["set"]:
            return {"available": False, "need_profile": True, "day": day}
        h = entertainment.horoscope_for(prof["zodiac"]["sign"], d)
        h["available"] = True
        return h

    def tarot_draw(self, card_id: int | None = None,
                   random_pick: bool = False) -> dict[str, Any]:
        """Расклад: пользователь выбирает карту из колоды или просит
        случайную. Дневной лимит TAROT_DAILY_DRAWS."""
        today = date.today()
        used = len(self._fun_rows("tarot", today.isoformat()))
        remaining = self.TAROT_DAILY_DRAWS - used
        if remaining <= 0:
            return {"ok": False, "limited": True, "remaining": 0,
                    "rule": self.TAROT_RULE.format(
                        limit=self.TAROT_DAILY_DRAWS)}
        if random_pick:
            card = entertainment.tarot_deck()[
                random.SystemRandom().randrange(
                    len(entertainment.tarot_deck()))]
        else:
            card = entertainment.tarot_card(
                int(card_id)) if card_id is not None else None
            if card is None:
                raise ValueError("Неизвестная карта — выберите из колоды")
        self._fun_add("tarot", today.isoformat(), {"card_id": card["id"]})
        return {"ok": True, "card": card, "day": today.isoformat(),
                "draws_today": used + 1, "remaining": remaining - 1,
                "rule": self.TAROT_RULE.format(
                    limit=self.TAROT_DAILY_DRAWS)}

    def dice_roll(self, sides: int = entertainment.DICE_DEFAULT
                  ) -> dict[str, Any]:
        """Бросок кубика dN; дневной лимит DICE_DAILY_ROLLS общий
        для всех типов кубиков."""
        today = date.today()
        used = len(self._fun_rows("dice", today.isoformat()))
        remaining = self.DICE_DAILY_ROLLS - used
        if remaining <= 0:
            return {"ok": False, "limited": True, "remaining": 0,
                    "rule": self.DICE_RULE.format(
                        limit=self.DICE_DAILY_ROLLS)}
        value = entertainment.roll_dice(int(sides))
        self._fun_add("dice", today.isoformat(),
                      {"sides": int(sides), "value": value})
        return {"ok": True, "sides": int(sides), "value": value,
                "day": today.isoformat(), "rolls_today": used + 1,
                "remaining": remaining - 1,
                "rule": self.DICE_RULE.format(
                    limit=self.DICE_DAILY_ROLLS)}

    # ------------------------------------------------------------------
    # Адаптация и сброс
    # ------------------------------------------------------------------

    def adaptation_snapshot(self) -> dict[str, Any]:
        theta = self.bandit.theta()
        return {
            "initial": self.adaptation.initial(),
            "current": self.adaptation.get_all(),
            "journal": [
                {"ts": e.ts, "name": e.name, "old_value": e.old_value,
                 "new_value": e.new_value, "signal": e.signal}
                for e in self.adaptation.journal(limit=300)],
            "bandit": {
                "alpha": self.bandit.alpha,
                "features": BANDIT_FEATURES,
                "labels": FEATURE_LABELS,
                "weights": [{"feature": f, "label": FEATURE_LABELS.get(f, f),
                             "theta": round(theta[f], 4)}
                            for f in BANDIT_FEATURES],
            },
            "habits": self.habits.list(),
            "memory": [{"text": r.text, "type": r.type, "ts": r.ts}
                       for r in self.memory.last(20)],
        }

    def reset_adaptation(self) -> dict[str, Any]:
        """Сброс весов бандита и скалярных параметров к начальным."""
        self.bandit.reset()
        self._meta_set("bandit", json.dumps(self.bandit.state()))
        self.adaptation.reset(signal="сброс адаптации через UI")
        return {"ok": True, "current": self.adaptation.get_all()}


def _action_label(action: str) -> str:
    return {"like": "лайк новости", "dislike": "дизлайк новости",
            "read": "новость прочитана", "hide": "новость скрыта"}[action]
