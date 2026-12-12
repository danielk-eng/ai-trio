"""Тесты набора из 5 опросников, провенанса, статусов и материалов."""

import pytest
from fastapi.testclient import TestClient

from apps.quiz import wiki
from apps.quiz.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    async def no_net(*a, **kw):
        raise RuntimeError("no network")
    monkeypatch.setattr(wiki, "fetch_trending", no_net)
    monkeypatch.setattr(wiki, "fetch_any", no_net)
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as c:
        yield c


def _batch(client, topic="Байкал", mode="normal"):
    r = client.post("/api/quizzes/batch", json={"topic": topic, "mode": mode})
    assert r.status_code == 200, r.text
    return r.json()


def test_batch_creates_five_presets(client):
    res = _batch(client)
    assert res["ok"] is True
    assert len(res["quizzes"]) == 5
    presets = [q["preset"] for q in res["quizzes"]]
    assert len(set(presets)) == 5
    assert {q["preset_label"] for q in res["quizzes"]} == {
        "Факты и даты", "Правда или ложь", "Термины и понятия",
        "Хронология", "Сложный уровень"}
    for q in res["quizzes"]:
        assert 3 <= len(q["questions"]) <= 10
        assert q["status"] == "draft"
        assert q["status_label"] == "черновик"
    stages = res["stages"]
    assert stages[0]["stage"] == "materials" and stages[0]["ok"]
    assert stages[-1]["stage"] == "check" and stages[-1]["ok"]
    q_stages = [s for s in stages if s["stage"] == "questions"]
    assert len(q_stages) == 5 and all(s["ok"] for s in q_stages)


def test_batch_questions_distinct(client):
    res = _batch(client, "Луна")
    texts = [q["question"] for quiz in res["quizzes"]
             for q in quiz["questions"]]
    assert len(texts) == len(set(texts)), "дубли вопросов между опросниками"


def test_batch_provenance(client):
    res = _batch(client, "Москва")
    for quiz in res["quizzes"]:
        for q in quiz["questions"]:
            assert q["source"], "нет статьи-источника"
            assert q["source_url"].startswith("http")
            assert q["excerpt"]
    m = res["materials"]
    assert m["url"].startswith("http") and m["title"]
    assert m["popularity_note"]


def test_batch_materials_failure(client):
    res = _batch(client, "Нет такой статьи нигде")
    assert res["ok"] is False
    assert res["quizzes"] == []
    assert res["stages"][0]["stage"] == "materials"
    assert res["stages"][0]["ok"] is False
    assert res["stages"][0]["error"]


def test_batch_partial_failure(client, monkeypatch):
    """Сбой одного пресета не роняет остальные опросники."""
    from apps.quiz.engine import QuizEngine
    orig = QuizEngine._gen_for_preset
    calls = {"n": 0}

    async def flaky(self, art, preset, *a, **kw):
        calls["n"] += 1
        if preset["key"] == "truth":
            raise RuntimeError("LLM отвалился")
        return await orig(self, art, preset, *a, **kw)

    monkeypatch.setattr(QuizEngine, "_gen_for_preset", flaky)
    res = _batch(client, "Байкал")
    assert res["ok"] is True
    assert len(res["quizzes"]) == 4
    assert res["errors"] == [{"preset": "truth", "label": "Правда или ложь",
                              "error": "LLM отвалился"}]
    bad = [s for s in res["stages"]
           if s.get("preset") == "truth" and s["stage"] == "questions"]
    assert bad and bad[0]["ok"] is False


def test_batch_bad_mode(client):
    r = client.post("/api/quizzes/batch",
                    json={"topic": "Байкал", "mode": "turbo"})
    assert r.status_code == 422


def test_quiz_materials_endpoint(client):
    res = _batch(client, "Искусственный интеллект")
    qid = res["quizzes"][0]["id"]
    m = client.get(f"/api/quizzes/{qid}/materials").json()
    assert m["quiz_id"] == qid
    assert m["url"].startswith("http")
    assert m["fragments"], "нет фрагментов-оснований"
    assert all(f["excerpt"] and f["url"] for f in m["fragments"])
    assert m["generator"] and m["preset_label"]
    assert client.get("/api/quizzes/999/materials").status_code == 404


