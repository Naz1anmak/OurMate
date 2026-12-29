"""Кого имели в виду: падежи, прозвища, короткие имена."""
import pytest

from src.bot.services.memory.matching import find_mentioned
from src.bot.services.memory.store import Subject

ANNA = Subject(1, "member", "Анна Иванова", ["Анька"], 10)
YAN = Subject(2, "member", "Ян Ким", [], 11)
TEACHER = Subject(3, "teacher", "Сидоров Анна Петровна", ["АП"], None)
EXAM = Subject(4, "event", "зачёт по физике", [], None)


@pytest.mark.parametrize(("text", "expected"), [
    ("спроси у Ивановой", [ANNA]),
    ("Анне привет", [ANNA]),          # имя совпало и у преподавателя, но так зовут участницу
    ("анька опять", [ANNA]),
    ("был у Сидорова вчера", [TEACHER]),
    ("Сидорову сдали", [TEACHER]),
    ("АП звала", [TEACHER]),
    ("янтарь красивый", []),          # «Ян» внутри другого слова
    ("где Ян?", [YAN]),
    ("зачета по физике не будет", [EXAM]),
    ("зачёт сдал", []),
    ("", []),
])
def test_find_mentioned(text, expected):
    assert find_mentioned(text, [ANNA, YAN, TEACHER, EXAM]) == expected
