"""Тесты эволюционирующего профиля собеседника:
накопление тем/стиля, ручные правки, журнал сигналов,
экспорт/импорт, влияние на промпт."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from apps.companion.app import create_app
from apps.companion import profile as prof


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        monkeypatch.setattr(
            app.state.engine, "_asleep", lambda ts=None: False)
        yield c


# ----------------------------------------------------------------------
# 1. Накопление профиля
# ----------------------------------------------------------------------

def test_profile_accumulates_topics_and_style(client):
    for _ in range(4):
        client.post("/api/chat", json={
            "text": "ты знаешь, я обожаю кошек"})
    data = client.get("/api/profile").json()
    summary = data["summary"]
    assert summary["messages"] >= 4
    topics = [t["topic"] for t in summary["topics"]]
    assert any("кош" in t for t in topics), topics
    # стиль: короткие неформальные сообщения на «ты»
    assert summary["style"]["ty_rate"] > 0.5
    assert summary["style"]["short_rate"] > 0.5


def test_profile_learn_unit():
    p = prof.empty_profile()
    for i in range(6):
        prof.learn(p, "привет)) расскажи про космос и звёзды", ts=1000 + i)
    topics = prof.topic_list(p)
    assert topics and topics[0]["count"] >= 6
    assert p["learned"]["style"]["laughter_rate"] > 0.5
    # директивы появляются после >=5 сообщений
    dirs = prof.style_directives(p)
    assert any("кратко" in d or "космос" in d or "звёзд" in d
               for d in dirs) or any("темы" in d for d in dirs)


def test_profile_directives_short_style():
    p = prof.empty_profile()
    for i in range(6):
        prof.learn(p, "ок", ts=1000 + i)
    dirs = " ".join(prof.style_directives(p))
    assert "отвечай кратко" in dirs


# ----------------------------------------------------------------------
# 2. Влияние на поведение
# ----------------------------------------------------------------------

def test_journal_gets_topic_and_style_signals(client):
    client.post("/api/chat", json={"text": "расскажи про "})
    # используем русские темы — надёжнее для content_words
    client.post("/api/chat", json={"text": "я люблю астрономию и телескопы"})
    ad = client.get("/api/adaptation").json()
    names = [e["name"] for e in ad["journal"]]
    assert any(n.startswith("topic:") for n in names), names
    assert any(n.startswith("style:") for n in names), names
    current = ad["current"]
    assert "style:brevity" in current
    assert "style:emoji" in current
    assert "style:humor" in current


def test_style_brevity_affects_prompt(client):
    engine = client.app.state.engine
    # короткие сообщения → style:brevity растёт → hint «кратко»
    for _ in range(8):
        client.post("/api/chat", json={"text": "да"})
    prompt = engine.build_system_prompt([])
    assert "отвечай кратко" in prompt


def test_profile_topics_in_system_prompt(client):
    client.post("/api/chat", json={
        "text": "я обожаю акварель и рисую акварелью каждый вечер"})
    prompt = client.app.state.engine.build_system_prompt([])
    assert "акварел" in prompt


def test_offline_reply_uses_profile_topic(client):
    # после накопления темы «акварель» офлайн-движок может вернуть её
    # в follow-up («что нового в теме…») — проверяем, что строка темы
    # попадает в промпт в парсируемом виде.
    client.post("/api/chat", json={
        "text": "я рисую акварелью и люблю акварельные краски"})
    prompt = client.app.state.engine.build_system_prompt([])
    assert "Любимая тема собеседника" in prompt


# ----------------------------------------------------------------------
# 3. Ручной профиль
# ----------------------------------------------------------------------

def test_manual_profile_save_and_validate(client):
    r = client.put("/api/profile", json={
        "topics": ["гитара", "походы"],
        "style_hint": "отвечай коротко и с юмором",
        "notes": "любит длинные разговоры",
    })
    assert r.status_code == 200
    manual = r.json()["profile"]["manual"]
    assert manual["topics"] == ["гитара", "походы"]
    assert manual["style_hint"].startswith("отвечай")

    # невалидные payload → 400
    assert client.put("/api/profile",
                      json={"topics": "не список"}).status_code == 400
    assert client.put("/api/profile",
                      json={"style_hint": 42}).status_code == 400
    assert client.put("/api/profile",
                      json={"topics": ["x" * 100]}).status_code == 400
    assert client.put("/api/profile", json="строка").status_code in (400, 422)


def test_manual_topics_merge_with_learned(client):
    client.put("/api/profile", json={"topics": ["гитара"]})
    client.post("/api/chat", json={"text": "люблю астрономию и звёзды"})
    summary = client.get("/api/profile").json()["summary"]
    # ручная тема в effective topics → попадает в промпт
    prompt = client.app.state.engine.build_system_prompt([])
    assert "гитара" in prompt


def test_reset_learned_keeps_manual(client):
    client.put("/api/profile", json={"topics": ["гитара"]})
    client.post("/api/chat", json={"text": "люблю астрономию и звёзды"})
    r = client.post("/api/profile/reset-learned")
    assert r.status_code == 200
    prof_data = r.json()
    assert prof_data["profile"]["manual"]["topics"] == ["гитара"]
    assert prof_data["profile"]["learned"]["messages"] == 0
    assert prof_data["summary"]["topics"] == []


# ----------------------------------------------------------------------
# 4. Экспорт / импорт
# ----------------------------------------------------------------------

def test_export_import_includes_profile(client):
    client.post("/api/chat", json={"text": "люблю астрономию и звёзды"})
    client.put("/api/profile", json={"topics": ["гитара"]})
    exported = client.get("/api/export").json()
    assert "user_profile" in exported
    assert exported["user_profile"]["manual"]["topics"] == ["гитара"]

    client.post("/api/reset")
    assert client.get("/api/profile").json()["summary"]["messages"] == 0

    blob = json.loads(json.dumps(exported))
    r = client.post("/api/import", json=blob)
    assert r.status_code == 200
    assert r.json()["imported"].get("profile") == 1
    got = client.get("/api/profile").json()
    assert got["profile"]["manual"]["topics"] == ["гитара"]
    assert got["summary"]["messages"] >= 1
    assert got["summary"]["topics"]


def test_import_profile_wrong_type_rejected(client):
    exported = client.get("/api/export").json()
    exported["user_profile"] = "не объект"
    assert client.post("/api/import", json=exported).status_code == 400
