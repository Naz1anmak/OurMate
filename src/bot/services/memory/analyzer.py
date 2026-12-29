"""Ночной анализ: переписка кусками уходит модели, вернувшиеся операции проверяются и применяются."""
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from src.bot.services.birthday_service import birthday_service
from src.bot.services.llm_service import LLMRejectedError, LLMServiceError, request_json
from src.bot.services.memory.collector import member_name, roster
from src.bot.services.memory.matching import find_mentioned
from src.bot.services.memory.prompt import ANALYZE_SYSTEM, STATUS_NOTES
from src.bot.services.memory.store import Fact, MemoryStore, RawMessage, Subject, memory_store
from src.config.settings import MEMORY_EXCLUDE_IDS, TIMEZONE

logger = logging.getLogger(__name__)

CHUNK_CHARS = 40_000
MAX_FACT_CHARS = 300
# Меньше уже не делим: такой кусок проще пропустить, чем искать в нём одно сообщение.
MIN_SPLIT = 20
MAX_NAME_CHARS = 80
FACT_KINDS = frozenset({"fact", "attitude", "joke", "style"})
SUBJECT_KINDS = frozenset({"teacher", "person", "event", "topic"})


def split_chunks(messages: list[RawMessage], limit: int = CHUNK_CHARS) -> list[list[RawMessage]]:
    """Режет по самой длинной паузе во второй половине куска, чтобы не рвать разговор."""
    chunks, start = [], 0
    while start < len(messages):
        end, size, half = start, 0, start + 1
        while end < len(messages) and (end == start or size + len(messages[end].text) <= limit):
            size += len(messages[end].text)
            end += 1
            if size <= limit / 2:
                half = end
        if end < len(messages):
            cuts = range(min(half, end), end + 1)
            end = max(cuts, key=lambda i: messages[i].ts - messages[i - 1].ts)
        chunks.append(messages[start:end])
        start = end
    return chunks


def parse_ops(raw: str) -> list:
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    data = json.loads(text)  # JSONDecodeError — подкласс ValueError
    ops = data.get("ops") if isinstance(data, dict) else None
    if not isinstance(ops, list):
        raise ValueError("в ответе модели нет списка ops")
    return ops


def _excluded_names() -> list[str]:
    return [member_name(u.user_id, u.name) for u in birthday_service.users if u.user_id in MEMORY_EXCLUDE_IDS]


def _name_key(name: str) -> frozenset[str]:
    """Имя без учёта порядка слов: «Иванова Анна» и «Анна Иванова» — один человек."""
    return frozenset(name.casefold().replace("ё", "е").split())


