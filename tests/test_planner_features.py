"""Тесты новых фич planner: ленты/OPML, закладки, мьют- и любимые слова,
XP/уровни, сила привычки (Loop), расписания, свободные окна, дедуп
и поиск по кэшу новостей."""

import time
from datetime import date, datetime, timedelta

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


def engine_of(client):
    return client.app.state.engine


# ----------------------------------------------------------------------
# 1. Управление лентами + 2. OPML
# ----------------------------------------------------------------------

def test_feeds_crud(client, monkeypatch):
    feeds_list = client.get("/api/feeds").json()["feeds"]
    assert len(feeds_list) == 6 and all(f["builtin"] for f in feeds_list)

    async def fake_fetch(url, timeout=10.0):
        return "Мой блог", [feeds.Article(
            guid="g", source="Мой блог", title="Привет",
            link="http://x", summary="", published=time.time())], None
    monkeypatch.setattr(feeds, "fetch_feed", fake_fetch)

    r = client.post("/api/feeds", json={"url": "https://blog.example/rss"})
    assert r.status_code == 200 and r.json()["name"] == "Мой блог"
    feeds_list = client.get("/api/feeds").json()["feeds"]
    assert len(feeds_list) == 7

    # дубликат url → 422
    r = client.post("/api/feeds", json={"url": "https://blog.example/rss"})
    assert r.status_code == 422
    # плохой url → 422
    r = client.post("/api/feeds", json={"url": "ftp://nope/feed"})
    assert r.status_code == 422

    fid = feeds_list[-1]["id"]
    client.delete(f"/api/feeds/{fid}")
    feeds_list = client.get("/api/feeds").json()["feeds"]
    gone = next(f for f in feeds_list if f["id"] == fid)
    assert gone["active"] is False
    assert len([f for f in feeds_list if f["active"]]) == 6


def test_feeds_add_fetch_error(client, monkeypatch):
    async def fail(url, timeout=10.0):
        return "", [], "connection refused"
    monkeypatch.setattr(feeds, "fetch_feed", fail)
    r = client.post("/api/feeds", json={"url": "https://dead.example/rss"})
    assert r.status_code == 422
    assert "прочитать ленту" in r.json()["detail"]


def test_opml_roundtrip(client):
    r = client.get("/api/feeds/opml")
    assert r.status_code == 200
    opml = r.text
    assert "<outline" in opml and 'xmlUrl=' in opml

    parsed = feeds.parse_opml(opml)
    assert len(parsed) == 6
    assert parsed[0]["url"].startswith("http")

    # Импорт того же OPML — всё дубли, ничего не добавляется.
    r = client.post("/api/feeds/opml", json={"opml": opml})
    assert r.json()["added"] == 0 and r.json()["skipped"] == 6

    # Импорт нового OPML с папкой и вложенными outline.
    custom = """<?xml version="1.0"?><opml version="2.0"><body>
      <outline text="Папка"><outline text="A" type="rss" xmlUrl="https://a.example/rss"/></outline>
      <outline text="B" type="rss" xmlUrl="https://b.example/rss"/>
    </body></opml>"""
    r = client.post("/api/feeds/opml", json={"opml": custom})
    assert r.json()["added"] == 2
    names = {f["name"] for f in client.get("/api/feeds").json()["feeds"]}
    assert {"A", "B"} <= names

    r = client.post("/api/feeds/opml", json={"opml": "<not xml"})
    assert r.status_code == 422


# ----------------------------------------------------------------------
# 3. Прочитать позже
# ----------------------------------------------------------------------

def test_read_later(client):
    arts = client.get("/api/news").json()["articles"]
    aid = arts[0]["id"]
    r = client.post(f"/api/news/{aid}/save")
    assert r.json()["saved"] is True
    saved = client.get("/api/news?saved=1").json()["articles"]
    assert [a["id"] for a in saved] == [aid]
    # повторный вызов снимает закладку
    r = client.post(f"/api/news/{aid}/save")
    assert r.json()["saved"] is False
    assert client.get("/api/news?saved=1").json()["articles"] == []


# ----------------------------------------------------------------------
# 4. Мьют- и любимые слова
# ----------------------------------------------------------------------

def test_mute_word_hides_but_keeps(client):
    arts = client.get("/api/news").json()["articles"]
    word = arts[0]["title"].split()[0].lower()
    n_before = len(arts)
    client.post("/api/keywords", json={"word": word, "kind": "mute"})
    after = client.get("/api/news").json()["articles"]
    assert len(after) < n_before
    assert all(word not in a["title"].lower() for a in after)
    # статья не удалена — видна в кэше через прямой запрос
    eng = engine_of(client)
    n_rows = eng._conn.execute(
        "SELECT COUNT(*) c FROM articles WHERE hidden=0").fetchone()["c"]
    assert n_rows == n_before


