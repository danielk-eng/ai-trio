"""Генерация вопросов викторины: LLM-конвейер и офлайн-шаблоны.

LLM-путь: промпт просит JSON-массив объектов
{question, answer, distractors[3], explanation, type, difficulty};
ответ парсится с валидацией (parse_llm_questions) — битый JSON ведёт к
повторной попытке, затем к офлайн-фолбэку.

Офлайн-путь: cloze-вопросы по фактам текста — пропускаются годы, числа
и именованные сущности (эвристика по заглавным буквам); дистракторы —
однотипные сущности из того же текста или пертурбации чисел/дат.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import asdict, dataclass, field

QUESTION_TYPES = (
    "факт", "дата", "число", "персона", "место", "событие", "термин",
)


class QuestionParseError(ValueError):
    """Ответ LLM не удалось разобрать в валидный список вопросов."""


@dataclass
class Question:
    question: str
    answer: str
    distractors: list[str]
    explanation: str = ""
    qtype: str = "факт"
    difficulty: int = 2
    span_key: str = ""           # служебный: предложение-источник (для дедупликации)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("span_key", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Question":
        return cls(
            question=str(d["question"]), answer=str(d["answer"]),
            distractors=[str(x) for x in d.get("distractors", [])],
            explanation=str(d.get("explanation", "")),
            qtype=str(d.get("qtype", "факт")),
            difficulty=int(d.get("difficulty", 2)))


# ======================================================================
# LLM-генерация: промпт и парсинг
# ======================================================================

def build_llm_messages(
    title: str,
    text: str,
    count: int,
    difficulty_label: str,
    type_hint: str = "",
) -> list[dict]:
    """Сообщения для chat(): просим строгий JSON без markdown."""
    types = ", ".join(QUESTION_TYPES)
    hint = f" Предпочтительные типы вопросов: {type_hint}." if type_hint else ""
    return [
        {"role": "system", "content": (
            "Ты — генератор вопросов для учебной викторины по тексту "
            "статьи. Отвечай СТРОГО JSON-массивом без markdown-обёрток "
            "и комментариев. Каждый элемент: {\"question\": str, "
            "\"answer\": str, \"distractors\": [str, str, str], "
            "\"explanation\": str, \"type\": один из [" + types + "], "
            "\"difficulty\": 1|2|3}. Требования: вопросы только по "
            "содержанию текста; answer — короткий точный ответ; "
            "дистракторы правдоподобные, но неверные и не совпадающие "
            "с ответом; explanation — одно предложение из текста.")},
        {"role": "user", "content": (
            f"Тема статьи: «{title}». Составь {count} {difficulty_label} "
            f"вопросов по тексту ниже.{hint}\n\n{text}")},
    ]


def parse_llm_questions(raw: str) -> list[Question]:
    """Разбирает ответ LLM в список Question.

    Терпим к ```json-обёрткам и прозе вокруг массива; невалидные
    элементы пропускаются. Если ни одного вопроса — QuestionParseError.
    """
    data = _extract_json(raw)
    if data is None:
        raise QuestionParseError("в ответе нет JSON-массива")
    if isinstance(data, dict):
        for key in ("questions", "items", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise QuestionParseError("JSON не является массивом")
    questions = [q for q in (_clean_item(it) for it in data) if q]
    if not questions:
        raise QuestionParseError("ни один элемент не прошёл валидацию")
    return questions


def _extract_json(raw: str):
    text = raw.strip()
    text = re.sub(r"^```(?:json|JSON)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except (json.JSONDecodeError, ValueError):
            pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except (json.JSONDecodeError, ValueError):
            pass
    return None


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def _clean_item(it) -> Question | None:
    if not isinstance(it, dict):
        return None
    question = str(it.get("question") or "").strip()
    answer = str(it.get("answer") or "").strip()
    if not (5 <= len(question) <= 400) or not (1 <= len(answer) <= 120):
        return None
    raw_d = it.get("distractors") or it.get("options") or []
    if not isinstance(raw_d, list):
        return None
    distractors, seen = [], {_norm(answer)}
    for d in raw_d:
        d = str(d).strip()
        if not d or len(d) > 120 or _norm(d) in seen:
            continue
        seen.add(_norm(d))
        distractors.append(d)
    if len(distractors) < 2:
        return None
    qtype = str(it.get("type") or it.get("qtype") or "факт").lower()
    if qtype not in QUESTION_TYPES:
        qtype = "факт"
    try:
        difficulty = int(it.get("difficulty", 2))
    except (TypeError, ValueError):
        difficulty = 2
    return Question(
        question=question, answer=answer, distractors=distractors[:3],
        explanation=str(it.get("explanation") or "")[:400],
        qtype=qtype, difficulty=max(1, min(3, difficulty)))


