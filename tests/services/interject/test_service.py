"""Когда бот вступает в разговор и когда молчит."""
import asyncio
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiogram.methods import DeleteMessage, EditMessageText, SendMessage
from aiogram.types import Chat, Message

import src.bot.services.interject.service as service
from src.bot.services.memory.store import MemoryStore, RawMessage
from src.bot.tools.registry import LLMReply, ToolRegistry, ToolSpec

MAIN = -100


class FakeBot:
    def __init__(self):
        self.sent = []
        self.reactions = []

    async def set_message_reaction(self, chat_id, message_id, reaction):
        self.reactions.append((message_id, reaction[0].emoji))

    async def send_message(self, chat_id, text, **kw):
        assert "reply_parameters" not in kw
        self.sent.append(text)
        message = Message(message_id=500, date=datetime.now(timezone.utc), chat=Chat(id=chat_id, type="supergroup"),
                          text=text)
        self.own._remember(SendMessage(chat_id=chat_id, text=text), message)
        return message


def verdict(action="joke", message_id=1, reply="ха", reaction=""):
    return json.dumps({"action": action, "message_id": message_id, "reply": reply, "reaction": reaction})


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "CHAT_ID", MAIN)
    monkeypatch.setattr(service, "INTERJECT_THRESHOLD", 60)
    monkeypatch.setattr(service, "MEMORY_EXCLUDE_IDS", frozenset({99}))

    async def identity(bot):
        return SimpleNamespace(full_name="Иван Петрович"), "@bot"
    monkeypatch.setattr(service, "get_cached_bot_identity", identity)
    store = MemoryStore(str(tmp_path / "m.db"))
    await store.init()
    e = SimpleNamespace(store=store, bot=FakeBot(), answers=[], asked=[], tool_replies=[])

    async def llm(system, user):
        e.asked.append(user)
        item = e.answers.pop(0)
        if callable(item):
            item = await item()
        if isinstance(item, Exception):
            raise item
        return item

    async def llm_tools(messages, tools):
        return e.tool_replies.pop(0)

    async def search(tool_context, **_):
        return {}
    reg = ToolRegistry()
    reg.register("search_topics", ToolSpec(schema={}, func=search))
    reg.register("delete_list", ToolSpec(schema={}, func=search))
    e.own = e.bot.own = service.OwnMessages()
    e.it = service.Interjector(e.bot, reg, e.own, store, llm, llm_tools, pause=0.05, max_wait=0.2)

    async def say(message_id, text="привет", **kw):
        await store.save_message(RawMessage(message_id, int(time.time()), 1, "Анна", text, None))
        e.it.notice(incoming(message_id, text, **kw))
    e.say = say
    return e


def incoming(message_id=1, text="привет", **kw):
    base = dict(message_id=message_id, text=text, caption=None, photo=None, chat=SimpleNamespace(id=MAIN),
                is_topic_message=None, sender_chat=None, from_user=SimpleNamespace(id=1, is_bot=False))
    return SimpleNamespace(**{**base, **kw})


async def test_good_joke_is_sent_without_reply(env):
    env.answers = [verdict(), '{"score": 60}']
    await env.say(1)
    await env.it._task
    assert env.bot.sent == ["ха"]
    # Кому бот отвечал, в чате не видно, но сам он это помнит: дальше разговор может быть с ним.
    assert [m.reply_to_id for m in env.own.since(0)] == [1]


async def test_weak_joke_is_not_sent(env):
    env.answers = [verdict(), '{"score": 59}']
    await env.say(1)
    await env.it._task
    assert env.bot.sent == []


@pytest.mark.parametrize("answers,sent,reactions", [
    ([verdict("react", reply="", reaction="🎉")], [], [(1, "🎉")]),
    ([verdict(reaction="😁"), '{"score": 10}'], [], []),
    ([verdict(reaction="😁"), '{"score": 90}'], ["ха"], []),
])
async def test_reaction_only_when_chosen(env, answers, sent, reactions):
    env.answers = answers
    await env.say(1)
    await env.it._task
    assert (env.bot.sent, env.bot.reactions) == (sent, reactions)


async def test_waits_for_pause_and_checks_once(env):
    env.answers = [verdict("silent")]
    for i in (1, 2, 3):
        await env.say(i)
        await asyncio.sleep(0.02)
    await env.it._task
    assert len(env.asked) == 1 and "[3]" in env.asked[0]


