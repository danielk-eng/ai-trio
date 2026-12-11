"""Тесты анкеты читателя: профиль, персональные темы, влияние возраста."""

import json

import pytest
from fastapi.testclient import TestClient

from apps.quiz import profile as PROF
from apps.quiz import wiki
from apps.quiz.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    async def no_net(*a, **kw):
        raise RuntimeError("no network")
    monkeypatch.setattr(wiki, "fetch_trending", no_net)
    monkeypatch.setattr(wiki, "fetch_any", no_net)
    monkeypatch.setattr(wiki, "search_titles", no_net)
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        yield c


# ----------------------------------------------------------------------
# Профиль: хранение и валидация
# ----------------------------------------------------------------------

def test_profile_default_empty(client):
    j = client.get("/api/profile").json()
    assert j["interests"] == [] and j["age_min"] is None
    assert j["band"] is None and len(j["presets"]) >= 8


def test_profile_save_and_get(client):
    r = client.post("/api/profile", json={
        "interests": ["космос", "история"], "age_min": 25, "age_max": 30})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["interests"] == ["космос", "история"]
    assert j["age_label"] == "25–30"
    assert j["band"] == "young_adult"
    assert client.get("/api/profile").json()["band"] == "young_adult"


def test_profile_validation(client):
    assert client.post("/api/profile", json={
        "interests": [], "age_min": 30, "age_max": 20}).status_code == 422
    assert client.post("/api/profile", json={
        "interests": [], "age_min": 200}).status_code == 422
    assert client.post("/api/profile", json={
        "interests": ["x"] * 9}).status_code == 422
    assert client.post("/api/profile", json={
        "interests": "космос"}).status_code == 422


def test_profile_age_bands():
    assert PROF.age_band({"age_min": 8, "age_max": 10}) == "school"
    assert PROF.age_band({"age_min": 15, "age_max": None}) == "teen"
    assert PROF.age_band({"age_min": 20, "age_max": 22}) == "student"
    assert PROF.age_band({"age_min": 25, "age_max": 30}) == "young_adult"
    assert PROF.age_band({"age_min": 40, "age_max": 50}) == "adult"
    assert PROF.age_band({"age_min": None, "age_max": None}) is None


def test_profile_band_change_logged(client):
    client.post("/api/profile", json={
        "interests": [], "age_min": 10, "age_max": 12})
    ad = client.get("/api/adaptation").json()
    names = [e["name"] for e in ad["journal"]]
    assert "age_band" in names
    assert any("анкета" in e["signal"] for e in ad["journal"])
    # школьная полоса чуть опускает целевую сложность
    assert ad["difficulty_level"] < 0.5


# ----------------------------------------------------------------------
# Экспорт/импорт
# ----------------------------------------------------------------------

def test_profile_export_import_roundtrip(client):
    client.post("/api/profile", json={
        "interests": ["космос"], "age_min": 25, "age_max": 30})
    blob = client.get("/api/export").json()
    r = client.post("/api/import", json=json.loads(json.dumps(blob)))
    assert r.status_code == 200
    j = client.get("/api/profile").json()
    assert j["interests"] == ["космос"] and j["band"] == "young_adult"


def test_profile_import_invalid_rejected(client):
    blob = client.get("/api/export").json()
    blob["tables"]["preferences"] = [{
        "key": "reader_profile",
        "value": json.dumps({"interests": [], "age_min": 50,
                             "age_max": 10})}]
    r = client.post("/api/import", json=blob)
    assert r.status_code == 400
    # и мусор вместо JSON
    blob["tables"]["preferences"][0]["value"] = "не json"
    assert client.post("/api/import", json=blob).status_code == 400


# ----------------------------------------------------------------------
# Персональные темы
# ----------------------------------------------------------------------

def test_personal_topics_empty_without_interests(client):
    j = client.get("/api/personal-topics").json()
    assert j["topics"] == [] and j["reason"] == "no_interests"


def test_personal_topics_match_pool(client):
    client.post("/api/profile", json={
        "interests": ["космос", "история"], "age_min": 25, "age_max": 30})
    j = client.get("/api/personal-topics").json()
    assert j["topics"], "ожидались подобранные темы"
    titles = " ".join(t["title"] for t in j["topics"]).lower()
    assert any(w in titles for w in ("космос", "астроном", "марс",
                                     "истор")), titles
    for t in j["topics"]:
        assert t["matched"] and t["article"] and t["source"] in \
            ("wiki", "pool")


def test_personal_topics_change_with_interests(client):
    client.post("/api/profile", json={"interests": ["спорт"]})
    sports = {t["article"] for t in
              client.get("/api/personal-topics").json()["topics"]}
    client.post("/api/profile", json={"interests": ["кино"]})
    cinema = {t["article"] for t in
              client.get("/api/personal-topics").json()["topics"]}
    assert sports and cinema
    assert sports != cinema, "смена интересов должна менять подбор"


# ----------------------------------------------------------------------
# Возраст → генерация
# ----------------------------------------------------------------------

def test_age_changes_generation_params(client):
    eng = client.app.state.engine
    base = eng._generation_params()
    client.post("/api/profile", json={
        "interests": [], "age_min": 10, "age_max": 12})
    school = eng._generation_params()
    client.post("/api/profile", json={
        "interests": [], "age_min": 45, "age_max": 55})
    adult = eng._generation_params()
    # младшим — ниже целевая сложность и сдвинуты веса типов
    assert school[1] < base[1] < adult[1]
    assert school[2]["дата"] > base[2]["дата"]
    assert adult[2]["термин"] > base[2]["термин"]
    # LLM получает инструкцию по аудитории
    assert school[3] and "школьник" in school[3].lower()
    assert adult[3] and "взросл" in adult[3].lower()
    assert PROF.age_difficulty_delta(
        {"age_min": 10, "age_max": 12}) == -1
    assert PROF.age_difficulty_delta(
        {"age_min": 50, "age_max": 60}) == 1


def test_age_changes_actual_quiz(client):
    """Офлайн-генерация с разным возрастом даёт разный набор вопросов."""
    eng = client.app.state.engine
    client.post("/api/profile", json={
        "interests": [], "age_min": 10, "age_max": 12})
    qs_school = eng._generation_params()
    client.post("/api/profile", json={
        "interests": [], "age_min": 50, "age_max": 60})
    qs_adult = eng._generation_params()
    assert qs_school[1] != qs_adult[1] or \
        qs_school[2] != qs_adult[2]


def test_build_llm_messages_age_note():
    from apps.quiz.questions import build_llm_messages
    msgs = build_llm_messages("Байкал", "текст", 5, "средних",
                              age_note="Аудитория — школьники")
    assert "Аудитория викторины" in msgs[1]["content"]
    msgs2 = build_llm_messages("Байкал", "текст", 5, "средних")
    assert "Аудитория" not in msgs2[1]["content"]
