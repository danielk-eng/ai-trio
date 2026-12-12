"""Загрузка RSS/Atom-лент и OPML. Парсинг — в core/feedparse.py (общий)."""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from core.feedparse import (  # noqa: F401  (re-export для apps/tests)
    Article, SUMMARY_MAX, strip_html, truncate_text, parse_date,
    parse_feed, feed_title, normalize_title, title_signature,
    titles_similar)

FIXTURES = Path(__file__).parent / "fixtures"
DEMO_FEED = FIXTURES / "demo_news.xml"


# ----------------------------------------------------------------------
# OPML (стандартный outline-XML для переноса подписок между ридерами)
# ----------------------------------------------------------------------

def export_opml(sources: list[dict[str, str]],
                title: str = "planner feeds") -> str:
    """Список источников {name, url} → OPML-документ."""
    opml = ET.Element("opml", {"version": "2.0"})
    head = ET.SubElement(opml, "head")
    ET.SubElement(head, "title").text = title
    body = ET.SubElement(opml, "body")
    for s in sources:
        ET.SubElement(body, "outline", {
            "text": s["name"], "title": s["name"],
            "type": "rss", "xmlUrl": s["url"]})
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(opml, encoding="unicode"))


def parse_opml(data: bytes | str) -> list[dict[str, str]]:
    """OPML → [{name, url}]: берёт outline-узлы с xmlUrl (в т.ч. вложенные
    в папки)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    root = ET.fromstring(data)
    out = []
    for o in root.iter("outline"):
        url = o.get("xmlUrl") or o.get("xmlurl") or o.get("url")
        if not url:
            continue
        name = (o.get("text") or o.get("title") or "").strip()
        out.append({"name": name or url, "url": url.strip()})
    return out


def load_demo_articles() -> list[Article]:
    """Демо-набор новостей из фикстуры (офлайн-фолбэк)."""
    try:
        return parse_feed(DEMO_FEED.read_bytes(), source="Демо")
    except (OSError, ET.ParseError):
        return []


async def fetch_sources(
    sources: list[dict[str, str]],
    timeout: float = 10.0,
) -> tuple[list[Article], dict[str, str]]:
    """Параллельно скачивает все ленты. (статьи, {источник: ошибка})."""
    async def _one(http: httpx.AsyncClient, s: dict[str, str]):
        try:
            resp = await http.get(s["url"])
            resp.raise_for_status()
            return parse_feed(resp.content, source=s["name"]), None
        except Exception as e:  # сеть, статус, битый XML — всё в errors
            return [], str(e)[:200]

    articles: list[Article] = []
    errors: dict[str, str] = {}
    async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout), follow_redirects=True,
            headers={"User-Agent": "ai-trio-planner/1.0"}) as http:
        results = await asyncio.gather(*(_one(http, s) for s in sources))
    for s, (arts, err) in zip(sources, results):
        articles.extend(arts)
        if err:
            errors[s["name"]] = err
    return articles, errors


async def fetch_feed(url: str, timeout: float = 10.0
                     ) -> tuple[str, list[Article], str | None]:
    """Пробный fetch одной ленты для валидации при добавлении.
    Возвращает (название ленты, статьи, ошибка|None)."""
    try:
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout), follow_redirects=True,
                headers={"User-Agent": "ai-trio-planner/1.0"}) as http:
            resp = await http.get(url)
            resp.raise_for_status()
        title = feed_title(resp.content) or url
        return title, parse_feed(resp.content, source=title), None
    except Exception as e:  # сеть, статус, битый XML — всё в ошибку
        return "", [], str(e)[:200]
