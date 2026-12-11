"""Тесты новых фич companion: баблы, follow-up, дневник, вехи,
карточка пользователя, закрепление, галерея, сон, экспорт/импорт."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from apps.companion.app import create_app
from apps.companion.engine import split_bubbles, bubble_delay


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        # Тесты дневного сценария — персонаж не спит, кроме тестов сна.
        monkeypatch.setattr(
            app.state.engine, "_asleep", lambda ts=None: False)
        yield c


# ----------------------------------------------------------------------
# 1. Человеческая печать: баблы
# ----------------------------------------------------------------------

def test_split_bubbles_long_reply():
    reply = ("Первое предложение достаточно длинное. "
             "Второе предложение тоже неплохо. "
             "Третье про что-то ещё. Четвёртое завершает мысль.")
    bubbles = split_bubbles(reply)
    assert 2 <= len(bubbles) <= 4
    assert " ".join(bubbles) == reply


def test_split_bubbles_short_reply():
    assert split_bubbles("Коротко.") == ["Коротко."]


def test_chat_returns_bubbles(client):
    r = client.post("/api/chat", json={
        "text": "Привет! Меня зовут Аня, я люблю кошек"})
    data = r.json()
    assert 1 <= len(data["bubbles"]) <= 4
    # баблы записаны в историю отдельными сообщениями
    msgs = client.get("/api/messages").json()["messages"]
    char_msgs = [m for m in msgs if m["role"] == "character"]
    assert len(char_msgs) >= len(data["bubbles"]) - 1


def test_stream_emits_bubbles(client):
    with client.stream("POST", "/api/chat/stream",
                       json={"text": "привет"}) as resp:
        body = b"".join(resp.iter_bytes()).decode()
    assert '"type": "done"' in body
    assert '"type": "bubble"' in body


# ----------------------------------------------------------------------
# 2. Follow-up при молчании
# ----------------------------------------------------------------------

def test_followup_after_silence(client):
    engine = client.app.state.engine
    client.post("/api/chat", json={"text": "привет"})
    engine.adaptation.set("relationship_level", 0.5, signal="тест")
    engine._meta_set("last_user_ts", str(time.time() - 3600))
    client.post("/api/tick")
    pending = client.get("/api/messages/pending").json()["messages"]
    fu = [m for m in pending if m["kind"] == "followup"]
    assert fu, "ожидалось follow-up сообщение после молчания"


def test_no_followup_low_relationship(client):
    engine = client.app.state.engine
    client.post("/api/chat", json={"text": "привет"})
    engine._meta_set("last_user_ts", str(time.time() - 3600))
    client.post("/api/tick")
    pending = client.get("/api/messages/pending").json()["messages"]
    assert not any(m["kind"] == "followup" for m in pending)


# ----------------------------------------------------------------------
# 3. Дневник персонажа
# ----------------------------------------------------------------------

def test_diary_entry_on_day_change(client):
    engine = client.app.state.engine
    yesterday_ts = time.time() - 86400
    yesterday = time.strftime("%Y-%m-%d", time.localtime(yesterday_ts))
    engine.memory.add("[жизнь] Тестовое событие дня (занятие: тест)",
                      type="life", importance=5, ts=yesterday_ts)
    engine._meta_set("diary_last_day", yesterday)
    client.post("/api/tick")
    diary = client.get("/api/diary").json()["diary"]
    assert len(diary) == 1
    assert diary[0]["day"] == yesterday
    assert "тестовое событие дня" in diary[0]["text"].lower()


# ----------------------------------------------------------------------
# 4. Вехи отношений
# ----------------------------------------------------------------------

def test_milestone_on_threshold(client):
    engine = client.app.state.engine
    engine.adaptation.set("relationship_level", 0.395, signal="тест")
    client.post("/api/chat", json={"text": "какой чудесный день!"})
    ad = client.get("/api/adaptation").json()
    assert any(m["threshold"] == 0.4 for m in ad["milestones"])
    pending = client.get("/api/messages/pending").json()["messages"]
    assert any(m["kind"] == "milestone" for m in pending)
    # повторное пересечение не дублирует веху
    client.post("/api/chat", json={"text": "и ещё один хороший день"})
    ad2 = client.get("/api/adaptation").json()
    assert len([m for m in ad2["milestones"]
                if m["threshold"] == 0.4]) == 1


def test_milestone_initial_threshold_fires(client):
    # Начальный relationship_level равен порогу 0.2 — раньше веха
    # никогда не срабатывала (old < threshold). Первое же сообщение
    # должно её зажечь.
    client.post("/api/chat", json={"text": "привет, это я"})
    ad = client.get("/api/adaptation").json()
    assert any(m["threshold"] == 0.2 for m in ad["milestones"])


# ----------------------------------------------------------------------
# 5. Карточка пользователя
# ----------------------------------------------------------------------

def test_user_card_autofill_and_edit(client):
    client.post("/api/chat", json={
        "text": "Меня зовут Аня, я люблю кошек, я работаю дизайнером"})
    card = client.get("/api/user-card").json()["user_card"]
    assert card["name"] == "Аня"
    assert any("кошек" in x for x in card["likes"])
    assert "дизайнером" in card["job"]

    r = client.put("/api/user-card", json={"name": "Анна"})
    assert r.json()["user_card"]["name"] == "Анна"
    # ручная правка не перезаписывается авто-фактами
    client.post("/api/chat", json={"text": "меня зовут Неанна"})
    assert client.get("/api/user-card").json()["user_card"]["name"] == "Анна"


def test_facts_extracted_without_explicit_ya(client):
    # «я» часто опускается: «живу в Казани», «а ещё люблю кофе» —
    # факты должны попадать в память и карточку, как обещает ответ.
    client.post("/api/chat", json={
        "text": "Я работаю дизайнером и живу в Казани, а ещё люблю кофе"})
    mem = client.get("/api/memory").json()["memory"]
    texts = " ".join(m["text"] for m in mem)
    assert "живёт в Казани" in texts
    assert "любит кофе" in texts
    card = client.get("/api/user-card").json()["user_card"]
    assert card["city"] == "Казани"
    assert any("кофе" in x for x in card["likes"])


# ----------------------------------------------------------------------
# 6. Закреплённые факты
# ----------------------------------------------------------------------

def test_pin_memory(client):
    client.post("/api/chat", json={"text": "я люблю тишину"})
    mem = client.get("/api/memory").json()["memory"]
    rec = next(m for m in mem if "тишину" in m["text"])
    r = client.post(f"/api/memory/{rec['id']}/pin", json={"pinned": True})
    assert r.json()["pinned"] is True
    mem2 = client.get("/api/memory").json()["memory"]
    rec2 = next(m for m in mem2 if m["id"] == rec["id"])
    assert rec2["pinned"] is True
    assert rec2["importance"] == 10
    # закреплённая запись всегда в контексте ретрива
    top = client.app.state.engine.memory.retrieve("совсем другая тема", k=2)
    assert any(r.pinned for r in top)


def test_pin_unknown_record(client):
    assert client.post("/api/memory/9999/pin",
                       json={"pinned": True}).status_code == 404


# ----------------------------------------------------------------------
# 7. Ночной сон
# ----------------------------------------------------------------------

def test_sleepy_reply_and_morning_recap(client, monkeypatch):
    engine = client.app.state.engine
    monkeypatch.setattr(engine, "_asleep", lambda ts=None: True)
    r = client.post("/api/chat", json={"text": "ты не спишь?"})
    data = r.json()
    assert data["reply"] and len(data["reply"]) < 200
    msgs = client.get("/api/messages").json()["messages"]
    # сонный ответ в логе (за ним может идти веха отношений — pending)
    assert any(m["kind"] == "sleepy" for m in msgs)
    # утро: персонаж проснулся и реагирует на ночное письмо
    monkeypatch.setattr(engine, "_asleep", lambda ts=None: False)
    client.post("/api/tick")
    pending = client.get("/api/messages/pending").json()["messages"]
    assert any(m["kind"] == "night" and "Доброе утро" in m["text"]
               for m in pending)


# ----------------------------------------------------------------------
# 8. Галерея персонажей
# ----------------------------------------------------------------------

def test_gallery_and_select(client):
    g = client.get("/api/persona/gallery").json()
    assert len(g["presets"]) >= 3
    ids = [p["id"] for p in g["presets"]]
    assert "teo" in ids
    client.post("/api/chat", json={"text": "привет"})
    r = client.post("/api/persona/select",
                    json={"id": "teo", "keep_memory": False})
    assert r.json()["persona"]["name"] == "Тео"
    # память диалогов очищена, новый персонаж поздоровался
    assert client.get("/api/messages").json()["messages"]
    mem = client.get("/api/memory").json()["memory"]
    assert not any(m["type"] == "dialog" for m in mem)


def test_select_keeps_memory(client):
    client.post("/api/chat", json={"text": "я люблю кошек"})
    client.post("/api/persona/select",
                json={"id": "ada", "keep_memory": True})
    mem = client.get("/api/memory").json()["memory"]
    assert any("кошек" in m["text"] for m in mem)


def test_select_unknown_preset(client):
    assert client.post("/api/persona/select",
                       json={"id": "unknown"}).status_code == 404


# ----------------------------------------------------------------------
# 9. Экспорт / импорт
# ----------------------------------------------------------------------

def test_export_import_roundtrip(client):
    client.post("/api/chat", json={
        "text": "Привет! Меня зовут Аня, я люблю кошек"})
    mem = client.get("/api/memory").json()["memory"]
    rec = next(m for m in mem if "кошек" in m["text"])
    client.post(f"/api/memory/{rec['id']}/pin", json={"pinned": True})
    client.put("/api/user-card", json={"notes": "тестовая заметка"})

    exported = client.get("/api/export").json()
    assert exported["version"] == 1
    blob = json.loads(json.dumps(exported))   # проверка сериализуемости

    client.post("/api/reset")
    assert client.get("/api/memory").json()["memory"] == []

    r = client.post("/api/import", json=blob)
    assert r.status_code == 200
    mem2 = client.get("/api/memory").json()["memory"]
    assert len(mem2) == len(exported["memory"])
    pinned = [m for m in mem2 if m["pinned"]]
    assert len(pinned) == 1 and "кошек" in pinned[0]["text"]
    assert pinned[0]["importance"] == 10
    msgs2 = client.get("/api/messages").json()["messages"]
    assert len(msgs2) == len(exported["messages"])
    assert client.get("/api/user-card").json()["user_card"]["notes"] == \
        "тестовая заметка"
    assert client.get("/api/state").json()["persona"]["name"] == \
        exported["persona"]["name"]


def test_import_invalid(client):
    assert client.post("/api/import", json={"version": 42}).status_code == 400
    assert client.post("/api/import", json="строка").status_code in (400, 422)
