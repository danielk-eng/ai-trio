"""Лента новостей города/страны персонажа.

Источник — Google News RSS (бесплатно, без ключа): поиск по городу
персонажа с русской локалью. Разбор ленты переиспользует парсер
apps.planner.feeds (RSS 2.0 + Atom). Кэш и персистентность — в SQLite
движка (таблица news); обновление по TTL или лениво при обращении.
Без сети — демо-новости с пометкой demo.
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Any

import httpx

from core.feedparse import parse_feed

GOOGLE_RSS = "https://news.google.com/rss/search"
FETCH_TIMEOUT = 8.0
USER_AGENT = "ai-trio-companion/1.0 (+city-news)"
MAX_ITEMS = 30


def google_news_url(query: str, *, hl: str = "ru", gl: str = "RU",
                    ceid: str = "RU:ru") -> str:
    """URL поиска Google News RSS по запросу (город/страна)."""
    return (f"{GOOGLE_RSS}?q={urllib.parse.quote(query)}"
            f"&hl={hl}&gl={gl}&ceid={ceid}")


def clean_title(title: str, source: str = "") -> str:
    """У Google News заголовок вида «Новость — Издание»: срезаем хвост,
    если он совпадает с именем источника."""
    t = (title or "").strip()
    src = (source or "").strip()
    if src:
        for sep in (" - ", " — ", " – "):
            suf = sep + src
            if t.lower().endswith(suf.lower()):
                t = t[: -len(suf)]
                break
    return t.strip() or (title or "").strip()


# Демо-лента для офлайн-режима: те же поля, что у реальных статей.
DEMO_NEWS: list[dict[str, Any]] = [
    {
        "title": "В центре города открыли обновлённую набережную",
        "source": "Городские новости",
        "link": "",
        "summary": "После ремонта появились новые зоны отдыха и "
                   "велосипедные дорожки.",
    },
    {
        "title": "Мэрия объявила о программе поддержки локальных "
                 "предпринимателей",
        "source": "Городская газета",
        "link": "",
        "summary": "Субсидии и бесплатные консультации для малого "
                   "бизнеса.",
    },
    {
        "title": "В парке у дома высадили новую аллею деревьев",
        "source": "Экология города",
        "link": "",
        "summary": "Волонтёры планируют высадить ещё сотню саженцев "
                   "осенью.",
    },
    {
        "title": "Фестиваль уличной музыки пройдёт в субботу",
        "source": "Афиша города",
        "link": "",
        "summary": "На главной площади выступят локальные группы, "
                   "вход свободный.",
    },
    {
        "title": "В городе запустили новые маршруты общественного "
                 "транспорта",
        "source": "Транспорт today",
        "link": "",
        "summary": "Два новых маршрута свяжут спальные районы с "
                   "центром.",
    },
]


async def fetch_google_news(query: str,
                            timeout: float = FETCH_TIMEOUT
                            ) -> list[dict[str, Any]]:
    """Скачивает и разбирает ленту Google News по запросу.

    Возвращает список {guid, title, link, source, summary, published}.
    Бросает исключение при сетевой ошибке/невалидном ответе —
    обработка фолбэков на стороне движка.
    """
    url = google_news_url(query)
    async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout), follow_redirects=True,
            headers={"User-Agent": USER_AGENT}) as http:
        resp = await http.get(url)
        resp.raise_for_status()
    arts = parse_feed(resp.content, source="Google News")
    out: list[dict[str, Any]] = []
    for a in arts[:MAX_ITEMS]:
        out.append({
            "guid": a.guid,
            "title": clean_title(a.title, a.source),
            "link": a.link,
            "source": a.source or "Google News",
            "summary": a.summary,
            "published": a.published or time.time(),
        })
    return out


def demo_items(now: float | None = None, limit: int = MAX_ITEMS
               ) -> list[dict[str, Any]]:
    """Демо-новости с пометкой demo=1 (офлайн-фолбэк)."""
    now = time.time() if now is None else now
    return [{**d, "ts": now - i * 3600, "demo": True}
            for i, d in enumerate(DEMO_NEWS[:limit])]
