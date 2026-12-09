"""Офлайн-разбор русского естественно-язычного ввода в событие календаря.

Модуль переехал в общее ядро (`core/calparse.py`) — здесь остаётся
переэкспорт для совместимости импортов и тестов.
"""

from core.calparse import *  # noqa: F401,F403
from core.calparse import (MONTHS, WEEKDAYS, ParsedEvent,  # noqa: F401
                           parse_event_text)

__all__ = ["MONTHS", "WEEKDAYS", "ParsedEvent", "parse_event_text"]
