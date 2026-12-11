"""API-тесты приложения planner через TestClient в офлайн-режиме.

Сеть в тестах не используется: feeds.fetch_sources подменяется на
«нет сети», поэтому лента собирается из демо-фикстуры.
"""

import time
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from apps.planner import feeds
from apps.planner.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    async def no_net(sources, timeout=10.0):
        return [], {s["name"]: "no network" for s in sources}
    monkeypatch.setattr(feeds, "fetch_sources", no_net)
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        yield c


def test_health_offline(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    j = r.json()
    assert j["status"] == "ok"
    assert j["llm"]["offline"] is True
    assert len(j["feeds"]["sources"]) >= 4


def test_news_demo_fallback(client):
    r = client.get("/api/news")
    assert r.status_code == 200
    j = r.json()
    assert j["demo"] is True
    assert len(j["articles"]) == 12
    a = j["articles"][0]
    assert {"score", "mean", "bonus", "why", "topic", "source"} <= set(a)


def test_feedback_updates_bandit_and_journal(client):
    arts = client.get("/api/news").json()["articles"]
    target = next(a for a in arts if a["topic"] == "технологии")
    before = target["mean"]

    r = client.post(f"/api/news/{target['id']}/feedback",
                    json={"action": "like"})
    assert r.json()["ok"] and r.json()["reward"] == 1.0

    after = next(a for a in client.get("/api/news").json()["articles"]
                 if a["id"] == target["id"])
    assert after["mean"] > before, "лайк должен поднять оценку статьи"
    assert after["feedback"] == "like"

    ad = client.get("/api/adaptation").json()
    sig = [e["signal"] for e in ad["journal"]]
    assert any("лайк" in s for s in sig)
    theta = {w["feature"]: w["theta"] for w in ad["bandit"]["weights"]}
    assert theta["topic:технологии"] > 0


def test_hide_removes_from_feed_and_penalizes(client):
    arts = client.get("/api/news").json()["articles"]
    target = arts[0]
    r = client.post(f"/api/news/{target['id']}/feedback",
                    json={"action": "hide"})
    assert r.json()["reward"] == -1.0
    ids = [a["id"] for a in client.get("/api/news").json()["articles"]]
    assert target["id"] not in ids


def test_repeated_same_feedback_ignored(client):
    arts = client.get("/api/news").json()["articles"]
    aid = arts[0]["id"]
    client.post(f"/api/news/{aid}/feedback", json={"action": "like"})
    n1 = len(client.get("/api/adaptation").json()["journal"])
    r = client.post(f"/api/news/{aid}/feedback", json={"action": "like"})
    assert r.json()["repeated"] is True
    n2 = len(client.get("/api/adaptation").json()["journal"])
    assert n2 == n1, "повторный лайк не должен учиться дважды"


def test_like_reorders_feed(client):
    arts = client.get("/api/news").json()["articles"]
    bottom = arts[-1]
    client.post(f"/api/news/{bottom['id']}/feedback", json={"action": "like"})
    client.post(f"/api/news/{bottom['id']}/feedback", json={"action": "read"})
    arts2 = client.get("/api/news").json()["articles"]
    pos = [a["id"] for a in arts2].index(bottom["id"])
    assert pos < len(arts2) - 1, "лайкнутая статья должна подняться в ленте"


def test_summary_offline(client):
    arts = client.get("/api/news").json()["articles"]
    r = client.post(f"/api/news/{arts[0]['id']}/summary")
    assert r.status_code == 200
    assert r.json()["summary"]
    assert r.json()["offline"] is True


def test_events_crud_and_week_view(client):
    tomorrow = (datetime.now() + timedelta(days=1)).replace(
        hour=15, minute=0, second=0, microsecond=0)
    r = client.post("/api/events", json={
        "title": "Встреча с Петей", "start_ts": tomorrow.timestamp()})
    assert r.json()["ok"]
    t0, t1 = _week_bounds()
    evs = client.get(f"/api/events?t0={t0}&t1={t1}").json()["events"]
    assert any(e["title"] == "Встреча с Петей" for e in evs)
    up = client.get("/api/events/upcoming?hours=72").json()["events"]
    assert any(e["title"] == "Встреча с Петей" for e in up)

    eid = r.json()["id"]
    client.put(f"/api/events/{eid}", json={"title": "Встреча с Петей (перенос)"})
    evs = client.get(f"/api/events?t0={t0}&t1={t1}").json()["events"]
    assert any("перенос" in e["title"] for e in evs)
    client.delete(f"/api/events/{eid}")
    evs = client.get(f"/api/events?t0={t0}&t1={t1}").json()["events"]
    assert not any("Петей" in e["title"] for e in evs)


def test_repeating_event_expands(client):
    monday = datetime.now() - timedelta(days=datetime.now().weekday())
    monday = monday.replace(hour=9, minute=0, second=0, microsecond=0)
    client.post("/api/events", json={
        "title": "Зарядка", "start_ts": monday.timestamp(),
        "repeat_weekdays": [0, 2, 4]})
    t0, t1 = _week_bounds()
    evs = client.get(f"/api/events?t0={t0}&t1={t1}").json()["events"]
    hits = [e for e in evs if e["title"] == "Зарядка"]
    dows = {datetime.fromtimestamp(e["start_ts"]).weekday() for e in hits}
    assert dows == {0, 2, 4}


def test_quick_event_offline_parser(client):
    r = client.post("/api/events/quick",
                    json={"text": "завтра в 15:00 встреча с Петей"})
    assert r.status_code == 200
    j = r.json()
    # Без ключа разбор делает офлайн-движок core/llm (внутри — calparse).
    assert j["parsed_by"] == "offline"
    d = datetime.fromtimestamp(j["event"]["start_ts"])
    assert d.hour == 15


def test_quick_event_unparseable(client):
    r = client.post("/api/events/quick", json={"text": "без даты вообще"})
    assert r.status_code == 422


def test_habits_flow_and_adaptation_log(client):
    r = client.post("/api/habits", json={"name": "зарядка"})
    hid = r.json()["id"]
    r = client.post(f"/api/habits/{hid}/mark", json={"done": True})
    assert r.json()["habit"]["today_done"] is True
    assert r.json()["habit"]["streak"] == 1

    ad = client.get("/api/adaptation").json()
    assert any("зарядка" in e["signal"] for e in ad["journal"])
    assert any(k.startswith("habit_p:зарядка") for k in ad["current"])

    client.post(f"/api/habits/{hid}/mark", json={"done": False})
    h = next(x for x in client.get("/api/habits").json()["habits"]
             if x["id"] == hid)
    assert h["today_done"] is False


def test_adaptation_reset(client):
    arts = client.get("/api/news").json()["articles"]
    client.post(f"/api/news/{arts[0]['id']}/feedback",
                json={"action": "like"})
    assert client.get("/api/adaptation").json()["current"][
        "bandit_theta_norm"] > 0
    client.post("/api/adaptation/reset")
    ad = client.get("/api/adaptation").json()
    assert ad["current"]["bandit_theta_norm"] == 0.0
    assert all(w["theta"] == 0.0 for w in ad["bandit"]["weights"])
    assert any("сброс" in e["signal"] for e in ad["journal"])


def test_bandit_state_persists(tmp_path, monkeypatch):
    async def no_net(sources, timeout=10.0):
        return [], {}
    monkeypatch.setattr(feeds, "fetch_sources", no_net)
    d = tmp_path / "data2"
    with TestClient(create_app(data_dir=d)) as c:
        arts = c.get("/api/news").json()["articles"]
        c.post(f"/api/news/{arts[0]['id']}/feedback", json={"action": "like"})
    with TestClient(create_app(data_dir=d)) as c2:
        ad = c2.get("/api/adaptation").json()
        assert ad["current"]["bandit_theta_norm"] > 0


def _week_bounds():
    now = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    monday = now - timedelta(days=now.weekday())
    return monday.timestamp(), (monday + timedelta(days=7)).timestamp()


# ----------------------------------------------------------------------
# Демо-контент первого запуска
# ----------------------------------------------------------------------

def test_demo_seed_on_fresh_db(client):
    j = client.get("/api/habits").json()
    assert j["demo"] is True
    assert len(j["habits"]) == 3
    assert all(h["overall_p"] > 0.3 for h in j["habits"])
    assert any(h["streak"] >= 3 for h in j["habits"]), \
        "у демо-привычек видна серия за неделю"

    t0, t1 = _week_bounds()
    ev = client.get(f"/api/events?t0={t0}&t1={t1}").json()
    assert ev["demo"] is True
    assert len(ev["events"]) >= 3, "демо-события сегодня/завтра + повтор"


def test_demo_reset_keeps_user_data(client):
    client.post("/api/habits", json={"name": "моя привычка"})
    t0, t1 = _week_bounds()
    client.post("/api/demo/reset")

    j = client.get("/api/habits").json()
    assert j["demo"] is False
    assert [h["name"] for h in j["habits"]] == ["моя привычка"]

    ev = client.get(f"/api/events?t0={t0}&t1={t1}").json()
    assert ev["demo"] is False
    assert all(e["notes"] != "демо" for e in ev["events"])


def test_demo_not_reseeded_after_reset(tmp_path, monkeypatch):
    async def no_net(sources, timeout=10.0):
        return [], {}
    monkeypatch.setattr(feeds, "fetch_sources", no_net)
    d = tmp_path / "data_demo_off"
    with TestClient(create_app(data_dir=d)) as c:
        c.post("/api/demo/reset")
        assert c.get("/api/habits").json()["demo"] is False
    with TestClient(create_app(data_dir=d)) as c2:
        assert c2.get("/api/habits").json()["demo"] is False
        assert c2.get("/api/habits").json()["habits"] == []


def test_export_import_roundtrip(client):
    client.post("/api/habits", json={"name": "пить воду"})
    client.post("/api/keywords", json={"word": "спойлер", "kind": "mute"})

    exported = client.get("/api/export").json()
    assert exported["app"] == "planner" and exported["version"] == 1
    blob = json.loads(json.dumps(exported))

    client.post("/api/adaptation/reset")
    r = client.post("/api/import", json=blob)
    assert r.status_code == 200
    assert r.json()["imported"]["habits"] >= 1
    assert any(h["name"] == "пить воду"
               for h in client.get("/api/habits").json()["habits"])
    kw = client.get("/api/keywords?kind=mute").json()
    assert any(k["word"] == "спойлер" for k in kw["keywords"])


def test_import_invalid(client):
    r = client.post("/api/import", json={"version": 9, "app": "planner"})
    assert r.status_code == 400
