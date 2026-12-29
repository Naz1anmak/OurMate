"""Обрезка длинного ответа не ломает HTML, а отвергнутая разметка не съедает ответ."""
import re
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText

from src.bot.handlers.llm_flow import StreamRenderer, _trim_html, _visible_length
from src.utils.render_utils import render_html_with_code

LONG = {
    "code": "```python\n" + "x = 1\n" * 900 + "```",
    "bold": "**" + "слово " * 900 + "**",
    "entities": "<" * 5000,
    "links": "[т](https://example.com/" + "a" * 60 + ") ",
}
LONG["links"] *= 80


def _assert_balanced(text):
    stack = []
    for closing, name in re.findall(r"<(/?)([a-z]+)[^>]*>", text):
        if closing:
            assert stack.pop() == name
        else:
            stack.append(name)
    assert stack == []
    rest = re.sub(r"<[^>]+>", "", text)
    assert "<" not in rest and ">" not in rest
    assert "&" not in re.sub(r"&(?:lt|gt|amp|quot|#x27);", "", rest)


@pytest.mark.parametrize("kind", LONG)
def test_trimmed_html_stays_valid(kind):
    out = _trim_html(render_html_with_code(LONG[kind]))
    _assert_balanced(out)
    assert "…" in out
    assert _visible_length(out) <= 4050
    assert len(out) <= 4700


def test_trim_cuts_no_more_than_needed():
    assert _visible_length(_trim_html("я" * 5000)) == 4050


def test_short_text_untouched():
    assert _trim_html("<b>привет</b>") == "<b>привет</b>"


def _parse_error():
    return TelegramBadRequest(
        method=EditMessageText(chat_id=1, message_id=1, text="x"),
        message="Bad Request: can't parse entities: unmatched end tag")


@pytest.mark.parametrize("chat_type", ["private", "supergroup"])
async def test_rejected_markup_is_resent_as_plain_text(chat_type):
    message = AsyncMock()
    message.chat.type = chat_type
    renderer = StreamRenderer(message)
    await renderer.start("ожидаю…")
    send = message.answer if chat_type == "private" else message.bot.edit_message_text
    send.reset_mock()
    send.side_effect = [_parse_error(), None]

    assert await renderer.finalize("**a *b** c* < d") is True

    call = send.await_args
    text = call.args[0] if call.args else call.kwargs["text"]
    # Экранированный HTML, а не parse_mode=None: middleware дописывает теги эмодзи.
    assert text == "a b c &lt; d"
    assert call.kwargs["parse_mode"] == "HTML"
