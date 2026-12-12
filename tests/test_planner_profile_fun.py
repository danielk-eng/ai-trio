"""Тесты профиля (др → возраст/зодиак/интересы) и развлекательных
плиток planner: цитата, гороскоп, Таро, кубик — с дневными лимитами."""

import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from apps.planner import entertainment, feeds
from apps.planner.app import create_app
from apps.planner.profile import age_years, validate_birthdate, zodiac_info, zodiac_sign


@pytest.fixture
def client(tmp_path, monkeypatch):
    async def no_net(sources, timeout=10.0):
        return [], {s["name"]: "no network" for s in sources}
    monkeypatch.setattr(feeds, "fetch_sources", no_net)
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        yield c


def engine_of(client):
    return client.app.state.engine


# ----------------------------------------------------------------------
# Зодиак: граничные даты
# ----------------------------------------------------------------------

@pytest.mark.parametrize("md,sign", [
    ((3, 21), "Овен"), ((3, 20), "Рыбы"), ((4, 20), "Телец"),
    ((4, 21), "Телец"), ((5, 21), "Близнецы"), ((1, 19), "Козерог"),
    ((1, 20), "Водолей"), ((12, 21), "Стрелец"), ((12, 22), "Козерог"),
    ((6, 21), "Рак"), ((7, 22), "Рак"), ((7, 23), "Лев"),
    ((10, 23), "Скорпион"), ((10, 24), "Скорпион"),
    ((11, 21), "Скорпион"), ((11, 22), "Стрелец"),
])
def test_zodiac_boundaries(md, sign):
    assert zodiac_sign(md[0], md[1]) == sign
    info = zodiac_info(date(2000, md[0], md[1]))
    assert info["sign"] == sign and "–" in info["period"]


def test_age_years_birthday_edge():
    today = date(2026, 12, 12)
    assert age_years(date(2000, 12, 12), today) == 26
    assert age_years(date(2000, 12, 13), today) == 25
    assert age_years(date(1900, 1, 1), today) == 126


# ----------------------------------------------------------------------
# Валидация даты рождения
# ----------------------------------------------------------------------

def test_birthdate_validation():
    today = date.today()
    assert validate_birthdate(today.isoformat(), today) == today
    with pytest.raises(ValueError):
        validate_birthdate((today + timedelta(days=1)).isoformat(), today)
    with pytest.raises(ValueError):
        validate_birthdate("1899-12-31", today)
    with pytest.raises(ValueError):
        validate_birthdate("12.05.1990", today)
    with pytest.raises(ValueError):
        validate_birthdate("не дата", today)


# ----------------------------------------------------------------------
# API профиля
# ----------------------------------------------------------------------

def test_profile_empty_then_set(client):
    p = client.get("/api/profile").json()
    assert p["set"] is False and p["interests"] == []

    r = client.put("/api/profile", json={
        "birthdate": "1990-06-15",
        "interests": ["Наука", "  наука ", "", "Космос"]})
    assert r.status_code == 200
    p = r.json()
    assert p["set"] is True and p["birthdate"] == "1990-06-15"
    assert p["zodiac"]["sign"] == "Близнецы"
    # дубликаты и пустые отфильтрованы
    assert p["interests"] == ["Наука", "Космос"]
    assert p["age"] == age_years(date(1990, 6, 15))

    # персист после «перезагрузки»
    p2 = client.get("/api/profile").json()
    assert p2["birthdate"] == "1990-06-15"


def test_profile_bad_birthdate_422(client):
    future = (date.today() + timedelta(days=30)).isoformat()
    for bad in [future, "1899-01-01", "15.06.1990", "abc"]:
        r = client.put("/api/profile",
                       json={"birthdate": bad, "interests": []})
        assert r.status_code == 422, bad
        assert r.json()["detail"]


# ----------------------------------------------------------------------
# Развлечения: обзор, гороскоп, Таро, кубик
# ----------------------------------------------------------------------

def test_fun_overview_offline(client):
    j = client.get("/api/fun").json()
    assert j["quote"]["text"] and j["quote"]["author"]
    assert j["disclaimer"]
    assert j["horoscope"]["available"] is False
    assert j["horoscope"]["need_profile"] is True
    assert j["tarot"]["remaining"] == j["tarot"]["limit"] == 5
    assert j["dice"]["remaining"] == j["dice"]["limit"] == 10
    assert j["tarot"]["rule"] and j["dice"]["rule"]


def test_horoscope_after_profile(client):
    client.put("/api/profile", json={"birthdate": "1985-03-21",
                                     "interests": []})
    h = client.get("/api/fun").json()["horoscope"]
    assert h["available"] and h["sign"] == "Овен" and h["text"]
    day = (date.today() + timedelta(days=3)).isoformat()
    h2 = client.get(f"/api/fun/horoscope?day={day}").json()
    assert h2["available"] and h2["day"] == day and h2["sign"] == "Овен"
    assert client.get("/api/fun/horoscope?day=не-дата").status_code == 422