async def test_long_talk_is_checked_before_it_ends(env):
    env.answers = [verdict("silent") for _ in range(20)]
    for i in range(1, 15):
        await env.say(i)
        await asyncio.sleep(0.03)
    assert env.asked


async def test_reply_to_bot_talk_needs_no_joke_score(env):
    env.answers = [verdict("to_bot")]
    await env.say(1, "петрович, ты живой?")
    await env.it._task
    assert env.bot.sent == ["ха"]


async def test_imagined_address_is_rated_as_joke(env):
    env.answers = [verdict("to_bot"), '{"score": 20}']
    await env.say(1, "эй ты")
    await env.it._task
    assert env.bot.sent == []


async def test_talk_moved_on(env):
    async def slow():
        for i in (2, 3, 4):
            await env.say(i)
        return '{"score": 90}'
    env.answers = [verdict(), slow, verdict("silent")]
    await env.say(1)
    await env.it._task
    assert env.bot.sent == []

CALL = LLMReply(tool_calls=[{"id": "1", "type": "function", "function": {"name": "search_topics", "arguments": "{}"}}])


@pytest.mark.parametrize("needed,sent", [("true", ["В пятницу"]), ("false", [])])
async def test_question_answered_by_people_meanwhile(env, needed, sent):
    async def late():
        await env.say(2, "в пятницу")
        return verdict("question")
    env.answers = [late, f'{{"send": {needed}}}', verdict("silent")]
    env.tool_replies = [CALL, LLMReply(content="В пятницу")]
    await env.say(1, "когда лаба?")
    await env.it._task
    assert env.bot.sent == sent


async def test_failure_is_silent_and_next_check_works(env):
    env.answers = [RuntimeError("нет сети"), verdict("to_bot", 2)]
    await env.say(1)
    await env.it._task
    await env.say(2, "бот, привет")
    await env.it._task
    assert env.bot.sent == ["ха"]


async def test_daily_cap(env, monkeypatch):
    monkeypatch.setattr(service, "INTERJECT_MAX_CHECKS", 1)
    env.answers = [verdict("silent")]
    for i in (1, 2):
        await env.say(i)
        await env.it._task
    assert len(env.asked) == 1


@pytest.mark.parametrize("kw", [
    {"chat": SimpleNamespace(id=-200)}, {"is_topic_message": True}, {"sender_chat": object()}, {"from_user": None},
    {"from_user": SimpleNamespace(id=1, is_bot=True)}, {"from_user": SimpleNamespace(id=99, is_bot=False)},
    {"text": None},
])
async def test_ignored_messages(env, kw):
    env.it.notice(incoming(**kw))
    assert env.it._task is None


async def test_only_reading_tools(env):
    assert [name for name, _ in env.it.registry.items()] == ["search_topics"]


async def test_own_messages_follow_edits_and_deletes(monkeypatch):
    monkeypatch.setattr(service, "CHAT_ID", MAIN)
    own = service.OwnMessages()

    def result(text, chat=MAIN):
        return Message(message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=chat, type="supergroup"), text=text)

    async def call(method, answer):
        async def make_request(bot, m):
            return answer
        assert await own(make_request, None, method) is answer
    await call(SendMessage(chat_id=MAIN, text="Думаю"), result("Думаю"))
    await call(EditMessageText(chat_id=MAIN, message_id=5, text="Ответ"), result("Ответ"))
    await call(SendMessage(chat_id=1, text="лс"), result("лс", chat=1))
    assert [m.text for m in own.since(0)] == ["Ответ"]
    await call(DeleteMessage(chat_id=MAIN, message_id=5), True)
    assert own.since(0) == []


@pytest.mark.parametrize("triggered", [False, True])
async def test_only_messages_not_for_bot_are_noticed(monkeypatch, triggered):
    import src.bot.handlers.chat as chat

    async def identity(bot):
        return SimpleNamespace(id=7, username="bot"), "@bot"
    noticed = []
    monkeypatch.setattr(chat, "CHAT_ID", MAIN)
    monkeypatch.setattr(chat, "get_cached_bot_identity", identity)
    monkeypatch.setattr(chat.access, "detect_trigger", lambda *a: triggered)
    message = SimpleNamespace(text=None, chat=SimpleNamespace(id=MAIN, type="supergroup"), from_user=None,
                              bot=None, reply_to_message=None)
    await chat.on_mention_or_reply(message, SimpleNamespace(interjector=SimpleNamespace(notice=noticed.append)))
    assert noticed == ([] if triggered else [message])
