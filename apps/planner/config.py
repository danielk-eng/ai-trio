"""Конфигурация приложения planner: RSS-источники и параметры ленты."""

from __future__ import annotations

# Бесплатные RSS-ленты: русскоязычные и англоязычные.
# Список можно менять — имена источников участвуют в признаках бандита,
# поэтому при изменении списка бандит начнёт обучение заново.
RSS_SOURCES: list[dict[str, str]] = [
    {"name": "РИА Новости",
     "url": "https://ria.ru/export/rss2/archive/index.xml"},
    {"name": "Лента.ру",
     "url": "https://lenta.ru/rss"},
    {"name": "ТАСС",
     "url": "https://tass.ru/rss/v2.xml"},
    {"name": "Хабр",
     "url": "https://habr.com/ru/rss/all/all/"},
    {"name": "BBC News",
     "url": "https://feeds.bbci.co.uk/news/rss.xml"},
    {"name": "Hacker News",
     "url": "https://news.ycombinator.com/rss"},
]

FEED_INTERVAL_MIN = 15        # как часто обновлять кэш лент
FEED_TIMEOUT_SEC = 10.0       # таймаут на один источник
ARTICLE_MAX = 300             # сколько статей держать в кэше
ARTICLE_FEED_SIZE = 60        # сколько показывать в ленте