# ======================================================================
# Офлайн-генерация: cloze-вопросы по фактам текста
# ======================================================================

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
_YEAR_RE = re.compile(r"(?<![\d.,])((?:1[0-9]{3}|20[0-9]{2}))(?![\d.,])")
_NUMBER_RE = re.compile(r"(?<![\d.,А-ЯЁа-яёA-Za-z-])"
                        r"(\d[\d\u00a0 ]*(?:[.,]\d+)?)(?![\d.,])")
_ENTITY_RE = re.compile(
    r"(?<![А-ЯЁа-яёA-Za-z0-9-])"
    r"((?:[А-ЯЁ][а-яё-]{2,}|[A-Z][a-z-]{2,}|[A-ZА-ЯЁ]{2,})"
    r"(?:[ \u00a0]+(?:[А-ЯЁ][а-яё-]{2,}|[A-Z][a-z-]{2,}|[A-ZА-ЯЁ]{2,})){0,2})")

# Слова-единицы после числа: «1642 метра» — не год, а величина.
_UNIT_AFTER = {
    "метра", "метров", "метр", "километров", "километра", "км", "м",
    "кв", "кг", "т", "г", "мл", "л", "лет", "месяцев", "дней", "часов",
    "минут", "секунд", "недель", "миллионов", "миллиона", "миллиардов",
    "миллиарда", "млн", "млрд", "тыс", "тыс.", "процентов", "процента",
    "раз", "раза", "человек", "жителей", "станций", "команд", "сборных",
    "кубитами", "кубит", "кубитов", "титулов", "томов", "планет",
    "астронавтов", "квадратных", "островов", "языков", "штук",
    "экземпляров", "страниц", "слов", "%",
}

_PERSON_GIVEN = {
    "алан", "александр", "андрей", "борис", "владимир", "гарри", "джон",
    "иван", "лев", "ли", "михаил", "нил", "николай", "пётр", "петр",
    "питер", "ричард", "сергей", "юрий", "яков", "charles", "john",
    "richard", "alan", "neil", "peter",
}
_ENTITY_BAN = {
    "что", "это", "его", "она", "они", "как", "так", "год", "году",
    "лет", "при", "для", "над", "под", "про", "раз", "сам",
}
_SENT_START_BAN = _ENTITY_BAN | {
    "the", "в", "на", "с", "и", "о", "у", "по", "за", "от", "до", "не",
}


# Знаки ударения из Wikipedia (combining accents) ломают сущности.
_ACCENT_RE = re.compile(r"[\u0300-\u036f]")


def _sentences(text: str) -> list[str]:
    text = _ACCENT_RE.sub("", text.replace("\n", " "))
    out = []
    for s in _SENT_SPLIT.split(text):
        s = s.strip()
        if 40 <= len(s) <= 320 and re.search(r"[а-яёА-ЯЁ]", s):
            out.append(s)
    return out


def _cloze(sentence: str, start: int, end: int) -> str:
    before = sentence[:start].rstrip(" ,;:")
    after = sentence[end:].lstrip(" ,;:")
    return f"Продолжите фразу из статьи: «{before} ___ {after}»"


def _fmt_like(template: str, value: float) -> str:
    """Форматирует число в стиле исходной строки (пробелы, запятая)."""
    if "." in template:
        return f"{value:.0f}" if value == int(value) else f"{value:.1f}"
    if "," in template:
        return (f"{value:.1f}".replace(".", ",")
                if value != int(value) else f"{int(value)}")
    if "\u00a0" in template:
        return f"{int(round(value)):,}".replace(",", "\u00a0")
    if " " in template:
        return f"{int(round(value)):,}".replace(",", " ")
    return str(int(round(value)))


