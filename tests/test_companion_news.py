"""Тесты: новости города (RSS/кэш/демо), друзья в пресетах и экспорте,
истории с развитием, сохранность переписки при сбое LLM."""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from apps.companion import life, news
from apps.companion.app import create_app
from apps.companion.engine import CompanionEngine
from core.llm import LLMError


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        monkeypatch.setattr(
            app.state.engine, "_asleep", lambda ts=None: False)
        yield c


# ----------------------------------------------------------------------
# Новости: URL, парсинг заголовков, демо-фолбэк
# ----------------------------------------------------------------------

def test_google_news_url():
    url = news.google_news_url("Новосибирск")
    assert url.startswith(news.GOOGLE_RSS)
    assert "q=" in url and "hl=ru" in url and "gl=RU" in url
    assert "%D0%9D" in url  # кириллица закодирована


def test_clean_title_strips_source():
    assert news.clean_title("Набережную открыли - Городские новости",
                            "Городские новости") == "Набережную открыли"
    assert news.clean_title("Обычный - заголовок", "Другой источник") \
        == "Обычный - заголовок"


def test_city_news_offline_demo(client):
    r = client.get("/api/city-news")
    assert r.status_code == 200
    data = r.json()
    assert data["items"], "ожидалась демо-лента в офлайн-режиме"
    assert all(i["demo"] for i in data["items"])
    assert all("title" in i and "source" in i for i in data["items"])


def test_news_items_persist_across_reads(client):
    engine = client.app.state.engine
    first = engine.news_items(5)
    assert first
    # повторное чтение без refresh — те же демо-элементы, БД не меняется
    assert [i["title"] for i in engine.news_items(5)] == \
        [i["title"] for i in first]


def test_refresh_caches_real_feed(tmp_path, monkeypatch):
    """При «онлайн»-LLM fetch идёт в кэш и не дёргается по TTL."""
    calls = []

    async def fake_fetch(query):
        calls.append(query)
        return [{"guid": f"g{i}", "title": f"Новость {i}",
                 "link": f"https://example.com/{i}",
                 "source": "Тест", "summary": "тест",
                 "published": time.time() - i}
                for i in range(3)]

    monkeypatch.setattr(news, "fetch_google_news", fake_fetch)

    class OnlineLLM:
        offline = False

        async def chat(self, *a, **kw):
            raise LLMError("нет")

        async def chat_stream(self, *a, **kw):
            return
            yield ""

    engine = CompanionEngine(tmp_path / "data", llm=OnlineLLM())
    engine.persona.city = "Новосибирск"
    engine.persona.country = "Россия"
    engine.save_persona(engine.persona)

    items = asyncio.run(engine.refresh_city_news(force=True))
    assert calls == ["Новосибирск"]
    assert len(items) == 3
    assert not any(i.get("demo") for i in items)
    assert items[0]["link"].startswith("https://")

    # Второй вызов в пределах TTL — сеть не трогаем.
    items2 = asyncio.run(engine.refresh_city_news())
    assert calls == ["Новосибирск"]
    assert len(items2) == 3

    # Персистентность: новый engine на той же БД видит кэш.
    engine2 = CompanionEngine(tmp_path / "data", llm=OnlineLLM())
    engine2.persona.city = "Новосибирск"
    engine2.persona.country = "Россия"
    engine2.save_persona(engine2.persona)
    assert len(engine2.news_items(10)) == 3


def test_refresh_fallback_to_country(tmp_path, monkeypatch):
    """Город не задан → запрос по стране; городской фид пуст → страна."""
    calls = []

    async def fake_fetch(query):
        calls.append(query)
        return [] if query == "Малыйгород" else [
            {"guid": "g1", "title": "Страновая", "link": "",
             "source": "S", "summary": "", "published": time.time()}]

    monkeypatch.setattr(news, "fetch_google_news", fake_fetch)

    class OnlineLLM:
        offline = False

        async def chat(self, *a, **kw):
            raise LLMError("нет")

        async def chat_stream(self, *a, **kw):
            return
            yield ""

    engine = CompanionEngine(tmp_path / "data", llm=OnlineLLM())
    engine.persona.city = "Малыйгород"
    engine.persona.country = "Россия"
    engine.save_persona(engine.persona)
    asyncio.run(engine.refresh_city_news(force=True))
    assert calls == ["Малыйгород", "Россия"]


# ----------------------------------------------------------------------
# Чат: новостные запросы и карточки
# ----------------------------------------------------------------------

def test_chat_news_intent_returns_cards(client):
    r = client.post("/api/chat", json={"text": "что нового в городе?"})
    data = r.json()
    assert data["reply"]
    assert data["news"], "ожидались карточки новостей в ответе"
    assert "«" in data["reply"] or "новост" in data["reply"].lower()
    # карточки сохранились в истории
    msgs = client.get("/api/messages").json()["messages"]
    with_news = [m for m in msgs if m.get("news")]
    assert with_news, "новости не сохранились в сообщении"
    items = json.loads(with_news[-1]["news"])
    assert items and "title" in items[0]


def test_chat_regular_message_no_news_cards(client):
    r = client.post("/api/chat", json={"text": "привет, как дела"})
    assert r.json()["news"] == []


# ----------------------------------------------------------------------
# Друзья: пресеты, промпт, экспорт
# ----------------------------------------------------------------------

