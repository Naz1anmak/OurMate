"""Импорт истории беседы из выгрузки Telegram Desktop (JSON) в базу памяти.

python -m src.tools.import_chat_history --db data/memory_import.db result.json [ещё.json ...]
Прерванный импорт продолжается повторным запуском той же команды.
"""
import argparse
import asyncio
import json
import logging
from dataclasses import replace
from datetime import datetime

from src.bot.services.llm_service import request_json
from src.bot.services.memory.analyzer import CHUNK_CHARS, MemoryAnalyzer
from src.bot.services.memory.collector import member_name
from src.bot.services.memory.store import MemoryStore, RawMessage
from src.config.settings import MEMORY_EXCLUDE_IDS, TIMEZONE, TOKEN

logger = logging.getLogger(__name__)

# ID сообщений у разных бесед пересекаются: старым даём свой отрицательный диапазон.
_CHAT_ID_STEP = 1_000_000_000


def _text(value) -> str:
    if isinstance(value, str):
        return value
    return "".join(part if isinstance(part, str) else part.get("text", "") for part in value)


def parse_export(data: dict, skip_ids: frozenset[int] = frozenset()) -> list[RawMessage]:
    skip = skip_ids | MEMORY_EXCLUDE_IDS | {int(TOKEN.split(":")[0])}
    result = []
    for item in data["messages"]:
        from_id = str(item.get("from_id") or "")
        name = item.get("from") or "Без имени"
        text = _text(item.get("text", "")).strip()
        if item["type"] != "message" or not text or not from_id.startswith("user"):
            continue
        user_id = int(from_id.removeprefix("user"))
        # Признака бота в выгрузке нет: узнаём по имени на bot, остальных называют в --skip-ids.
        if user_id in skip or name.lower().endswith("bot"):
            continue
        if "forwarded_from" in item:
            text = f"[переслано] {text}"
        result.append(RawMessage(item["id"], int(item["date_unixtime"]), user_id,
                                 member_name(user_id, name), text, item.get("reply_to_message_id")))
    return result


def merge_exports(exports: list[dict], skip_ids: frozenset[int] = frozenset()) -> list[RawMessage]:
    """Все беседы одной лентой по времени. Настоящие ID остаются у самой свежей беседы."""
    by_chat: dict[int, list[RawMessage]] = {}
    for data in exports:
        by_chat.setdefault(data["id"], []).extend(parse_export(data, skip_ids))
    chats = sorted((m for m in by_chat.values() if m), key=lambda ms: max(m.ts for m in ms), reverse=True)
    merged = list(chats[0]) if chats else []
    for number, messages in enumerate(chats[1:], 1):
        def shift(message_id: int | None, base: int = number * _CHAT_ID_STEP) -> int | None:
            return None if message_id is None else -(base + message_id)
        merged += [replace(m, message_id=shift(m.message_id), reply_to_id=shift(m.reply_to_id)) for m in messages]
    return sorted(merged, key=lambda m: (m.ts, m.message_id))


def _load(paths: list[str], skip_ids: frozenset[int]) -> list[RawMessage]:
    exports = []
    for path in paths:
        with open(path, encoding="utf-8") as file:
            exports.append(json.load(file))
    return merge_exports(exports, skip_ids)


def _timestamp(value: str) -> int:
    return int(datetime.fromisoformat(value).replace(tzinfo=TIMEZONE).timestamp())


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--from", dest="since", type=_timestamp, default=0, help="с даты ГГГГ-ММ-ДД")
    parser.add_argument("--to", dest="until", type=_timestamp, default=2**62, help="до даты, не включая")
    parser.add_argument("--limit-chunks", type=int, default=None)
    parser.add_argument("--announcements", action="store_true", help="файлы — тема объявлений, без запросов к модели")
    parser.add_argument("--skip-ids", type=lambda v: [int(i) for i in v.split(",")], default=[],
                        help="user_id чужих ботов через запятую")
    parser.add_argument("--bot-name", help="как зовут нашего бота в беседе")
    parser.add_argument("exports", nargs="+")
    args = parser.parse_args(argv)

    store = MemoryStore(args.db)
    await store.init()
    messages = [m for m in _load(args.exports, frozenset(args.skip_ids)) if args.since <= m.ts < args.until]

    if args.announcements:
        for m in messages:
            await store.save_announcement(m)
        logger.info("объявлений сохранено: %s", len(messages))
        return

    if await store.subjects() and not await store.message_count():
        raise SystemExit("В этой базе импорт уже закончен. Для нового возьми другой файл в --db.")
    await store.save_messages(messages)
    analyzer = MemoryAnalyzer(store, llm=request_json, bot_name=args.bot_name)
    analyzer.chunk_limit = CHUNK_CHARS
    done = await analyzer.run(max_chunks=args.limit_chunks)
    left = len(await store.pending())
    if not left:
        await store.delete_messages()
    logger.info("разобрано кусков: %s, осталось сообщений: %s", done, left)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.run(main())
