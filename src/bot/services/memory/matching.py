"""Поиск упомянутых людей и тем в тексте."""
from src.bot.services.memory.names import same_word, surname, words_of
from src.bot.services.memory.store import Subject


def find_mentioned(text: str, subjects: list[Subject]) -> list[Subject]:
    words = set(words_of(text))
    first_names = {words_of(s.name)[0] for s in subjects if s.user_id is not None and words_of(s.name)}

    def has(phrase: str, outsider: bool) -> bool:
        parts = [p for p in words_of(phrase) if len(p) > 1]
        # Чужого зовут так же, как кого-то из беседы: по одному имени речь скорее о своём.
        if outsider and len(parts) == 1 and parts[0] in first_names:
            return False
        return bool(parts) and all(any(same_word(p, w) for w in words) for p in parts)

    def mentioned(s: Subject) -> bool:
        outsider = s.user_id is None
        names = [s.name, *s.aliases]
        if not outsider:
            names += words_of(s.name)
        elif s.kind in ("teacher", "person"):
            names.append(surname(s.name) or "")
        return any(has(n, outsider) for n in names)

    return [s for s in subjects if mentioned(s)]
