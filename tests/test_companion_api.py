"""API-тесты приложения companion через TestClient в офлайн-режиме."""

import time

import pytest
from fastapi.testclient import TestClient

from apps.companion.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        yield c


def test_health_offline(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["llm"]["offline"] is True
    assert r.json()["llm"]["model"] == "offline-stub"


def test_state(client):
    r = client.get("/api/state")
    assert r.status_code == 200
    s = r.json()
    assert s["persona"]["name"]
    assert "label" in s["emotion"]
    assert s["activity"]["label"]


def test_chat_roundtrip_and_fact_in_memory(client):
    r = client.post("/api/chat", json={"text": "Привет! Меня зовут Аня, я люблю кошек"})
    assert r.status_code == 200
    data = r.json()
    assert data["reply"]
    assert data["offline"] is True
    assert "emotion" in data

    mem = client.get("/api/memory").json()["memory"]
    texts = [m["text"] for m in mem]
    assert any("зовут Аня" in t for t in texts)
    assert any("кошек" in t for t in texts)


def test_chat_writes_adaptation_journal(client):
    client.post("/api/chat", json={"text": "Какой чудесный день, я так счастлива!"})
    ad = client.get("/api/adaptation").json()
    assert ad["journal"], "журнал адаптации должен писаться"
    assert ad["current"]["relationship_level"] > ad["initial"]["relationship_level"]


def test_adaptation_reset(client):
    client.post("/api/chat", json={"text": "привет"})
    before = client.get("/api/adaptation").json()["current"]
    client.post("/api/adaptation/reset")
    after = client.get("/api/adaptation").json()
    assert after["current"]["relationship_level"] < before["relationship_level"]
    assert after["current"]["relationship_level"] == \
        after["initial"]["relationship_level"]


def test_persona_update_affects_state(client):
    r = client.put("/api/persona", json={"name": "Тест", "traits": {"humor": 0.95}})
    assert r.status_code == 200
    s = client.get("/api/state").json()
    assert s["persona"]["name"] == "Тест"
    assert s["persona"]["traits"]["humor"] == 0.95


def test_messages_history(client):
    client.post("/api/chat", json={"text": "привет"})
    msgs = client.get("/api/messages").json()["messages"]
    roles = {m["role"] for m in msgs}
    assert "user" in roles and "character" in roles


def test_tick_generates_life(client, tmp_path):
    # Отматываем last_slot назад, чтобы догонка сгенерировала события
    engine = client.app.state.engine
    engine._meta_set("last_slot", str(time.time() - 10 * 3600))
    r = client.post("/api/tick")
    assert r.status_code == 200
    mem = client.get("/api/memory").json()["memory"]
    assert any(m["type"] == "life" for m in mem)


def test_full_reset(client):
    client.post("/api/chat", json={"text": "привет, как дела?"})
    client.post("/api/reset")
    assert client.get("/api/memory").json()["memory"] == []
    assert client.get("/api/messages").json()["messages"] == []
    ad = client.get("/api/adaptation").json()
    assert ad["current"]["relationship_level"] == ad["initial"]["relationship_level"]


def test_stream_endpoint(client):
    with client.stream("POST", "/api/chat/stream",
                       json={"text": "привет"}) as resp:
        assert resp.status_code == 200
        body = b"".join(resp.iter_bytes()).decode()
    assert "data:" in body
    assert '"type": "delta"' in body or '"type":"delta"' in body
    assert '"type": "done"' in body or '"type":"done"' in body


# ----------------------------------------------------------------------
# Демо-контент первого запуска
# ----------------------------------------------------------------------

def test_demo_seed_marks_and_greeting(client):
    s = client.get("/api/state").json()
    assert s["demo"] is True

    mem = client.get("/api/memory").json()["memory"]
    demo = [m for m in mem if m["type"] == "demo"]
    assert len(demo) >= 4, "демо: события жизни + записи о себе"
    assert any("[жизнь]" in m["text"] for m in demo)

    # персонаж здоровается первым осмысленным сообщением
    pending = client.get("/api/messages/pending").json()["messages"]
    assert pending and "Привет" in pending[0]["text"]
    assert s["persona"]["name"] in pending[0]["text"]


def test_demo_removed_by_full_reset(client):
    client.post("/api/reset")
    s = client.get("/api/state").json()
    assert s["demo"] is False
    assert client.get("/api/memory").json()["memory"] == []
    assert client.get("/api/messages").json()["messages"] == []


def test_demo_not_reseeded_after_reset(tmp_path):
    d = tmp_path / "data_demo_off"
    with TestClient(create_app(data_dir=d)) as c:
        c.post("/api/reset")
        assert c.get("/api/state").json()["demo"] is False
    with TestClient(create_app(data_dir=d)) as c2:
        assert c2.get("/api/state").json()["demo"] is False
        assert c2.get("/api/memory").json()["memory"] == []
