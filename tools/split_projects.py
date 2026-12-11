#!/usr/bin/env python3
"""Split the ai-trio monorepo into three standalone project folders.

Rebuilds companion/, planner/, quiz/ next to the monorepo from current main.
Usage: python3 tools/split_projects.py
"""
import re
import shutil
import subprocess
from pathlib import Path

SRC = Path("/home/anone/Изображения/Проекты/разработка/ai-trio")
DST = Path("/home/anone/Изображения/Проекты/разработка")

COMMON_TESTS = ["conftest.py", "test_adaptation.py", "test_bandit.py", "test_llm.py",
                "test_llm_offline.py", "test_memory.py", "test_persona.py", "test_text.py"]
APPS = {
    "companion": {
        "title": "Живой собеседник",
        "blurb": "Персонаж с характером, эмоциями и собственной жизнью: живёт по распорядку, пишет первым, помнит разговоры и адаптируется к собеседнику.",
        "tests": ["test_companion_api.py", "test_companion_features.py"],
        "readme_sec": "### companion (этап 1)",
        "shots": "companion-",
    },
    "planner": {
        "title": "Личный календарь и новости",
        "blurb": "Персональная страница: новостная лента с ранжированием бандитом LinUCB по вашим реакциям, календарь с NL-вводом, трекер привычек с геймификацией.",
        "tests": ["test_calparse.py", "test_feeds.py", "test_habits.py", "test_planner_api.py", "test_planner_features.py"],
        "readme_sec": "### planner (этап 2)",
        "shots": "planner-",
    },
    "quiz": {
        "title": "Фабрика опросников",
        "blurb": "Викторины по популярным темам Wikipedia: тренды → статья → вопросы; сложность и типы вопросов адаптируются под ваши ответы.",
        "tests": ["test_quiz_api.py", "test_quiz_features.py", "test_quiz_questions.py"],
        "readme_sec": "### quiz «Вечерняя викторина» (этап 3)",
        "shots": "quiz-",
    },
}

readme = (SRC / "README.md").read_text(encoding="utf-8")

def extract_section(start_marker: str) -> str:
    """Extract a ### section until the next ### or ## heading."""
    i = readme.index(start_marker)
    rest = readme[i:]
    m = re.search(r"\n#{2,3} ", rest[len(start_marker):])
    end = len(start_marker) + (m.start() if m else len(rest) - len(start_marker))
    return rest[:end].strip()

def extract_h2(title: str) -> str:
    i = readme.index(f"## {title}")
    rest = readme[i:]
    m = re.search(r"\n## ", rest[3:])
    end = 3 + (m.start() if m else len(rest) - 3)
    return rest[:end].strip()

shared_sections = ""
for sec in ["Данные и сброс", "Внешние сервисы", "Опорные идеи", "Тесты"]:
    try:
        shared_sections += "\n\n" + extract_h2(sec)
    except ValueError:
        pass

for app, meta in APPS.items():
    root = DST / app
    if root.exists():
        shutil.rmtree(root)
    # layout
    (root / "apps").mkdir(parents=True)
    shutil.copy2(SRC / "apps/__init__.py", root / "apps/__init__.py")
    shutil.copytree(SRC / "apps" / app, root / "apps" / app, ignore=shutil.ignore_patterns("__pycache__", "data"))
    shutil.copytree(SRC / "core", root / "core", ignore=shutil.ignore_patterns("__pycache__"))
    # tests
    (root / "tests").mkdir()
    for t in COMMON_TESTS + meta["tests"]:
        shutil.copy2(SRC / "tests" / t, root / "tests" / t)
    # project files
    for f in ["requirements.txt", ".env.example", ".gitignore"]:
        shutil.copy2(SRC / f, root / f)
    (root / "Makefile").write_text(
        ".PHONY: run test install\n\ninstall:\n\tpip install -r requirements.txt\n\n"
        f"run:\n\tpython -m apps.{app}\n\ntest:\n\tpython -m pytest tests/ -q\n", encoding="utf-8")
    # screenshots
    (root / "docs/screenshots").mkdir(parents=True)
    for png in (SRC / "docs/screenshots").glob(f"{meta['shots']}*.png"):
        shutil.copy2(png, root / "docs/screenshots" / png.name)
    # README
    try:
        app_section = extract_section(meta["readme_sec"])
    except ValueError:
        app_section = ""
    header = (
        f"# {meta['title']}\n\n{meta['blurb']}\n\n"
        f"Приложение построено на собственном ИИ-ядре `core/` (входит в этот репозиторий): "
        f"OpenAI-совместимый LLM-клиент (cloud.ru Foundation Models) с контекстным офлайн-движком, "
        f"memory stream, веса адаптации с журналом и сбросом, бандит LinUCB, персона/эмоции. "
        f"**Всё работает без внешних ключей**: с `CLOUDRU_API_KEY` генерация идёт через LLM, без него — "
        f"через встроенный офлайн-движок.\n\n"
        f"## Быстрый старт\n\n```bash\npip install -r requirements.txt\npython -m apps.{app}\n```\n"
    )
    (root / "README.md").write_text(header + "\n" + app_section + shared_sections + "\n", encoding="utf-8")
    # git
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=Devin", "-c", "user.email=158243242+devin-ai-integration[bot]@users.noreply.github.com",
                    "commit", "-q", "-m", f"{meta['title']}: standalone-сборка из монорепо ai-trio"], cwd=root, check=True)
    print(f"{app}: ok")
print("done")