def test_fav_word_boosts_bandit_and_journals(client):
    arts = client.get("/api/news").json()["articles"]
    target = next(a for a in arts if a["topic"] == "технологии")
    word = target["title"].split()[0].lower()
    before = target["mean"]
    r = client.post("/api/keywords", json={"word": word, "kind": "fav"})
    assert r.json()["ok"]
    after = next(a for a in client.get("/api/news").json()["articles"]
                 if a["id"] == target["id"])
    assert after["mean"] > before
    assert any(w["feature"] == "fav" for w in after["why"])

    ad = client.get("/api/adaptation").json()
    assert any("любимое слово" in e["signal"] for e in ad["journal"])
    assert ad["current"]["bandit:fav"] > 0

    kw = client.get("/api/keywords?kind=fav").json()["keywords"]
    assert kw and kw[0]["word"] == word
    client.delete(f"/api/keywords/{kw[0]['id']}")
    assert client.get("/api/keywords?kind=fav").json()["keywords"] == []


# ----------------------------------------------------------------------
# 5-6. XP/уровни и «сила привычки»
# ----------------------------------------------------------------------

def test_xp_and_levels(client):
    hid = client.post("/api/habits", json={"name": "вода"}).json()["id"]
    xp0 = client.get("/api/habits").json()["xp"]
    r = client.post(f"/api/habits/{hid}/mark", json={"done": True})
    assert r.json()["xp_gain"] == 10          # первая отметка: базовый XP
    xp1 = r.json()["xp"]
    assert xp1["total"] > xp0["total"]

    # повторная отметка того же дня — XP не дублируется
    r = client.post(f"/api/habits/{hid}/mark", json={"done": True})
    assert r.json()["xp_gain"] == 0
    # пропуск XP не обнуляет
    r = client.post(f"/api/habits/{hid}/mark", json={"done": False})
    assert r.json()["xp"]["total"] == pytest.approx(xp1["total"])

    # бонус за серию: mark на вчера+сегодня подряд → gain второго > первого
    hid2 = client.post("/api/habits", json={"name": "бег"}).json()["id"]
    yest = (date.today() - timedelta(days=1)).isoformat()
    client.post(f"/api/habits/{hid2}/mark",
                json={"day": yest, "done": True})
    r = client.post(f"/api/habits/{hid2}/mark", json={"done": True})
    assert r.json()["xp_gain"] == 12          # серия 2: 10 + 2·(2-1)


def test_strength_growth_and_soft_decay(client):
    hid = client.post("/api/habits", json={"name": "медитация"}).json()["id"]
    eng = engine_of(client)
    today = date.today()
    for i in range(10):
        eng.habits.mark(hid, (today - timedelta(days=i)).isoformat(), True)
    h = next(h for h in client.get("/api/habits").json()["habits"]
             if h["id"] == hid)
    assert h["strength"] > 0.6
    # один пропуск вчера: сила снижается, но не в ноль
    eng.habits.mark(hid, (today - timedelta(days=1)).isoformat(), False)
    h2 = next(h for h in client.get("/api/habits").json()["habits"]
              if h["id"] == hid)
    assert 0 < h2["strength"] < h["strength"]
    assert h2["strength"] > 0.4


def test_habit_heatmap_payload(client):
    hid = client.post("/api/habits", json={"name": "чтение"}).json()["id"]
    client.post(f"/api/habits/{hid}/mark", json={"done": True})
    h = next(h for h in client.get("/api/habits").json()["habits"]
             if h["id"] == hid)
    cells = h["heatmap"]
    assert len(cells) == 53 * 7
    today_cell = next(c for c in cells if c["day"] == date.today().isoformat())
    assert today_cell["done"] is True
    assert all(not c["done"] for c in cells if c["future"])


# ----------------------------------------------------------------------
# 8. Гибкие расписания
# ----------------------------------------------------------------------

