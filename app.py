"""Serverless-входная точка ai-trio для Vercel.

Одно ASGI-приложение: три FastAPI-приложения смонтированы под
/companion, /planner, /quiz. SQLite-базы живут в /tmp (эфемерная ФС) и
синхронизируются с внешним хранилищем: на холодном старте скачиваются,
после каждого изменившего их запроса — заливаются обратно.

Бэкенд персистентности (по приоритету):
1. Postgres (Neon): env DATABASE_URL / POSTGRES_URL — снимки БД в
   таблице ai_trio_kv (app, data bytea). Вариант по умолчанию, т.к.
   Blob store на аккаунте создать нельзя (лимит Hobby).
2. Vercel Blob: env BLOB_READ_WRITE_TOKEN — файлы db/<app>.db в
   приватном store (если он появится).

Фоновые процессы не используются: companion-тикер живёт только в
lifespan под-приложения, который при mount не запускается — «жизнь»
персонажа догоняется лениво через /api/state (catch_up), ленты
planner/quiz обновляются по TTL при запросе.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Базы — только в /tmp: файловая система Vercel read-only вне /tmp.
_TMP = Path("/tmp") if os.environ.get("VERCEL") else ROOT / ".data"
_DATA_DIRS = {
    "companion": _TMP / "ai-trio" / "companion",
    "planner": _TMP / "ai-trio" / "planner",
    "quiz": _TMP / "ai-trio" / "quiz",
}
os.environ.setdefault("COMPANION_DATA_DIR", str(_DATA_DIRS["companion"]))
os.environ.setdefault("PLANNER_DATA_DIR", str(_DATA_DIRS["planner"]))
os.environ.setdefault("QUIZ_DATA_DIR", str(_DATA_DIRS["quiz"]))

_DB_FILES = {
    "companion": _DATA_DIRS["companion"] / "companion.db",
    "planner": _DATA_DIRS["planner"] / "planner.db",
    "quiz": _DATA_DIRS["quiz"] / "quiz.db",
}

_PG_URL = (os.environ.get("DATABASE_URL")
           or os.environ.get("POSTGRES_URL")
           or os.environ.get("POSTGRES_URL_NON_POOLING"))
_BLOB_TOKEN = os.environ.get("BLOB_READ_WRITE_TOKEN")
_PERSIST_ENABLED = bool(_PG_URL or _BLOB_TOKEN)


def _pg():
    import psycopg
    return psycopg.connect(_PG_URL, connect_timeout=10)


def _store_get(app: str) -> bytes | None:
    """Снимок БД из хранилища или None, если его ещё нет."""
    if _PG_URL:
        try:
            with _pg() as conn, conn.cursor() as cur:
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS ai_trio_kv ("
                    " app text PRIMARY KEY,"
                    " data bytea NOT NULL,"
                    " updated_at timestamptz NOT NULL DEFAULT now())")
                cur.execute(
                    "SELECT data FROM ai_trio_kv WHERE app=%s", (app,))
                row = cur.fetchone()
                return bytes(row[0]) if row else None
        except Exception:
            return None
    if _BLOB_TOKEN:
        try:
            from vercel.blob import sync as blob
            res = blob.get_blob(f"db/{app}.db", access="private")
            return res.body
        except Exception:
            return None
    return None


def _store_put(app: str, data: bytes) -> None:
    if _PG_URL:
        try:
            with _pg() as conn, conn.cursor() as cur:
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS ai_trio_kv ("
                    " app text PRIMARY KEY,"
                    " data bytea NOT NULL,"
                    " updated_at timestamptz NOT NULL DEFAULT now())")
                cur.execute(
                    "INSERT INTO ai_trio_kv(app, data, updated_at) "
                    "VALUES (%s, %s, now()) "
                    "ON CONFLICT(app) DO UPDATE SET "
                    " data=excluded.data, updated_at=now()",
                    (app, data))
        except Exception:
            pass
        return
    if _BLOB_TOKEN:
        try:
            from vercel.blob import put_blob
            import asyncio
            asyncio.run(put_blob(
                f"db/{app}.db", data, access="private",
                allow_overwrite=True,
                content_type="application/octet-stream"))
        except Exception:
            pass


def _persist_download() -> None:
    """Холодный старт: тянем базы из хранилища в /tmp до engine."""
    if not _PERSIST_ENABLED:
        return
    for app, db_path in _DB_FILES.items():
        try:
            data = _store_get(app)
            if data:
                db_path.parent.mkdir(parents=True, exist_ok=True)
                db_path.write_bytes(data)
        except Exception:
            pass  # хранилище пусто — приложение засеет демо-контент


_persist_download()

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import HTMLResponse, RedirectResponse  # noqa: E402

from apps.companion.app import create_app as create_companion  # noqa: E402
from apps.planner.app import create_app as create_planner  # noqa: E402
from apps.quiz.app import create_app as create_quiz  # noqa: E402

_APPS = {
    "companion": create_companion(),
    "planner": create_planner(),
    "quiz": create_quiz(),
}

_HOME_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ai-trio</title>
<style>
 body{font-family:system-ui,sans-serif;max-width:640px;margin:4rem auto;
      padding:0 1rem;color:#222}
 h1{font-size:1.4rem}
 a.card{display:block;border:1px solid #ddd;border-radius:12px;
        padding:1rem 1.25rem;margin:.75rem 0;text-decoration:none;
        color:inherit}
 a.card:hover{border-color:#888}
 a.card b{display:block;font-size:1.05rem}
 a.card span{color:#666;font-size:.9rem}
</style></head><body>
<h1>ai-trio</h1>
<p>Три приложения в одном проекте:</p>
<a class="card" href="/companion/"><b>Живой собеседник</b>
 <span>Персонаж с памятью и «жизнью» — чат, дневник, адаптация</span></a>
<a class="card" href="/planner/"><b>Командная консоль дня</b>
 <span>Новости (RSS + LinUCB), календарь, привычки</span></a>
<a class="card" href="/quiz/"><b>Фабрика опросников</b>
 <span>Викторины по трендам Wikipedia, повторение SM-2</span></a>
</body></html>"""


