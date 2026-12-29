"""SQLite-слой памяти беседы (aiosqlite): сообщения для анализа, факты и посты тем."""
import json
from collections.abc import Collection, Iterable
from dataclasses import dataclass

import aiosqlite

from src.bot.services.memory.names import norm, surname
from src.config.settings import MEMORY_DB_PATH, MEMORY_RAW_DAYS

DAY = 86400
# Факт, который упомянули один раз. Больше года — чтобы жили шутки «год назад ты был за другого».
SINGLE_FACT_DAYS = 400
_PEOPLE = ("teacher", "person")
MAX_FACTS_PER_SUBJECT = 25
FRESH_DAYS = 30
FRESH_SLOTS = 7

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    message_id  INTEGER PRIMARY KEY,
    ts          INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    text        TEXT    NOT NULL,
    reply_to_id INTEGER,
    processed   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_ts ON messages(ts);

CREATE TABLE IF NOT EXISTS posts (       -- темы беседы: объявления, предметы; хранятся дословно
    message_id INTEGER PRIMARY KEY,
    ts         INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    text       TEXT    NOT NULL,
    topic      TEXT    NOT NULL DEFAULT '',
    thread_id  INTEGER                  -- NULL у импорта из прежней беседы
);

CREATE TABLE IF NOT EXISTS subjects (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    kind    TEXT    NOT NULL,           -- member | teacher | person | event | topic
    name    TEXT    NOT NULL,
    aliases TEXT    NOT NULL DEFAULT '[]',
    user_id INTEGER UNIQUE              -- только у участников беседы
);

