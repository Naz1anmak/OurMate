"""send_birthday_request: любой сбой API превращается в LLMServiceError, а не в зависание."""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import src.bot.services.llm_service as llm_service
from src.bot.services.llm_service import LLMServiceError, send_birthday_request


async def _request_against(monkeypatch, handler):
    app = web.Application()
    app.router.add_post("/", handler)
    async with TestServer(app) as server:
        monkeypatch.setattr(llm_service, "API_URL", str(server.make_url("/")))
        return await send_birthday_request("промпт")


def _answer(content):
    async def handler(request):
        return web.json_response({"choices": [{"message": {"content": content}}]})
    return handler


async def test_returns_answer_without_thoughts(monkeypatch):
    assert await _request_against(monkeypatch, _answer("мысли</think>\n ура ")) == "ура"


@pytest.mark.parametrize("content", [None, "", "  "])
async def test_empty_answer_is_error(monkeypatch, content):
    with pytest.raises(LLMServiceError):
        await _request_against(monkeypatch, _answer(content))


async def test_bad_status_is_error(monkeypatch):
    async def handler(request):
        return web.Response(status=503, text="busy")
    with pytest.raises(LLMServiceError, match="503"):
        await _request_against(monkeypatch, handler)


async def test_not_json_is_error(monkeypatch):
    async def handler(request):
        return web.Response(text="<html>")
    with pytest.raises(LLMServiceError):
        await _request_against(monkeypatch, handler)


async def test_hang_is_error(monkeypatch):
    async def handler(request):
        await asyncio.sleep(1)
    monkeypatch.setattr(llm_service, "BIRTHDAY_REQUEST_TIMEOUT_SEC", 0.05)
    with pytest.raises(LLMServiceError, match="timed out"):
        await _request_against(monkeypatch, handler)


async def test_cut_off_answer_is_error(monkeypatch):
    async def handler(request):
        return web.json_response({"choices": [{"finish_reason": "length", "message": {"content": '{"ops": ['}}]})
    with pytest.raises(LLMServiceError, match="cut off"):
        await _request_against(monkeypatch, handler)