class PersistMiddleware:
    """После каждого HTTP-ответа заливает в хранилище базы, чей хэш
    изменился. Финальный чанк ответа отправляется только после
    завершения заливки — инстанс не «засыпает» до записи.
    """

    def __init__(self, app):
        self.app = app
        self._last_hash: dict[str, str] = {}
        self._syncing = False

    async def _sync(self) -> None:
        if not _PERSIST_ENABLED or self._syncing:
            return
        self._syncing = True
        try:
            for app, db_path in _DB_FILES.items():
                try:
                    if not db_path.is_file():
                        continue
                    data = db_path.read_bytes()
                    h = hashlib.sha256(data).hexdigest()
                    if self._last_hash.get(app) == h:
                        continue
                    await _run_in_thread(_store_put, app, data)
                    self._last_hash[app] = h
                except Exception:
                    pass
        finally:
            self._syncing = False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message):
            t = message["type"]
            if (t == "http.response.body"
                    and not message.get("more_body")) or \
                    t in ("http.response.pathsend",
                          "http.response.zerocopysend"):
                await self._sync()
            await send(message)

        await self.app(scope, receive, send_wrapper)


async def _run_in_thread(fn, *args):
    """Синхронная запись в хранилище не блокирует event loop."""
    import asyncio
    return await asyncio.to_thread(lambda: fn(*args))


app = FastAPI(title="ai-trio")
app.add_middleware(PersistMiddleware)


@app.get("/", include_in_schema=False)
def home() -> HTMLResponse:
    return HTMLResponse(_HOME_HTML)


for _name in _APPS:  # редирект /companion → /companion/ до mount'ов
    def _make(name: str):
        async def _redir():
            return RedirectResponse(f"/{name}/")
        return _redir
    app.get(f"/{_name}", include_in_schema=False)(_make(_name))


for _name, _sub in _APPS.items():
    app.mount(f"/{_name}", _sub)