# ----------------------------------------------------------------------
# Статусы готовности
# ----------------------------------------------------------------------

def test_status_flow_and_persistence(client):
    q = client.post("/api/quizzes",
                    json={"topic": "Луна"}).json()
    assert q["status"] == "draft"
    for st in ("in_review", "ready", "draft"):
        v = client.post(f"/api/quizzes/{q['id']}/status",
                        json={"status": st}).json()
        assert v["status"] == st
        assert v["status_label"]
    assert client.post(f"/api/quizzes/{q['id']}/status",
                       json={"status": "published"}).status_code == 422
    hist = client.get("/api/history").json()["quizzes"]
    row = next(h for h in hist if h["id"] == q["id"])
    assert row["status"] == "draft" and row["status_label"] == "черновик"


def test_status_survives_export_import(client):
    q = client.post("/api/quizzes",
                    json={"topic": "Байкал"}).json()
    client.post(f"/api/quizzes/{q['id']}/status", json={"status": "ready"})
    blob = client.get("/api/export").json()
    client.post("/api/adaptation/reset")
    client.post("/api/import", json=blob)
    v = client.get(f"/api/quizzes/{q['id']}").json()
    assert v["status"] == "ready"
    assert v["preset"] == ""


def test_batch_status_in_history(client):
    res = _batch(client, "Москва")
    hist = client.get("/api/history").json()["quizzes"]
    ids = {h["id"] for h in res["quizzes"]}
    rows = [h for h in hist if h["id"] in ids]
    assert len(rows) == 5
    assert all(h["preset"] and h["status_label"] for h in rows)


# ----------------------------------------------------------------------
# Исправление вопросов и провенанс в редакторе
# ----------------------------------------------------------------------

def test_editor_view_exposes_answers(client):
    q = client.post("/api/quizzes", json={"topic": "Байкал"}).json()
    assert "answer" not in q["questions"][0]
    full = client.get(f"/api/quizzes/{q['id']}?editor=1").json()
    assert "answer" in full["questions"][0]
    assert "distractors" in full["questions"][0]


def test_update_question_persists(client):
    q = client.post("/api/quizzes", json={"topic": "Луна"}).json()
    item = q["questions"][0]
    full = client.get(f"/api/quizzes/{q['id']}?editor=1").json()["questions"][0]
    new_answer = "совсем другой ответ редакции"
    r = client.post(f"/api/quizzes/{q['id']}/questions/{item['i']}", json={
        "answer": new_answer,
        "distractors": ["неверно 1", "неверно 2", "неверно 3"],
    })
    assert r.status_code == 200, r.text
    view = r.json()
    probe = client.post(f"/api/quizzes/{q['id']}/check",
                        json={"index": item["i"], "chosen": new_answer}).json()
    assert probe["correct"] is True
    # следующий «проход» видит исправленный ответ
    res = client.post(f"/api/quizzes/{q['id']}/submit",
                      json={"answers": [None] * len(view["questions"]),
                            "skips": list(range(len(view["questions"])))})
    assert res.status_code == 200


def test_update_question_validation(client):
    q = client.post("/api/quizzes", json={"topic": "Луна"}).json()
    r = client.post(f"/api/quizzes/{q['id']}/questions/0",
                    json={"question": "x"})
    assert r.status_code == 422
    r = client.post(f"/api/quizzes/{q['id']}/questions/0",
                    json={"answer": "ок", "distractors": ["один"]})
    assert r.status_code == 422


def test_editor_update_reflected_in_next_run(client):
    """Исправление вопроса видно при повторном открытии викторины."""
    q = client.post("/api/quizzes", json={"topic": "Байкал"}).json()
    full = client.get(f"/api/quizzes/{q['id']}?editor=1").json()
    target = full["questions"][0]
    new_q = "Какой глубокий водоём описан в статье?"
    client.post(f"/api/quizzes/{q['id']}/questions/{target['i']}", json={
        "question": new_q,
        "answer": target["answer"],
        "distractors": target["distractors"],
    })
    again = client.get(f"/api/quizzes/{q['id']}").json()
    assert again["questions"][target["i"]]["question"] == new_q
