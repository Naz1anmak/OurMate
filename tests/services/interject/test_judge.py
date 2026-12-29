"""Разбор решений модели: всё непонятное должно кончаться молчанием."""
import json

import pytest

from src.bot.services.interject import judge as j
from src.bot.services.memory.store import RawMessage
from src.bot.tools.registry import LLMReply, ToolRegistry, ToolSpec

TS = 1_800_000_000
NEW = frozenset({2})


def msg(message_id, text="привет", ts=TS, user_id=1, reply_to_id=None):
    return RawMessage(message_id, ts, user_id, "Анна", text, reply_to_id)


def raw(**kw):
    return json.dumps({"action": "joke", "message_id": 2, "reply": "ха", "why": "w", **kw})


def test_valid_verdict():
    assert j.parse_verdict(raw(), NEW) == j.Verdict("joke", 2, "ха", "w")


@pytest.mark.parametrize("text", [
    "не json", "[]", "{}", raw(action="shout"), raw(message_id=1), raw(message_id=None), raw(reply=""),
    raw(reply="а" * 301), raw(message_id=[2]),
    raw(action="react", reply="", reaction="💩"), raw(action="react", reply=""),
])
def test_bad_verdict_is_silence(text):
    assert j.parse_verdict(text, NEW).action == "silent"


def test_reaction_without_selector():
    v = j.parse_verdict(raw(action="react", reply="", reaction="❤\ufe0f"), NEW)
    assert (v.action, v.reaction) == ("react", "❤")


def test_question_needs_no_reply():
    assert j.parse_verdict(raw(action="question", reply=""), NEW).action == "question"


def test_render_marks_new_and_own():
    text = j.render([msg(1, user_id=j.BOT_ID), msg(2, "а\nб", reply_to_id=1), msg(3)], NEW)
    assert text.count("НОВОЕ") == 1 and text.index("[1] ТЫ") < text.index("НОВОЕ") < text.index("[2] Анна")
    assert "ответ на [1]): а б" in text


def test_window_drops_old_and_extra():
    old = msg(1, ts=TS - j.MAX_AGE - 1)
    assert [m.message_id for m in j.window([old] + [msg(i) for i in range(2, 60)])] == list(range(20, 60))
    assert j.window([old, msg(2)]) == [msg(2)]


@pytest.mark.parametrize("answer,score", [('{"score": 70}', 70), ("{}", 0), ("мусор", 0)])
async def test_rate(answer, score):
    async def llm(system, user):
        assert "РЕПЛИКА БОТА: ха" in user
        return answer
    assert await j.rate([msg(2)], j.Verdict("joke", 2, "ха"), llm) == score


async def answer(*replies):
    async def tool(tool_context, **_):
        return {"posts": ["лаба до пятницы"]}
    reg = ToolRegistry()
    reg.register("search_topics", ToolSpec(schema={}, func=tool))
    queue = list(replies)

    async def llm_call(messages, tools):
        return queue.pop(0)
    return await j.find_answer([msg(2)], NEW, 2, reg, llm_call, {})

CALL = LLMReply(tool_calls=[{"id": "1", "type": "function", "function": {"name": "search_topics", "arguments": "{}"}}])


async def test_answer_after_search():
    assert await answer(CALL, LLMReply(content="До пятницы")) == "До пятницы"


@pytest.mark.parametrize("replies", [
    [LLMReply(content="Наверное, до пятницы")],
    [CALL, LLMReply(content="[silent]")],
    [CALL, LLMReply(content="<｜｜DSML｜｜ calls>")],
    [CALL, LLMReply(content="")],
])
async def test_no_exact_answer_is_silence(replies):
    assert await answer(*replies) is None


@pytest.mark.parametrize("text,own_ts,expected", [
    ("Петрович, вы где", None, True), ("а бот что скажет", None, True), ("поработаем", None, False),
    ("ботаника", None, False), ("Иван сдал?", None, False), ("ну и что", TS - 60, True), ("ну и что", TS - 3600, False),
])
def test_addressed(text, own_ts, expected):
    before = [msg(1, ts=own_ts, user_id=j.BOT_ID, reply_to_id=5)] if own_ts else []
    assert j.addressed([*before, msg(2, text)], 2, "Иван Петрович") is expected


def test_announcement_does_not_start_talk_with_bot():
    """Поздравление или расписание бот пишет всем, а не отвечает кому-то."""
    assert not j.addressed([msg(1, ts=TS - 60, user_id=j.BOT_ID), msg(2, "ну и что")], 2, "Иван Петрович")


@pytest.mark.parametrize("answer,expected", [('{"send": true}', True), ('{"send": false}', False), ("мусор", False)])
async def test_fits(answer, expected):
    async def llm(system, user):
        return answer
    assert await j.fits([msg(2)], 2, "До пятницы", llm) is expected