def _clean(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value if 0 < len(value) <= limit else None


def _is_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _one_of(value, allowed: frozenset[str]) -> bool:
    return isinstance(value, str) and value in allowed


class MemoryAnalyzer:
    def __init__(self, store: MemoryStore = memory_store,
                 llm: Callable[[str, str], Awaitable[str]] = request_json,
                 roster: Callable[[], dict[int, str]] = roster,
                 excluded_names: Callable[[], list[str]] = _excluded_names,
                 bot_name: str | None = None) -> None:
        self.store = store
        self.chunk_limit = CHUNK_CHARS
        self._llm = llm
        self._roster = roster
        self._excluded_names = excluded_names
        self.bot_name = bot_name

    async def run(self, max_chunks: int | None = None) -> int:
        """Разбирает накопленное. Сбой останавливает запуск: остаток дождётся следующего."""
        chunks = split_chunks(await self.store.pending(), self.chunk_limit)[:max_chunks]
        for number, chunk in enumerate(chunks, 1):
            await self._process_or_split(chunk)
            logger.info("память: разобран кусок %s/%s, сообщений: %s", number, len(chunks), len(chunk))
        return len(chunks)

    async def _process_or_split(self, chunk: list[RawMessage]) -> None:
        """Кусок, с которым модель не справляется, делим и пропускаем только сбойную часть.

        Если не удались две соседние части, дело не в сообщениях: бросаем ошибку сразу, не перебирая остальные.
        """
        try:
            await self._process(chunk)
            return
        except (ValueError, LLMRejectedError):
            if len(chunk) <= MIN_SPLIT:
                raise
        middle = len(chunk) // 2
        failed, error = [], None
        for part in (chunk[:middle], chunk[middle:]):
            try:
                await self._process_or_split(part)
            except (ValueError, LLMRejectedError) as exc:
                if failed or len(part) > MIN_SPLIT:
                    raise
                failed, error = part, exc
        if failed:
            logger.warning("память: пропущено сообщений: %s, модель не справилась: %s", len(failed), error)
            await self.store.apply([], failed, failed[-1].ts)

    async def _process(self, chunk: list[RawMessage]) -> None:
        subjects = await self.store.subjects()
        members = {s.user_id: s.name for s in subjects if s.user_id is not None}
        members |= {m.user_id: m.name for m in chunk} | self._roster()

        authors = {m.user_id for m in chunk}
        mentioned = {s.id for s in find_mentioned("\n".join(m.text for m in chunk), subjects)}
        relevant = [s for s in subjects if s.user_id in authors or s.id in mentioned]
        facts = await self.store.facts([s.id for s in relevant], ("active", "disputed", "forgotten"))

        prompt = self._render(chunk, members, subjects, relevant, facts)
        ops = await self._ask(prompt)
        checked = self._check(ops, members, {f.id for f in facts if f.status != "forgotten"})
        if len(checked) < len(ops):
            logger.info("память: отброшено операций: %s из %s", len(ops) - len(checked), len(ops))
        await self.store.apply(checked, chunk, chunk[-1].ts)

    async def _ask(self, prompt: str) -> list:
        try:
            return parse_ops(await self._llm(ANALYZE_SYSTEM, prompt))
        except (ValueError, LLMServiceError) as exc:
            logger.warning("память: ответ модели не разобран, повторяю: %s", exc)
            return parse_ops(await self._llm(ANALYZE_SYSTEM, prompt))

    def _render(self, chunk: list[RawMessage], members: dict[int, str], subjects: list[Subject],
                relevant: list[Subject], facts: list[Fact]) -> str:
        aliases = {s.user_id: s.aliases for s in subjects if s.user_id is not None}
        parts = ["УЧАСТНИКИ (user_id: имя)"]
        for user_id, name in members.items():
            also = f" (также: {', '.join(aliases[user_id])})" if aliases.get(user_id) else ""
            parts.append(f"{user_id}: {name}{also}")

        parts.append("\nДРУГИЕ ЛЮДИ, СОБЫТИЯ И ТЕМЫ")
        for s in subjects:
            if s.user_id is None:
                parts.append(f"{s.kind}: {s.name}" + (f" (также: {', '.join(s.aliases)})" if s.aliases else ""))

        parts.append("\nЧТО УЖЕ ИЗВЕСТНО")
        for s in relevant:
            parts.append(f"{s.name}:")
            for f in (f for f in facts if f.subject_id == s.id):
                if f.status == "forgotten":
                    parts.append(f"  ЗАПРЕЩЕНО записывать снова: {f.text}")
                else:
                    own = ", сам" if f.source == "self" else ""
                    parts.append(f"  #{f.id} [{f.kind}{STATUS_NOTES.get(f.status, '')}{own}] {f.text}")

        if excluded := self._excluded_names():
            parts.append("\nОБ ЭТИХ ЛЮДЯХ НИЧЕГО НЕ ЗАПИСЫВАЙ: " + ", ".join(excluded))

        if self.bot_name:
            parts.append(f"\nВ ЧАТЕ ЕСТЬ БОТ ПО ИМЕНИ «{self.bot_name}». Обращения к нему и разговоры о боте "
                         "не относятся к реальному человеку с таким именем. О боте ничего не записывай.")

        parts.append("\nПЕРЕПИСКА")
        by_id = {m.message_id: m for m in chunk}
        for m in chunk:
            when = datetime.fromtimestamp(m.ts, TIMEZONE).strftime("%d.%m.%Y %H:%M")
            target = by_id.get(m.reply_to_id)
            reply = f" → {target.name}" if target else ""
            # Одной строкой: переносом можно было бы подделать чужую реплику.
            parts.append(" ".join(f"[{when}] {m.name} ({m.user_id}){reply}: {m.text}".split()))
        return "\n".join(parts)

    def _check(self, ops: list, members: dict[int, str], fact_ids: set[int]) -> list[dict]:
        excluded = {_name_key(n) for n in self._excluded_names()}
        by_name = {}
        for user_id, name in members.items():
            # Тёзки: по имени не различить, такую запись лучше потерять, чем приписать не тому.
            by_name[_name_key(name)] = None if _name_key(name) in by_name else user_id

        def subject(ref) -> dict | None:
            if not isinstance(ref, dict):
                return None
            user_id = ref.get("user_id")
            if user_id is None:
                name = _clean(ref.get("name"), MAX_NAME_CHARS)
                if name is None or not _one_of(ref.get("kind"), SUBJECT_KINDS):
                    return None
                if any(_name_key(name) <= person for person in excluded):  # хватит и одной фамилии
                    return None
                if _name_key(name) not in by_name:
                    return {"kind": ref["kind"], "name": name}
                user_id = by_name[_name_key(name)]
            if isinstance(user_id, str) and user_id.isdigit():
                user_id = int(user_id)
            if not _is_id(user_id) or user_id not in members or user_id in MEMORY_EXCLUDE_IDS:
                return None
            return {"user_id": user_id, "name": members[user_id]}

        def check(op) -> dict | None:
            if not isinstance(op, dict):
                return None
            kind = op.get("op")
            if kind in ("confirm", "dispute", "remove", "update"):
                if not _is_id(op.get("fact_id")) or op["fact_id"] not in fact_ids:
                    return None
                clean = {"op": kind, "fact_id": op["fact_id"]}
                if kind == "update":
                    clean["text"] = _clean(op.get("text"), MAX_FACT_CHARS)
            elif kind == "add" and _one_of(op.get("kind"), FACT_KINDS):
                clean = {"op": kind, "subject": subject(op.get("subject")), "kind": op["kind"],
                         "text": _clean(op.get("text"), MAX_FACT_CHARS)}
            elif kind == "alias":
                clean = {"op": kind, "subject": subject(op.get("subject")),
                         "alias": _clean(op.get("alias"), MAX_NAME_CHARS)}
            else:
                return None
            return None if None in clean.values() else clean

        return [c for c in map(check, ops) if c is not None]
