"""Тесты RSS-парсера на фикстурах и демо-фолбэка."""

import xml.etree.ElementTree as ET

import pytest

from apps.planner import feeds
from apps.planner.feeds import load_demo_articles, parse_feed
from apps.planner.topics import detect_topic


def test_demo_fixture_parses():
    arts = parse_feed(feeds.DEMO_FEED.read_bytes(), source="Демо")
    assert len(arts) == 12
    a = arts[0]
    assert a.title.startswith("Учёные")
    assert a.source == "Хабр"          # <source> в item переопределяет ленту
    assert a.published > 0
    assert "наук" in a.categories[0] or a.categories == ["наука"]
    assert a.guid.startswith("Хабр|")


def test_parse_rss_minimal():
    xml = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item><title>Заголовок &amp;amp; теги</title>
        <link>https://x/1</link><guid>g1</guid>
        <pubDate>Wed, 09 Dec 2026 12:00:00 +0300</pubDate>
        <description>&lt;p&gt;Текст &lt;b&gt;аннотации&lt;/b&gt;&lt;/p&gt;</description>
      </item>
      <item><title></title><guid>skip-me</guid></item>
    </channel></rss>"""
    arts = parse_feed(xml, source="Тест")
    assert len(arts) == 1
    assert arts[0].source == "Тест"
    assert "<b>" not in arts[0].summary and "Текст" in arts[0].summary
    assert arts[0].published > 0


def test_parse_atom():
    xml = """<?xml version="1.0"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Atom item</title>
        <id>urn:1</id>
        <link rel="alternate" href="https://x/atom1"/>
        <updated>2026-12-08T10:00:00Z</updated>
        <summary>Summary &lt;i&gt;html&lt;/i&gt;</summary>
      </entry>
    </feed>"""
    arts = parse_feed(xml, source="AtomFeed")
    assert len(arts) == 1
    assert arts[0].title == "Atom item"
    assert arts[0].link == "https://x/atom1"
    assert arts[0].published > 0
    assert "html" in arts[0].summary and "<i>" not in arts[0].summary


def test_load_demo_articles():
    arts = load_demo_articles()
    assert len(arts) == 12
    sources = {a.source for a in arts}
    assert "Хабр" in sources and "BBC News" in sources


def test_topics_detect():
    assert detect_topic("Учёные исследовали нейросеть", "") == "наука"
    assert detect_topic("Центробанк поднял ставку", "инфляция рынок") == "экономика"
    assert detect_topic("Random words nothing", "") == "прочее"


def test_bad_xml_raises():
    with pytest.raises(ET.ParseError):
        parse_feed(b"<not xml", source="x")