def test_weekdays_schedule_streak(client):
    # привычка только по пятницам: пропуски остальных дней не бьют серию
    sched = {"type": "weekdays", "days": [4]}
    hid = client.post("/api/habits",
                      json={"name": "спортзал", "schedule": sched}
                      ).json()["id"]
    eng = engine_of(client)
    today = date.today()
    fridays = []
    d = today - timedelta(days=1)
    while len(fridays) < 4:
        if d.weekday() == 4:
            fridays.append(d.isoformat())
        d -= timedelta(days=1)
    for f in fridays:
        eng.habits.mark(hid, f, True)
    h = next(h for h in client.get("/api/habits").json()["habits"]
             if h["id"] == hid)
    assert h["streak"] == 4
    assert h["schedule"]["days"] == [4]
    # пропуск запланированной пятницы серию прерывает
    eng.habits.mark(hid, fridays[-1], False)
    h = next(h for h in client.get("/api/habits").json()["habits"]
             if h["id"] == hid)
    assert h["streak"] == 3
    # смена расписания через PATCH
    client.put(f"/api/habits/{hid}",
               json={"schedule": {"type": "per_week", "times": 2}})
    h = next(h for h in client.get("/api/habits").json()["habits"]
             if h["id"] == hid)
    assert h["schedule"]["type"] == "per_week"
    # невалидное расписание → 422
    r = client.post("/api/habits",
                    json={"name": "x", "schedule": {"type": "weekdays",
                                                   "days": [9]}})
    assert r.status_code == 422


def test_per_week_streak(client):
    hid = client.post("/api/habits",
                      json={"name": "вызовы",
                            "schedule": {"type": "per_week", "times": 2}}
                      ).json()["id"]
    eng = engine_of(client)
    today = date.today()
    w0 = today - timedelta(days=today.weekday())      # пн этой недели
    # прошлая и позапрошлая недели: по 2 выполнения
    for w in (1, 2):
        mon = w0 - timedelta(weeks=w)
        eng.habits.mark(hid, mon.isoformat(), True)
        eng.habits.mark(hid, (mon + timedelta(days=2)).isoformat(), True)
    h = next(h for h in client.get("/api/habits").json()["habits"]
             if h["id"] == hid)
    assert h["streak"] == 2                            # 2 закрытые недели
    assert h["strength"] > 0


# ----------------------------------------------------------------------
# 9. Свободные окна дня
# ----------------------------------------------------------------------

def test_free_slots(client):
    client.post("/api/demo/reset")        # убираем демо-события дня
    day = date.today().isoformat()
    def at(h, m=0):
        return datetime(date.today().year, date.today().month,
                        date.today().day, h, m).timestamp()
    client.post("/api/events", json={
        "title": "A", "start_ts": at(10), "end_ts": at(11, 30)})
    client.post("/api/events", json={
        "title": "B", "start_ts": at(15), "end_ts": at(16)})
    j = client.get(f"/api/calendar/freeslots?day={day}").json()
    gaps = [(datetime.fromtimestamp(g["start_ts"]).hour,
             datetime.fromtimestamp(g["end_ts"]).hour)
            for g in j["free"]]
    assert (11, 15) in gaps and (16, 22) in gaps
    assert j["total_free_min"] > 0
    # окно до первого события 07:00–10:00
    assert any(g["start_ts"] == at(7) for g in j["free"])
    bad = client.get("/api/calendar/freeslots?day=не-дата")
    assert bad.status_code == 422


# ----------------------------------------------------------------------
# 10. Дедупликация и поиск
# ----------------------------------------------------------------------

def test_dedup_groups_same_news(client):
    eng = engine_of(client)
    now = time.time()
    eng._conn.execute(
        "INSERT INTO articles(guid, source, title, link, summary, topic, "
        "published, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
        ("x1", "РИА Новости", "Центробанк сохранил ключевую ставку "
         "на прежнем уровне", "http://a", "", "экономика", now, now))
    eng._conn.execute(
        "INSERT INTO articles(guid, source, title, link, summary, topic, "
        "published, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
        ("x2", "Лента.ру", "Центробанк сохранил ключевую ставку "
         "на прежнем уровне — Лента.ру", "http://b", "", "экономика",
         now, now))
    eng._conn.commit()
    arts = client.get("/api/news").json()["articles"]
    grouped = [a for a in arts
               if "ключевую ставку" in a["title"]]
    assert len(grouped) == 1
    assert grouped[0]["dups"] >= 1
    assert set(grouped[0]["sources"]) >= {"РИА Новости", "Лента.ру"}
    assert len(grouped[0]["ids"]) == grouped[0]["dups"] + 1


def test_search_feed(client):
    arts = client.get("/api/news").json()["articles"]
    word = arts[0]["title"].split()[0].lower()
    res = client.get(f"/api/news?q={word}").json()["articles"]
    assert res and all(word in (a["title"] + (a["summary"] or "")).lower()
                       for a in res)
    assert client.get("/api/news?q=zzzzнеттакого").json()["articles"] == []


def test_normalize_and_similarity():
    assert feeds.normalize_title("Новость дня! | Lenta.ru") == "новость дня"
    assert feeds.titles_similar(
        "Центробанк поднял ставку до 21%",
        "Центробанк поднял ставку до 21% — РИА")
    assert not feeds.titles_similar("Пожар на складе",
                                    "Новая модель OpenAI")
