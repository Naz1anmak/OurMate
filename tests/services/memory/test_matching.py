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


def _member(name):
    return [Subject(1, "member", name, [], 1)]


@pytest.mark.parametrize(("name", "word"), [
    ("Вера Ким", "верно"), ("Вера Ким", "верю"), ("Лена Ким", "лень"), ("Полина Ким", "полиция"),
    ("Слава Ким", "славно"), ("Максим Ким", "максимум"), ("Виктор Ким", "викторина"), ("Света Ким", "свет"),
    ("Иван Ким", "Иванов"), ("Пётр Ким", "Петров"),
])
def test_similar_words_are_not_names(name, word):
    assert find_mentioned(word, _member(name)) == []


@pytest.mark.parametrize(("name", "word"), [
    ("Павел Ким", "Павлу"), ("Оля Ким", "Олю"), ("Оля Ким", "Оле"), ("Андрей Ким", "Андрея"),
    ("Дмитрий Ким", "Дмитрию"), ("Игорь Ким", "Игорем"), ("Ян Островский", "Островского"),
    ("Ян Климович", "Климовичу"), ("Анна Белова", "Беловой"), ("Ян Белов", "Беловым"), ("Ольга Ким", "Ольги"),
])
def test_cases(name, word):
    assert find_mentioned(word, _member(name))


def test_teacher_alias_equal_to_member_name_is_ignored():
    teacher = Subject(3, "teacher", "Сидорова Анна Петровна", ["Анна"], None)
    assert find_mentioned("Анна придёт?", [ANNA, teacher]) == [ANNA]


def test_teacher_and_member_share_surname():
    teacher = Subject(3, "teacher", "Климович Пётр Ильич", [], None)
    member = Subject(1, "member", "Ян Климович", [], 1)
    assert find_mentioned("Климовичу сдал", [member, teacher]) == [member, teacher]
