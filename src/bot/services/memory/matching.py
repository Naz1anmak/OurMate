"""Поиск упомянутых людей и тем в тексте с учётом русских окончаний."""
import re

from src.bot.services.memory.store import Subject

_WORD = re.compile(r"[a-zа-я0-9]+")
_PATRONYMIC = re.compile(r"(вич|вна|ична)$")


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace("ё", "е"))


def _same_word(name: str, word: str) -> bool:
    """«Иванов» ~ «Иванову», «Анна» ~ «Анне». Имена короче 4 букв — только целиком."""
    if name == word:
        return True
    if len(name) < 4:
        return False
    common = 0
    for a, b in zip(name, word):
        if a != b:
            break
        common += 1
    short = len(name) <= 5
    return common >= len(name) - (1 if short else 2) and len(word) - common <= (2 if len(name) == 4 else 3)


def _has_phrase(phrase: str, words: set[str]) -> bool:
    parts = [p for p in _words(phrase) if len(p) > 1]
    return bool(parts) and all(any(_same_word(p, w) for w in words) for p in parts)


def find_mentioned(text: str, subjects: list[Subject]) -> list[Subject]:
    words = set(_words(text))
    member_words = {w for s in subjects if s.user_id is not None for w in _words(s.name)}

    def mentioned(s: Subject) -> bool:
        if any(_has_phrase(n, words) for n in (s.name, *s.aliases)):
            return True
        if s.kind in ("event", "topic"):
            return False
        # Человека обычно зовут одним словом. У чужих одного имени мало, если так же зовут кого-то из беседы.
        single = [w for w in _words(s.name) if len(w) > 1 and not _PATRONYMIC.search(w)]
        if s.user_id is None:
            single = [w for w in single if len(w) > 4 and w not in member_words]
        return any(_same_word(n, w) for n in single for w in words)

    return [s for s in subjects if mentioned(s)]
