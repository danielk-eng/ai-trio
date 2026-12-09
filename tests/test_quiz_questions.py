"""Тесты генерации вопросов: офлайн-шаблоны и парсинг LLM-ответов."""

import random

import pytest

from apps.quiz import questions as Q

TEXT = (
    "Байкал — глубочайшее озеро мира с максимальной глубиной 1642 метра. "
    "В нём сосредоточено около 20 процентов мировых запасов пресной воды. "
    "Возраст озера оценивается в 25–35 миллионов лет. "
    "В 1996 году озеро было включено в список Всемирного наследия ЮНЕСКО. "
    "Из Байкала вытекает река Ангара, а рядом работает Лимнологический "
    "институт. Летом туристы приезжают на остров Ольхон и посёлок Листвянка."
)


def _norm(s: str) -> str:
    return " ".join(s.strip().lower().split())


# ----------------------------------------------------------------------
# Офлайн-генерация
# ----------------------------------------------------------------------

def test_offline_generates_valid_questions():
    qs = Q.generate_offline("Байкал", TEXT, 5, 2.0, rng=random.Random(7))
    assert len(qs) == 5
    for q in qs:
        assert "___" in q.question
        assert q.answer and len(q.distractors) == 3
        assert q.answer not in q.distractors
        assert len({_norm(d) for d in q.distractors}) == 3
        assert q.qtype in Q.QUESTION_TYPES
        assert 1 <= q.difficulty <= 3
        assert q.explanation


def test_offline_dedupes_and_caps_per_sentence():
    cands = Q.offline_candidates("Байкал", TEXT, random.Random(3))
    qs = Q.select_questions(cands, 5, 2.0)
    keys = [q.span_key for q in qs]
    assert all(keys.count(k) <= 2 for k in keys)


def test_offline_year_question():
    qs = Q.generate_offline("Байкал", TEXT, 5, 1.0, rng=random.Random(11))
    years = [q for q in qs if q.qtype == "дата"]
    assert years, "в тексте есть 1996 — ожидается вопрос по дате"
    y = years[0]
    assert y.answer == "1996"
    assert all(d.isdigit() and d != "1996" for d in y.distractors)


def test_offline_entity_question_uses_text_entities():
    qs = [q for q in Q.offline_candidates("Байкал", TEXT, random.Random(5))
          if q.qtype in {"термин", "персона"}]
    assert qs
    for q in qs:
        assert q.answer not in q.question, "ответ не должен остаться в вопросе"
        assert all(_norm(d) != _norm(q.answer) for d in q.distractors)


def test_offline_options_shuffle_deterministic():
    q = Q.Question(question="x?", answer="да",
                   distractors=["нет", "может", "вряд ли"])
    assert Q.options_for(q, 42) == Q.options_for(q, 42)
    assert set(Q.options_for(q, 42)) == {"да", "нет", "может", "вряд ли"}


# ----------------------------------------------------------------------
# Парсинг LLM-ответов
# ----------------------------------------------------------------------

VALID = '''[
  {"question": "Какова глубина Байкала?", "answer": "1642 метра",
   "distractors": ["1000 метров", "2500 метров", "642 метра"],
   "explanation": "Максимальная глубина 1642 метра.",
   "type": "число", "difficulty": 2},
  {"question": "Когда Байкал внесли в список ЮНЕСКО?", "answer": "1996",
   "distractors": ["1986", "2006", "1916"], "explanation": "В 1996 году.",
   "type": "дата", "difficulty": 1}
]'''


def test_parse_valid_json():
    qs = Q.parse_llm_questions(VALID)
    assert len(qs) == 2
    assert qs[0].answer == "1642 метра"
    assert qs[0].qtype == "число"
    assert len(qs[0].distractors) == 3


def test_parse_fenced_and_noisy():
    qs = Q.parse_llm_questions(
        "Вот вопросы:\n```json\n" + VALID + "\n```\nГотово!")
    assert len(qs) == 2


def test_parse_dict_wrapper():
    qs = Q.parse_llm_questions('{"questions": ' + VALID + "}")
    assert len(qs) == 2


def test_parse_drops_invalid_items():
    raw = '''[
      {"question": "Нормальный вопрос?", "answer": "да",
       "distractors": ["нет", "да", "может быть"]},
      {"question": "", "answer": "пусто", "distractors": ["a", "b", "c"]},
      {"question": "Без дистракторов?", "answer": "x", "distractors": []},
      "не объект"
    ]'''
    # выживает один валидный элемент; дистрактор «да» отброшен как дубль
    qs = Q.parse_llm_questions(raw)
    assert len(qs) == 1
    assert qs[0].distractors == ["нет", "может быть"]


def test_parse_broken_json_raises():
    for bad in ("", "[{", "просто текст", '{"a": 1}', "[]",
                '[{"question": "q?"}]'):
        with pytest.raises(Q.QuestionParseError):
            Q.parse_llm_questions(bad)


def test_parse_normalizes_type_and_difficulty():
    qs = Q.parse_llm_questions(
        '[{"question": "Тест вопрос?", "answer": "ответ", '
        '"distractors": ["а", "б", "в"], "type": "странный", '
        '"difficulty": 9}]')
    assert qs[0].qtype == "факт"
    assert qs[0].difficulty == 3
