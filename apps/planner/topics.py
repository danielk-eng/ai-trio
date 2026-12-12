"""Простой лексический теггер тем для новостей.

Тема определяется по ключевым корням в заголовке, аннотации и
категориях RSS — без внешних сервисов и моделей.
"""

from __future__ import annotations

from core.text import content_words

TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "технологии": (
        "ии", "нейро", "программ", "гаджет", "смартфон", "софт", "робот",
        "приложен", "кибер", "данн", "алгоритм", "квант", "чип", "linux",
        "apple", "google", "microsoft", "openai", "ai", "tech", "software",
        "hardware", "crypto", "startup", "app",
    ),
    "наука": (
        "учён", "исслед", "наук", "космос", "физик", "биолог", "медиц",
        "клинич", "геном", "вакцин", "телескоп", "nasa", "spacex",
        "science", "space", "study", "research", "medic", "climate",
    ),
    "экономика": (
        "рубл", "доллар", "эконом", "инфляц", "банк", "рынк", "акци",
        "нефт", "бюджет", "курс", "ставк", "инвест", "бизнес", "цен",
        "econom", "market", "stock", "inflation", "bank", "trade",
        "tariff", "finance",
    ),
    "политика": (
        "президент", "правител", "госдум", "выбор", "санкц", "минист",
        "закон", "полит", "сена", "парлам", "кремл", "мид", "власт",
        "election", "senat", "minister", "government", "politic",
        "president", "parliament", "law",
    ),
    "война": (
        "войн", "арми", "военн", "ракет", "обстрел", "фронт", "всу",
        "оборон", "war", "missile", "military", "army", "attack",
        "troops", "strike",
    ),
    "спорт": (
        "футбол", "хоккей", "матч", "гол", "чемпион", "олимп", "теннис",
        "баскетбол", "спорт", "турнир", "sport", "match", "league",
        "football", "hockey", "tennis", "boxing", "rugby", "cricket",
        "volleyball", "badminton", "marathon", "olympics",
    ),
    "культура": (
        "фильм", "кино", "книг", "музык", "театр", "выставк", "сериал",
        "концерт", "арт", "премьер", "музей", "art", "film", "music",
        "book", "movie", "festival", "museum",
    ),
    "происшествия": (
        "дтп", "пожар", "взрыв", "погиб", "пострада", "задержа", "арест",
        "суд", "полици", "преступ", "авари", "крушен", "crash", "fire",
        "arrest", "police", "court", "killed", "accident",
    ),
    "общество": (
        "школ", "образов", "транспорт", "метро", "жкх", "пенси", "дет",
        "погод", "город", "жител", "school", "weather", "city",
        "transport", "society",
    ),
}

TOPIC_OTHER = "прочее"

ALL_TOPICS = list(TOPIC_KEYWORDS) + [TOPIC_OTHER]


def detect_topic(*texts: str) -> str:
    """Тема по вхождению ключевых корней; при равенстве — первая тема."""
    joined = " ".join(t for t in texts if t)
    words = content_words(joined)
    if not words:
        return TOPIC_OTHER
    best, best_hits = TOPIC_OTHER, 0
    for topic, roots in TOPIC_KEYWORDS.items():
        # content_words даёт 4-буквенные стемы: совпадение — либо стем
        # начинается с корня (корень короче), либо корень со стема.
        hits = sum(
            1 for w in words
            if any(w.startswith(r) or (len(w) >= 3 and r.startswith(w))
                   for r in roots)
        )
        if hits > best_hits:
            best, best_hits = topic, hits
    return best
