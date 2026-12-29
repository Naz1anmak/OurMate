"""Русские имена: сравнение с учётом падежей и поиск фамилии в ФИО."""
import re

_WORD = re.compile(r"[a-zа-я0-9]+")
_PATRONYMIC = re.compile(r"(вич|вна|ична)$")

_ADJECTIVE = frozenset("ий ый ой ого его ому ему им ым ом ем ая яя ую юю".split())
_HARD_VOWEL = frozenset("а ы и е у ой ою".split())
_SOFT_VOWEL = frozenset("я и е ю ей ею ь".split())
_SOFT_CONSONANT = frozenset("ь й я и е ю ем ом".split())
_HARD_CONSONANT = frozenset(["", "а", "у", "е", "ом", "ем", "ым"])


def norm(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split()).rstrip(".!")


def words_of(text: str) -> list[str]:
    return _WORD.findall(norm(text))


def _forms(name: str) -> list[tuple[str, frozenset[str]]]:
    """Основы слова и окончания, которые к ним подходят."""
    last = name[-1]
    if last in "ьй":
        forms = [(name[:-1], _SOFT_CONSONANT)]
        if len(name) > 5 and name[-2:] in ("ий", "ый", "ой"):
            forms.append((name[:-2], _ADJECTIVE))
        return forms
    if last == "я":
        # У «Оля» в родительном «Оли», а «ь» дало бы «Поля» ~ «поль»: оставляем только гласные.
        return [(name[:-1], _SOFT_VOWEL - {"ь"})]
    if last in "аеиуыю":
        return [(name[:-1], _HARD_VOWEL)]
    if last == "о" or not last.isalpha():
        return []
    forms = [(name, _HARD_CONSONANT)]
    if len(name) > 4 and name[-2] in "ео":  # Павел — Павла
        forms.append((name[:-2] + last, _HARD_CONSONANT - {""}))
    return forms


def same_word(name: str, word: str) -> bool:
    """«Иванов» ~ «Иванову», «Анна» ~ «Анне», но не «Максим» ~ «максимум»."""
    if name == word:
        return True
    if len(name) < 3:
        return False
    return any(word.startswith(stem) and word[len(stem):] in endings for stem, endings in _forms(name))


def surname(name: str) -> str | None:
    """Фамилия из «Фамилия Имя Отчество» или «Имя Отчество Фамилия»; None — фамилии нет."""
    words = words_of(name)
    if len(words) > 1 and _PATRONYMIC.search(words[1]):
        return words[2] if len(words) > 2 else None
    if len(words) == 1 and words[0].endswith(("овна", "евна", "ична")):
        return None
    return words[0] if words else None
