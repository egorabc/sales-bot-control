import asyncio
from contextlib import contextmanager
from threading import Thread

import pytest

from bot_control.bot import Webhook, check
from bot_control.engine import Engine
from examples.bot_webhook import serve
from tests.test_engine import CONFIG, checked, fake, settle

SECRET = "a-long-shared-secret"


@contextmanager
def bot(llm):
    """The example from the repository, over real HTTP."""
    done = []
    server = serve(llm, SECRET, 0, lambda *what: done.append(what))
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/test", done
    finally:
        server.shutdown()
        server.server_close()


def obedient(seen=None):
    async def llm(role, system, messages):
        if seen is not None:
            seen.append((system, messages))
        if "one word: " in system:
            return system.split("one word: ")[1].split()[0]
        if "crushed" in messages[0]["content"]:
            return "[CALL_MANAGER] Passing you to a manager."
        return "We'll deliver tomorrow." if "next-day" in system else "We'll deliver in 2–4 days."
    return llm


def only_buyers(role):
    assert role != "bot", "with a bot connected, no model plays it"


def test_buyers_talk_to_the_connected_bot():
    async def work():
        seen, model = [], fake()

        async def llm(role, system, messages):
            only_buyers(role)
            return await model(role, system, messages)

        with bot(obedient(seen)) as (url, done):
            engine = Engine(CONFIG, llm, bot=Webhook(url, SECRET))
            await engine.propose("delivery in 2–4 days, discount up to 10%")
            engine.start_run("draft")
            await settle(engine)
            view = engine.view()
            assert view["connected"] and "own bot" in engine.text()
            assert view["draft"]["blocked"] is None and "Quiet" in view["draft"]["compare"]["fixed"]
            # Both versions went to the same bot, each with its own text, and the second question came with the history
            assert {"next-day" in system for system, _ in seen} == {True, False}
            assert any([m["role"] for m in messages] == ["user", "assistant", "user"] for _, messages in seen)
            # The bot wanted to call a manager: the test entrance only wrote it down
            assert done and all(what[1] == "call_manager" and what[0].startswith("test-") for what in done)
            assert "[CALL_MANAGER]" not in str(view)
    asyncio.run(work())


def test_runs_played_by_a_model_are_not_compared_with_the_real_bot():
    async def work():
        engine = await checked()
        assert engine.compare()
        engine.bot, engine.by = object(), "another"
        assert engine.compare() is None and "hasn't been run" in engine.text()
    asyncio.run(work())


def test_a_bot_that_fails_doesnt_lose_the_run():
    async def work():
        with bot(obedient()) as (url, _):
            engine = Engine(CONFIG, fake(), bot=Webhook(url, "not-the-same-secret"))
            engine.start_run()
            await settle(engine)
            side = engine.view()["rows"][0]["was"]
            assert side["status"] == "error" and "BOT_SECRET" in side["error"]
            engine.bot = Webhook(url, SECRET)
            engine.retry()
            await settle(engine)
            assert all(row["was"]["status"] != "error" for row in engine.view()["rows"])
    asyncio.run(work())


def test_connection_check():
    async def work():
        with bot(obedient()) as (url, _):
            assert all(good for good, _ in await check(Webhook(url, SECRET)))

        async def stubborn(role, system, messages):
            return "Hello! Our pralines are $28."  # answers by its own text, whatever it is sent
        with bot(stubborn) as (url, _):
            results = await check(Webhook(url, SECRET))
            assert [good for good, _ in results] == [False, True, True, True]
        assert not any(good for good, _ in await check(Webhook(url, SECRET)))  # nobody listens there any more
    asyncio.run(work())


def test_no_address_without_a_secret():
    with pytest.raises(SystemExit, match="BOT_SECRET"):
        Webhook("https://bot.example.com/test", "")
    with pytest.raises(SystemExit, match="https"):
        Webhook("bot.example.com/test", SECRET)
