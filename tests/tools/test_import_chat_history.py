"""Импорт выгрузки Telegram Desktop: разбор, порядок, продолжение после сбоя."""
import json

import pytest

import src.tools.import_chat_history as imp
from src.bot.services.memory.store import MemoryStore


def item(i, ts, text="привет", from_id="user5", **kw):
    return {"id": i, "type": "message", "date_unixtime": str(ts), "from": "Гость", "from_id": from_id, "text": text, **kw}


def export(chat_id, *messages):
    return {"id": chat_id, "type": "public_supergroup", "messages": list(messages)}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setattr(imp, "TOKEN", "42:secret")
    monkeypatch.setattr(imp, "MEMORY_EXCLUDE_IDS", frozenset({99}))


def test_parse_export_filters_and_flattens():
    data = export(1,
                  item(1, 10, ["смотри ", {"type": "link", "text": "сайт"}]),
                  {"id": 2, "type": "service", "date_unixtime": "11"},
                  item(3, 12, from_id="user42"),
                  item(4, 13, from_id="channel7"),
                  item(5, 14, from_id="user99"),
                  item(6, 15, ""),
                  item(7, 16, **{"forwarded_from": "Кто-то"}, reply_to_message_id=1),
                  {**item(8, 17), "from": "Speech Bot"},
                  {**item(9, 18), "from": None})
    got = imp.parse_export(data)
    assert [(m.message_id, m.user_id, m.text, m.reply_to_id) for m in got] == [
        (1, 5, "смотри сайт", None), (7, 5, "[переслано] привет", 1), (9, 5, "привет", None)]


def test_skip_ids():
    assert imp.parse_export(export(1, item(1, 10)), frozenset({5})) == []


def test_chats_merge_by_time_without_id_clash():
    old = export(1, item(1, 10), item(2, 20, reply_to_message_id=1))
    new = export(2, item(1, 15), item(2, 30))
    merged = imp.merge_exports([new, old])
    assert [m.ts for m in merged] == [10, 15, 20, 30]
    ids = [m.message_id for m in merged]
    assert len(set(ids)) == 4 and ids[1] == 1 and ids[3] == 2   # у текущей беседы ID настоящие
    assert merged[2].reply_to_id == ids[0]


async def _run(tmp_path, monkeypatch, replies, *args):
    queue = iter(replies)

    async def llm(system, user):
        reply = next(queue)
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply)
    monkeypatch.setattr(imp, "request_json", llm)
    monkeypatch.setattr(imp, "CHUNK_CHARS", 20)
    path = tmp_path / "result.json"
    path.write_text(json.dumps(export(1, *(item(i, i * 100, "x" * 15) for i in range(1, 4)))))
    await imp.main(["--db", str(tmp_path / "m.db"), *args, str(path)])
    return MemoryStore(str(tmp_path / "m.db"))


async def test_resumes_after_failure_and_drops_raw_at_the_end(tmp_path, monkeypatch):
    op = {"ops": [{"op": "add", "subject": {"user_id": 5}, "kind": "fact", "text": "раз"}]}
    with pytest.raises(ValueError):
        await _run(tmp_path, monkeypatch, [op, ValueError("a"), ValueError("b")])
    store = MemoryStore(str(tmp_path / "m.db"))
    assert len(await store.pending()) == 2
    # Осталось ровно два куска: на третий запрос ответа в очереди нет.
    store = await _run(tmp_path, monkeypatch, [{"ops": []}, {"ops": []}])
    assert await store.pending() == [] and await store.message_count() == 0
    assert [f.text for f in await store.facts([1])] == ["раз"]


async def test_finished_import_is_not_repeated(tmp_path, monkeypatch):
    op = {"ops": [{"op": "add", "subject": {"user_id": 5}, "kind": "fact", "text": "раз"}]}
    await _run(tmp_path, monkeypatch, [op, {"ops": []}, {"ops": []}])
    with pytest.raises(SystemExit, match="уже"):
        await _run(tmp_path, monkeypatch, [])


async def test_limit_chunks_keeps_rest(tmp_path, monkeypatch):
    store = await _run(tmp_path, monkeypatch, [{"ops": []}], "--limit-chunks", "1")
    assert len(await store.pending()) == 2


async def test_topics_do_not_call_model(tmp_path, monkeypatch):
    created = {"id": 7, "type": "service", "action": "topic_created", "date_unixtime": "90"}
    archive = export(1, created, item(8, 100, "ФИЗИКА"), item(9, 101, "Зачёт устный"),
                     {**item(10, 102, ""), "file_name": "Итоги.xlsx"}, item(11, 103, "БЖД"), item(12, 104, "Лаба"))
    old = export(2, {**created, "id": 3}, item(9, 50, "Оплата до 15"))
    paths = []
    for name, data in (("Архив", archive), ("Важное", old)):
        paths.append(tmp_path / f"{name}.json")
        paths[-1].write_text(json.dumps({**data, "name": name}))
    await imp.main(["--db", str(tmp_path / "m.db"), "--topics", *map(str, paths)])
    store = MemoryStore(str(tmp_path / "m.db"))
    posts = await store.search_posts(["архив", "важное"], limit=9)
    assert {(p.message_id, p.topic, p.thread_id, p.text) for p in posts} == {
        (9, "Архив", 7, "ФИЗИКА\nЗачёт устный"), (10, "Архив", 7, "ФИЗИКА\n[файл: Итоги.xlsx]"),
        (12, "Архив", 7, "БЖД\nЛаба"),
        (-1_000_000_009, "Важное", None, "Оплата до 15"),   # другая беседа: ссылки на пост не будет
    }
    assert await store.message_count() == 0