def test_tarot_deck_and_draw(client):
    deck = client.get("/api/fun/deck").json()
    assert deck["size"] == 78 and len(deck["cards"]) == 78
    majors = [c for c in deck["cards"] if c["arcana"] == "major"]
    minors = [c for c in deck["cards"] if c["arcana"] == "minor"]
    assert len(majors) == 22 and len(minors) == 56
    assert all(c["name"] and c["meaning"] for c in deck["cards"])

    r = client.post("/api/fun/tarot", json={"card_id": 0}).json()
    assert r["ok"] and r["card"]["name"] == "Шут"
    assert r["remaining"] == 4
    # случайная карта
    r = client.post("/api/fun/tarot", json={"random": True}).json()
    assert r["ok"] and 0 <= r["card"]["id"] < 78
    # неизвестная карта → 422
    assert client.post("/api/fun/tarot",
                       json={"card_id": 999}).status_code == 422
    # лимит 5 раскладов в день
    for _ in range(3):
        client.post("/api/fun/tarot", json={"random": True})
    r = client.post("/api/fun/tarot", json={"random": True}).json()
    assert r["ok"] is False and r["limited"] is True
    f = client.get("/api/fun").json()
    assert f["tarot"]["remaining"] == 0 and len(f["tarot"]["draws"]) == 5
    assert f["tarot"]["draws"][0]["card"]["name"]


def test_tarot_limit_resets_next_day(client):
    eng = engine_of(client)
    # «вчерашние» расклады лимит не съедают
    for _ in range(5):
        eng._fun_add("tarot", "2000-01-01", {"card_id": 0})
    f = client.get("/api/fun").json()
    assert f["tarot"]["remaining"] == 5
    assert f["dice"]["remaining"] == 10


def test_dice_roll_and_limit(client):
    r = client.post("/api/fun/dice", json={"sides": 20}).json()
    assert r["ok"] and 1 <= r["value"] <= 20
    assert r["remaining"] == 9
    r = client.post("/api/fun/dice", json={"sides": 6}).json()
    assert 1 <= r["value"] <= 6
    # недопустимый кубик → 422
    assert client.post("/api/fun/dice", json={"sides": 7}).status_code == 422
    for _ in range(8):
        client.post("/api/fun/dice", json={"sides": 20})
    r = client.post("/api/fun/dice", json={"sides": 20}).json()
    assert r["ok"] is False and r["limited"] is True
    f = client.get("/api/fun").json()
    assert f["dice"]["remaining"] == 0
    assert len(f["dice"]["history"]) == 10


def test_dice_rolls_not_counted_across_days(client):
    eng = engine_of(client)
    for _ in range(10):
        eng._fun_add("dice", "2000-01-01",
                     {"sides": 20, "value": 7})
    f = client.get("/api/fun").json()
    assert f["dice"]["remaining"] == 10
    assert f["dice"]["history"] == []


def test_fun_state_persists(tmp_path, monkeypatch):
    async def no_net(sources, timeout=10.0):
        return [], {}
    monkeypatch.setattr(feeds, "fetch_sources", no_net)
    d = tmp_path / "data_fun"
    with TestClient(create_app(data_dir=d)) as c:
        c.put("/api/profile", json={"birthdate": "1990-06-15",
                                    "interests": ["космос"]})
        c.post("/api/fun/dice", json={"sides": 6})
    with TestClient(create_app(data_dir=d)) as c2:
        p = c2.get("/api/profile").json()
        assert p["set"] and p["interests"] == ["космос"]
        assert c2.get("/api/fun").json()["dice"]["used"] == 1


# ----------------------------------------------------------------------
# Интересы профиля → влияние на ленту
# ----------------------------------------------------------------------

def test_profile_interests_boost_feed(client):
    arts = client.get("/api/news").json()["articles"]
    target = arts[0]
    word = target["title"].split()[0].strip("«»\"'.,;:!?").lower()
    assert len(word) > 2

    def find():
        return next(a for a in client.get("/api/news").json()["articles"]
                    if target["id"] in a["ids"])

    before = find()

    client.put("/api/profile", json={
        "birthdate": "1990-06-15", "interests": [word]})
    after = find()
    assert after["profile_boost"] > 0
    assert after["score"] > before["score"]
    assert any(w["feature"] == "profile" for w in after["why"]), after["why"]


def test_profile_interests_no_match_no_boost(client):
    client.put("/api/profile", json={
        "birthdate": "1990-06-15",
        "interests": ["квантовая левитация ззз"]})
    arts = client.get("/api/news").json()["articles"]
    assert all(a["profile_boost"] == 0 for a in arts)


def test_profile_in_export_import(client):
    client.put("/api/profile", json={
        "birthdate": "1988-02-29", "interests": ["поэзия"]})
    client.post("/api/fun/tarot", json={"random": True})
    blob = client.get("/api/export").json()
    assert blob["app"] == "planner"
    meta = {r["key"]: r["value"] for r in blob["tables"]["meta"]}
    assert "profile" in meta and "1988-02-29" in meta["profile"]
    assert "fun" in blob["tables"] and len(blob["tables"]["fun"]) == 1

    # сброс и импорт — профиль и расклад возвращаются
    client.post("/api/adaptation/reset")
    r = client.post("/api/import", json=blob)
    assert r.status_code == 200
    p = client.get("/api/profile").json()
    assert p["birthdate"] == "1988-02-29"
    assert p["zodiac"]["sign"] == "Рыбы"
    assert client.get("/api/fun").json()["tarot"]["used"] == 1


def test_quote_and_horoscope_deterministic(client):
    client.put("/api/profile", json={"birthdate": "1990-01-01",
                                     "interests": []})
    a = client.get("/api/fun").json()["quote"]
    b = client.get("/api/fun").json()["quote"]
    assert a["text"] == b["text"]      # та же цитата в течение дня
    assert entertainment.quote_of_day(date.today())["text"] == a["text"]