def _year_distractors(year: int, pool: list[int], rng: random.Random) -> list[str]:
    cands = [y for y in pool if y != year]
    for d in (1, 2, 3, 4, 5, 7, 10, 20, 50, 100):
        cands += [year + d, year - d]
    rng.shuffle(cands)
    out, seen = [], {str(year)}
    for y in cands:
        s = str(y)
        if 1000 <= y <= 2200 and s not in seen:
            seen.add(s)
            out.append(s)
        if len(out) == 3:
            break
    return out


def _num_distractors(raw: str, pool: list[str], rng: random.Random) -> list[str]:
    try:
        n = float(raw.replace("\u00a0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        n = 0.0
    cands = [p for p in pool if p != raw]
    for f in (n * 2, n / 2, n + 1, n - 1, n * 1.1, n * 0.9, n + 10, n - 10,
              n * 10, n + 100):
        if f > 0 and abs(f - n) > 1e-9:
            cands.append(_fmt_like(raw, f))
    rng.shuffle(cands)
    out, seen = [], {_norm(raw)}
    for c in cands:
        if _norm(c) not in seen:
            seen.add(_norm(c))
            out.append(c)
        if len(out) == 3:
            break
    return out


def _entity_distractors(ent: str, pool: list[str],
                        rng: random.Random) -> list[str]:
    def related(a: str, b: str) -> bool:
        na, nb = _norm(a), _norm(b)
        return na == nb or na in nb or nb in na
    cands = [p for p in pool if not related(p, ent)]
    rng.shuffle(cands)
    out = list(dict.fromkeys(cands))[:3]
    words = ent.split()
    if len(out) < 3 and len(words) > 1:
        out.append(" ".join(reversed(words)))
    if len(out) < 3 and len(words) > 1:
        out.append(words[0])
    if len(out) < 3:
        out.append(ent[::-1].title())
    return out[:3]


def _entity_type(ent: str) -> str:
    words = ent.split()
    first = re.sub(r"[^А-ЯЁа-яёA-Za-z]", "", words[0]).lower()
    if len(words) == 2 and (first in _PERSON_GIVEN
                            or re.search(r"(ович|евич|вич|вна|овна|евна)$",
                                         words[1].lower())):
        return "персона"
    return "термин"


def offline_candidates(
    title: str,
    text: str,
    rng: random.Random | None = None,
) -> list[Question]:
    """Все кандидаты-вопросы из текста (без отбора по сложности/весам)."""
    rng = rng or random.Random()
    sentences = _sentences(text)
    years_pool = [int(y) for s in sentences
                  for y in _YEAR_RE.findall(s)]

    def is_year_str(raw: str) -> bool:
        val = raw.replace("\u00a0", "").replace(" ", "")
        return val.isdigit() and 1500 <= int(val) <= 2099

    nums_pool = [m.group(1).strip() for s in sentences
                 for m in _NUMBER_RE.finditer(s)
                 if not is_year_str(m.group(1).strip())]
    ents_pool: list[str] = []
    for s in sentences:
        sent_start = len(s) - len(s.lstrip("«\"'( "))
        for m in _ENTITY_RE.finditer(s):
            e = m.group(1).strip()
            if _norm(e) in _ENTITY_BAN or \
                    (m.start(1) <= sent_start and len(e.split()) == 1):
                continue
            if _norm(e) not in {_norm(x) for x in ents_pool}:
                ents_pool.append(e)
    title_norm = _norm(title)
    out: list[Question] = []
    for si, s in enumerate(sentences):
        used_spans: list[tuple[int, int]] = []
        made = 0

        def free(span: tuple[int, int]) -> bool:
            return all(span[1] <= u[0] or span[0] >= u[1] for u in used_spans)

        def _next_word(pos: int) -> str:
            m2 = re.match(r"\s*([а-яёa-z]+)", s[pos:], re.IGNORECASE)
            return m2.group(1).lower() if m2 else ""

        for m in _YEAR_RE.finditer(s):
            if made >= 2 or not free(m.span(1)):
                continue
            if _next_word(m.end(1)) in _UNIT_AFTER:
                continue  # «1642 метра» — величина, а не год
            year = int(m.group(1))
            ds = _year_distractors(year, years_pool, rng)
            if len(ds) < 3:
                continue
            out.append(Question(
                question=_cloze(s, m.start(1), m.end(1)),
                answer=str(year), distractors=ds, explanation=s,
                qtype="дата", difficulty=1, span_key=s[:60]))
            used_spans.append(m.span(1))
            made += 1
        for m in _NUMBER_RE.finditer(s):
            raw = m.group(1).strip()
            if made >= 2 or not free(m.span(1)) or not raw:
                continue
            val = raw.replace("\u00a0", "").replace(" ", "")
            year_like = val.isdigit() and 1500 <= int(val) <= 2099
            if year_like and _next_word(m.end(1)) not in _UNIT_AFTER:
                continue  # это год — обрабатывается выше
            if len(val) < 2 and "." not in raw and "," not in raw:
                continue  # слишком тривиальное число
            ds = _num_distractors(raw, nums_pool, rng)
            if len(ds) < 3:
                continue
            out.append(Question(
                question=_cloze(s, m.start(1), m.end(1)),
                answer=raw, distractors=ds, explanation=s,
                qtype="число", difficulty=2, span_key=s[:60]))
            used_spans.append(m.span(1))
            made += 1
        sent_start = len(s) - len(s.lstrip("«\"'( "))
        for m in _ENTITY_RE.finditer(s):
            ent = m.group(1).strip()
            words = ent.split()
            if (made >= 2 or not free(m.span(1))
                    or _norm(ent) == title_norm
                    or _norm(ent) in _ENTITY_BAN):
                continue
            if m.start(1) <= sent_start and len(words) == 1:
                continue  # одно слово в начале — может быть обычным
            if m.start(1) <= sent_start and \
                    _norm(words[0]) in _SENT_START_BAN:
                continue
            ds = _entity_distractors(ent, ents_pool, rng)
            if len(ds) < 3:
                continue
            out.append(Question(
                question=_cloze(s, m.start(1), m.end(1)),
                answer=ent, distractors=ds, explanation=s,
                qtype=_entity_type(ent), difficulty=3, span_key=s[:60]))
            used_spans.append(m.span(1))
            made += 1
    return out


def select_questions(
    candidates: list[Question],
    count: int,
    target_difficulty: float,
    type_weights: dict[str, float] | None = None,
) -> list[Question]:
    """Отбор викторины из кандидатов: веса типов и целевая сложность.

    score = 2·вес_типа − 0.4·|сложность − цель|; веса типов — внимание
    к слабым местам из адаптации. Ограничения: ≤2 вопроса на предложение
    и ≤60% вопросов одного типа.
    """
    weights = type_weights or {}
    type_cap = max(2, round(count * 0.6))
    ranked = sorted(
        candidates,
        key=lambda q: -(2.0 * weights.get(q.qtype, 1.0)
                        - 0.4 * abs(q.difficulty - target_difficulty)))
    picked: list[Question] = []
    per_type: dict[str, int] = {}
    per_span: dict[str, int] = {}
    seen_q: set[str] = set()
    for q in ranked:
        key = _norm(q.question)
        if (key in seen_q or per_type.get(q.qtype, 0) >= type_cap
                or per_span.get(q.span_key, 0) >= 2):
            continue
        seen_q.add(key)
        per_type[q.qtype] = per_type.get(q.qtype, 0) + 1
        per_span[q.span_key] = per_span.get(q.span_key, 0) + 1
        picked.append(q)
        if len(picked) >= count:
            break
    return picked


def generate_offline(
    title: str,
    text: str,
    count: int,
    target_difficulty: float,
    type_weights: dict[str, float] | None = None,
    rng: random.Random | None = None,
) -> list[Question]:
    """Полный офлайн-конвейер: кандидаты → отбор."""
    rng = rng or random.Random()
    cands = offline_candidates(title, text, rng)
    return select_questions(cands, count, target_difficulty, type_weights)


def options_for(question: Question, seed: int) -> list[str]:
    """Перемешанные варианты ответа (детерминированно по seed)."""
    opts = [question.answer] + list(question.distractors)
    random.Random(seed).shuffle(opts)
    return opts