CREATE TABLE IF NOT EXISTS facts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL,
    kind       TEXT    NOT NULL,        -- fact | attitude | joke | style
    text       TEXT    NOT NULL,
    first_seen INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL,
    hits       INTEGER NOT NULL DEFAULT 1,
    source     TEXT    NOT NULL DEFAULT 'chat',    -- chat | self (рассказал о себе сам)
    status     TEXT    NOT NULL DEFAULT 'active'   -- active | disputed | forgotten
);
CREATE INDEX IF NOT EXISTS facts_subject ON facts(subject_id);
"""


@dataclass(frozen=True)
class RawMessage:
    message_id: int
    ts: int
    user_id: int
    name: str
    text: str
    reply_to_id: int | None = None
    topic: str = ""
    thread_id: int | None = None


@dataclass(frozen=True)
class Subject:
    id: int
    kind: str
    name: str
    aliases: list[str]
    user_id: int | None


@dataclass(frozen=True)
class Fact:
    id: int
    subject_id: int
    kind: str
    text: str
    first_seen: int
    last_seen: int
    hits: int
    source: str
    status: str


def _subject(row: aiosqlite.Row) -> Subject:
    return Subject(row["id"], row["kind"], row["name"], json.loads(row["aliases"]), row["user_id"])


def _raw(row: aiosqlite.Row) -> RawMessage:
    return RawMessage(**{k: row[k] for k in row.keys() if k != "processed"})


def _marks(items: Collection) -> str:
    return ",".join("?" * len(items))


class MemoryStore:
    def __init__(self, db_path: str = MEMORY_DB_PATH) -> None:
        self.db_path = db_path

    def _db(self) -> aiosqlite.Connection:
        return aiosqlite.connect(self.db_path)

    async def init(self) -> None:
        async with self._db() as db:
            await db.executescript(_SCHEMA)
            await db.commit()

    # --- сообщения и посты тем ---

    async def save_message(self, m: RawMessage) -> None:
        """Повтор с тем же ID — правка сообщения: меняем текст, отметку об анализе не трогаем."""
        await self.save_messages([m])

    async def save_messages(self, messages: Iterable[RawMessage]) -> None:
        async with self._db() as db:
            await db.executemany(
                "INSERT INTO messages (message_id, ts, user_id, name, text, reply_to_id) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(message_id) DO UPDATE SET text = excluded.text",
                [(m.message_id, m.ts, m.user_id, m.name, m.text, m.reply_to_id) for m in messages])
            await db.commit()

    async def message_count(self) -> int:
        return (await self._fetch("SELECT COUNT(*) AS n FROM messages"))[0]["n"]

    async def edit_message(self, message_id: int, text: str) -> None:
        """Правка сохранённого. Удалённое чисткой не возвращаем, иначе его разберут второй раз."""
        async with self._db() as db:
            for table in ("messages", "posts"):
                await db.execute(f"UPDATE {table} SET text = ? WHERE message_id = ?", (text, message_id))
            await db.commit()

    async def save_post(self, m: RawMessage) -> None:
        """Название темы Telegram присылает не всегда, поэтому пустое берём из прошлых постов."""
        async with self._db() as db:
            await db.execute(
                "INSERT INTO posts (message_id, ts, user_id, name, text, topic, thread_id) VALUES (?, ?, ?, ?, ?, "
                "COALESCE(NULLIF(?, ''), (SELECT topic FROM posts WHERE thread_id = ? AND topic != '' LIMIT 1), ''), ?) "
                "ON CONFLICT(message_id) DO UPDATE SET text = excluded.text",
                (m.message_id, m.ts, m.user_id, m.name, m.text, m.topic, m.thread_id, m.thread_id))
            await db.commit()

    async def pending(self) -> list[RawMessage]:
        """Ещё не разобранные сообщения по времени."""
        rows = await self._fetch("SELECT * FROM messages WHERE processed = 0 ORDER BY ts, message_id")
        return [_raw(r) for r in rows]

    async def recent(self, since_ts: int) -> list[RawMessage]:
        """Все сообщения беседы с указанного момента, разобранные тоже."""
        rows = await self._fetch("SELECT * FROM messages WHERE ts >= ? ORDER BY ts, message_id", (since_ts,))
        return [_raw(r) for r in rows]

    async def search_posts(self, words: Iterable[str], limit: int = 5) -> list[RawMessage]:
        """Посты с любым из слов: сначала те, где совпало больше, потом из темы с таким названием, потом свежие."""
        needles = [norm(w) for w in words if norm(w)]
        # LIKE в SQLite не понимает регистр кириллицы, а постов единицы в месяц — ищем в Python.
        rows = await self._fetch("SELECT * FROM posts")
        scored = []
        for row in rows:
            topic, text = norm(row["topic"]), norm(row["text"])
            score = sum(n in topic or n in text for n in needles)
            if score:
                scored.append((score, sum(n in topic for n in needles), row["ts"], _raw(row)))
        scored.sort(key=lambda item: item[:3], reverse=True)
        return [item[3] for item in scored[:limit]]

    async def _fetch(self, sql: str, args: Iterable = ()) -> list[aiosqlite.Row]:
        async with self._db() as db:
            db.row_factory = aiosqlite.Row
            return list(await (await db.execute(sql, tuple(args))).fetchall())

    # --- субъекты и факты ---

    async def subjects(self) -> list[Subject]:
        return [_subject(r) for r in await self._fetch("SELECT * FROM subjects ORDER BY id")]

    async def facts(self, subject_ids: Collection[int], statuses: Collection[str] = ("active",)) -> list[Fact]:
        if not subject_ids:
            return []
        rows = await self._fetch(
            f"SELECT * FROM facts WHERE subject_id IN ({_marks(subject_ids)}) "
            f"AND status IN ({_marks(statuses)}) ORDER BY id", [*subject_ids, *statuses])
        return [Fact(**dict(r)) for r in rows]

    async def apply(self, ops: list[dict], messages: Collection[RawMessage], now_ts: int) -> None:
        """Применяет проверенные операции анализа и отмечает сообщения разобранными: всё или ничего.

        Сообщение, которое исправили во время анализа, остаётся на следующий раз.
        """
        async with self._db() as db:
            db.row_factory = aiosqlite.Row
            touched = set()
            for op in ops:
                if op["op"] in ("add", "alias"):
                    subject_id = await self._ensure_subject(db, op["subject"])
                    touched.add(subject_id)
                    if op["op"] == "alias":
                        await self._add_alias(db, subject_id, op["alias"])
                    else:
                        await self._add_fact(db, subject_id, op["kind"], op["text"], now_ts)
                else:
                    await self._change_fact(db, op, now_ts)
            for subject_id in touched:
                await self._enforce_cap(db, subject_id, now_ts)
            await db.executemany("UPDATE messages SET processed = 1 WHERE message_id = ? AND text = ?",
                                 [(m.message_id, m.text) for m in messages])
            await db.commit()

    async def _ensure_subject(self, db, ref: dict) -> int:
        user_id = ref.get("user_id")
        if user_id is not None:
            await db.execute(
                "INSERT INTO subjects (kind, name, user_id) VALUES ('member', ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name", (ref["name"], user_id))
            row = await (await db.execute("SELECT id FROM subjects WHERE user_id = ?", (user_id,))).fetchone()
            return row["id"]

        wanted = norm(ref["name"])
        others = [_subject(r) for r in
                  await (await db.execute("SELECT * FROM subjects WHERE user_id IS NULL ORDER BY id")).fetchall()]
        for subject in others:
            if wanted == norm(subject.name):
                return subject.id
        by_alias = [s for s in others if wanted in map(norm, s.aliases)]
        # Прозвище подходит, пока не появился однофамилец: тогда непонятно, о ком речь.
        if len(by_alias) == 1 and not any(
                surname(s.name) == wanted for s in others if s.id != by_alias[0].id):
            return by_alias[0].id
        if ref["kind"] in _PEOPLE:
            same = [s for s in others if s.kind in _PEOPLE and self._same_person(s, wanted)]
            if len(same) == 1:
                known = same[0]
                full, short = sorted((known.name, ref["name"]), key=len, reverse=True)
                await db.execute("UPDATE subjects SET name = ? WHERE id = ?", (full, known.id))
                await self._add_alias(db, known.id, short)
                return known.id
        cur = await db.execute("INSERT INTO subjects (kind, name) VALUES (?, ?)", (ref["kind"], ref["name"]))
        return cur.lastrowid

    @staticmethod
    def _same_person(subject: Subject, wanted: str) -> bool:
        """«Сидоров» и «Сидоров Пётр Ильич» — один человек. По одному имени или отчеству не судим."""
        known, new = set(norm(subject.name).split()), set(wanted.split())
        short, full = (new, subject.name) if len(new) < len(known) else (known, wanted)
        if not (new <= known or known <= new):
            return False
        return len(short) > 1 or short == {surname(full)}

    async def _add_alias(self, db, subject_id: int, alias: str) -> None:
        row = await (await db.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,))).fetchone()
        subject = _subject(row)
        if norm(alias) in {norm(n) for n in (subject.name, *subject.aliases)}:
            return
        await db.execute("UPDATE subjects SET aliases = ? WHERE id = ?",
                         (json.dumps([*subject.aliases, alias], ensure_ascii=False), subject_id))

    async def _add_fact(self, db, subject_id: int, kind: str, text: str, now_ts: int, source: str = "chat") -> None:
        rows = await (await db.execute("SELECT id, text, status FROM facts WHERE subject_id = ?",
                                       (subject_id,))).fetchall()
        same = next((r for r in rows if norm(r["text"]) == norm(text)), None)
        if same is None:
            await db.execute(
                "INSERT INTO facts (subject_id, kind, text, first_seen, last_seen, source) VALUES (?, ?, ?, ?, ?, ?)",
                (subject_id, kind, text, now_ts, now_ts, source))
        elif source == "self":
            await db.execute("UPDATE facts SET source = 'self', status = 'active', last_seen = ? WHERE id = ?",
                             (now_ts, same["id"]))
        else:
            await self._change_fact(db, {"op": "confirm", "fact_id": same["id"]}, now_ts)

    async def _change_fact(self, db, op: dict, now_ts: int) -> None:
        """Забытое не оживает, а рассказанное о себе меняет только сам человек."""
        editable = "id = ? AND status != 'forgotten' AND source != 'self'"
        if op["op"] == "confirm":
            await db.execute("UPDATE facts SET hits = hits + 1, last_seen = MAX(last_seen, ?), status = 'active' "
                             "WHERE id = ? AND status != 'forgotten'", (now_ts, op["fact_id"]))
        elif op["op"] == "update":
            await db.execute(f"UPDATE facts SET text = ?, last_seen = ?, status = 'active' WHERE {editable}",
                             (op["text"], now_ts, op["fact_id"]))
        elif op["op"] == "dispute":
            await db.execute(f"UPDATE facts SET status = 'disputed' WHERE {editable}", (op["fact_id"],))
        elif op["op"] == "remove":
            await db.execute(f"DELETE FROM facts WHERE {editable}", (op["fact_id"],))
        else:
            raise ValueError(f"неизвестная операция памяти: {op['op']}")

    async def _enforce_cap(self, db, subject_id: int, now_ts: int) -> None:
        """Лишнее вытесняется, но часть мест держим для свежего: иначе новое не успеет подтвердиться."""
        rows = await (await db.execute(
            "SELECT id, first_seen FROM facts WHERE subject_id = ? AND source != 'self' AND status != 'forgotten' "
            "ORDER BY hits DESC, last_seen DESC, id DESC", (subject_id,))).fetchall()
        fresh = [r["id"] for r in rows if r["first_seen"] > now_ts - FRESH_DAYS * DAY]
        settled = [r["id"] for r in rows if r["id"] not in set(fresh)]
        keep = settled[:MAX_FACTS_PER_SUBJECT - min(len(fresh), FRESH_SLOTS)]
        keep += fresh[:MAX_FACTS_PER_SUBJECT - len(keep)]
        await db.executemany("DELETE FROM facts WHERE id = ?", [(r["id"],) for r in rows if r["id"] not in set(keep)])

    async def set_own_fact(self, user_id: int, name: str, action: str, text: str | None,
                           fact_id: int | None, now_ts: int) -> bool:
        """Правка памяти самим человеком. False — такого факта о нём нет."""
        async with self._db() as db:
            db.row_factory = aiosqlite.Row
            known = await (await db.execute("SELECT id FROM subjects WHERE user_id = ?", (user_id,))).fetchone()
            if known is None and action != "add":
                return False
            subject_id = known["id"] if known else await self._ensure_subject(db, {"user_id": user_id, "name": name})
            if action == "add":
                await self._add_fact(db, subject_id, "fact", text, now_ts, source="self")
                await db.commit()
                return True
            if action == "update":
                cur = await db.execute(
                    "UPDATE facts SET text = ?, source = 'self', status = 'active', last_seen = ? "
                    "WHERE id = ? AND subject_id = ? AND status != 'forgotten'", (text, now_ts, fact_id, subject_id))
            else:
                cur = await db.execute("UPDATE facts SET status = 'forgotten' WHERE id = ? AND subject_id = ?",
                                       (fact_id, subject_id))
            await db.commit()
            return cur.rowcount > 0

    # --- чистка ---

    async def forget_people(self, user_ids: Collection[int]) -> None:
        if not user_ids:
            return
        marks, ids = _marks(user_ids), tuple(user_ids)
        async with self._db() as db:
            await db.execute(f"DELETE FROM facts WHERE subject_id IN "
                             f"(SELECT id FROM subjects WHERE user_id IN ({marks}))", ids)
            await db.execute(f"DELETE FROM subjects WHERE user_id IN ({marks})", ids)
            await db.execute(f"DELETE FROM messages WHERE user_id IN ({marks})", ids)
            await db.commit()

    async def cleanup(self, now_ts: int) -> None:
        async with self._db() as db:
            await db.execute("DELETE FROM messages WHERE ts < ?", (now_ts - MEMORY_RAW_DAYS * DAY,))
            await db.execute("DELETE FROM facts WHERE hits = 1 AND source = 'chat' AND status != 'forgotten' "
                             "AND last_seen < ?", (now_ts - SINGLE_FACT_DAYS * DAY,))
            await db.commit()

    async def delete_messages(self) -> None:
        """Убирает все сырые сообщения: нужно после импорта истории."""
        async with self._db() as db:
            await db.execute("DELETE FROM messages")
            await db.commit()


# Singleton (как notes_store / ping_store)
memory_store = MemoryStore()