def test_presets_have_friends_and_city():
    from apps.companion import presets
    for p in presets.PRESETS:
        card = presets.persona_for(p["id"])
        assert card.city, f"{p['id']}: нет города"
        assert card.country, f"{p['id']}: нет страны"
        assert 2 <= len(card.friends) <= 3, \
            f"{p['id']}: друзей {len(card.friends)}"
        for f in card.friends:
            assert f["name"] and f["role"] and f["relation"]


def test_friends_in_export(client):
    client.post("/api/persona/select",
                json={"id": "teo", "keep_memory": False})
    exported = client.get("/api/export").json()
    friends = exported["persona"]["friends"]
    assert len(friends) == 3
    assert any(f["name"] == "Марк" for f in friends)
    # город тоже в экспорте
    assert exported["persona"]["city"] == "Казань"


def test_persona_update_city_friends(client):
    r = client.put("/api/persona", json={
        "city": "Новосибирск", "country": "Россия",
        "friends": [{"name": "Боб", "role": "коллега",
                     "relation": "приятель"}]})
    p = r.json()["persona"]
    assert p["city"] == "Новосибирск"
    assert p["friends"] == [{"name": "Боб", "role": "коллега",
                             "relation": "приятель"}]
    # и в state
    assert client.get("/api/state").json()["persona"]["city"] == \
        "Новосибирск"


def test_friends_mentioned_in_prompt(client):
    client.post("/api/persona/select",
                json={"id": "teo", "keep_memory": False})
    engine = client.app.state.engine
    prompt = engine.build_system_prompt([])
    assert "Марк" in prompt and "Друзья" in prompt
    assert "Казань" in prompt


# ----------------------------------------------------------------------
# Истории: детерминизм и развитие
# ----------------------------------------------------------------------

def test_story_chain_three_days():
    """История живёт 3 дня: начало → развитие → финал, детерминированно."""
    # найдём день-завязку в ближайшие 30 дней
    now = time.time()
    start_ts = None
    for i in range(30):
        ts = now + i * 86400
        st = life.story_for_day(ts)
        if st and st["stage"] == 0:
            start_ts = ts
            break
    assert start_ts is not None
    stages = [life.story_for_day(start_ts + d * 86400)["stage"]
              for d in range(3)]
    assert stages == [0, 1, 2]
    # тот же день — тот же результат (детерминизм)
    assert life.story_for_day(start_ts) == life.story_for_day(start_ts)


def test_daily_story_check_adds_memory_and_message(client):
    engine = client.app.state.engine
    engine.persona.friends = [
        {"name": "Марк", "role": "приятель", "relation": "друг"}]
    engine.save_persona(engine.persona)
    engine._meta_set("story_day", "")
    client.post("/api/tick")
    mem = client.get("/api/memory").json()["memory"]
    friend_names = [f["name"] for f in engine.persona.friends]
    life_texts = [m["text"] for m in mem if "[жизнь]" in m["text"]]
    assert life_texts
    # у дефолтной Миры есть друзья — сегодня должна быть новость о друге
    assert any(any(n in t for n in friend_names) for t in life_texts)
    # повторный tick в тот же день — без дублей
    n_before = len(life_texts)
    client.post("/api/tick")
    mem2 = client.get("/api/memory").json()["memory"]
    assert len([m for m in mem2 if "[жизнь]" in m["text"]]) == n_before


def test_story_does_not_contradict(tmp_path):
    """Одна и та же дата даёт один и тот же сюжет — истории
    не «переизобретаются» между запусками."""
    ts = time.time()
    s1 = life.story_for_day(ts)
    s2 = life.story_for_day(ts)
    assert s1 == s2
    if s1:
        assert life.story_text(s1) == life.story_text(s2)


# ----------------------------------------------------------------------
# Сбой LLM: переписка не теряется
# ----------------------------------------------------------------------

class FailingLLM:
    offline = False

    async def chat(self, messages, **kw):
        raise LLMError("cloud.ru недоступен")

    async def chat_stream(self, messages, **kw):
        raise LLMError("cloud.ru недоступен")
        yield ""


def _offline_fetch(monkeypatch):
    async def fake_fetch(query):
        return []
    monkeypatch.setattr(news, "fetch_google_news", fake_fetch)


def test_messages_survive_llm_failure(tmp_path, monkeypatch):
    _offline_fetch(monkeypatch)
    engine = CompanionEngine(tmp_path / "data", llm=FailingLLM())
    engine._asleep = lambda ts=None: False   # тест не ночью
    engine._meta_set("last_slot",
                     str(time.time() // life.HOUR * life.HOUR))
    out = asyncio.run(engine.handle_message("привет, я тут"))
    assert out["reply"]
    assert out["offline"] is True
    msgs = engine.history()
    roles = [m["role"] for m in msgs]
    assert "user" in roles and "character" in roles
    assert any(m["text"] == "привет, я тут" for m in msgs
               if m["role"] == "user")
    # и в памяти диалог сохранён
    mem = engine.memory.all(limit=50)
    assert any("привет, я тут" in r.text for r in mem)


def test_stream_survives_llm_failure(tmp_path, monkeypatch):
    _offline_fetch(monkeypatch)
    engine = CompanionEngine(tmp_path / "data", llm=FailingLLM())
    engine._asleep = lambda ts=None: False   # тест не ночью
    engine._meta_set("last_slot",
                     str(time.time() // life.HOUR * life.HOUR))

    async def collect():
        return [ev async for ev in engine.stream_reply("ты на связи?")]

    events = asyncio.run(collect())
    assert any(e.get("type") == "done" for e in events)
    done = [e for e in events if e.get("type") == "done"][0]
    assert done["reply"]
    assert any(m["role"] == "user" for m in engine.history())
