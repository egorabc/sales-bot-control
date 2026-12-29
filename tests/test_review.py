import asyncio
from contextlib import contextmanager

import pytest
from mcp.client import Client

from bot_control.engine import Engine, Refused, version_hash
from bot_control.review import GitHub, carry, instructions
from bot_control.server import build
from tests.github import TOKEN, Repository, serve
from tests.test_engine import CONFIG, FIX, fake, settle

HURRY = "If the customer is in a hurry, offer next-day delivery."
FILE = "# Sales bot\n\n" + "\n".join(CONFIG["shop"]["prompt"]) + "\n\n# End\n"
SAMPLES = {"question": None, "summary": "no free samples", "remove": [], "add": ["Don't offer free samples."],
           "rules": [{"replaces": None, "kind": "text", "text": "No free samples"}]}


@contextmanager
def setup(text=FILE, token=TOKEN, edit=None):
    """An engine connected to a stand-in GitHub. edit can be changed on the way."""
    repository, edit = Repository(text), {**FIX} if edit is None else edit
    with serve(repository) as api:
        review = GitHub({"repository": "company/sales-bot", "file": "prompt.md", "api": api}, token)
        yield Engine(CONFIG, fake(edit=edit), review=review), repository, edit


async def send(engine, **how):
    return await engine.submit(engine.view()["draft"]["hash"], **how)


def test_carry_keeps_headings_and_other_peoples_lines():
    lines = ["# Bot", "", "- one", "extra", "two", "three", ""]
    assert carry(["- one", "two", "three"], ["- one", "2", "three", "four"], lines) == ["# Bot", "", "- one", "extra", "2", "three", "four", ""]
    assert carry(["two"], ["zero", "two"], ["# Bot", "two"]) == ["# Bot", "zero", "two"]
    assert carry(["two", "two"], ["two"], ["two", "x", "two"]).count("two") == 1
    with pytest.raises(ValueError, match="no longer has the line “gone”"):
        carry(["gone"], ["new"], ["two"])


def test_release_is_a_pull_request_and_merge_makes_it_live():
    async def work():
        with setup() as (engine, repository, edit):
            await engine.catch_up()
            await engine.propose("discount up to 10%\n``` @everyone")
            with pytest.raises(Refused, match="hasn't been checked"):
                await send(engine)
            assert repository.pulls == []
            await send(engine, skip_check=True)
            view, pull = engine.view(), repository.pulls[0]
            assert view["live"] == 1 and view["draft"] is None and view["previous"] is None
            assert view["review"]["pending"] == {"n": 2, "number": 1, "url": pull["html_url"], "summary": FIX["summary"]}
            assert pull["html_url"] in engine.text()
            sent = repository.branches[pull["head"]]
            assert HURRY not in sent and FIX["add"][0] in sent and sent.startswith("# Sales bot\n\n") and sent.endswith("\n\n# End\n")
            assert repository.branches["main"] == FILE  # nothing reaches the bot before the review
            assert "Not fully checked" in pull["body"] and "+ R6 · Discount of 10% at most" in pull["body"]
            assert "''' @everyone" in pull["body"]  # the manager's words can't leave the code block

            # A second rule goes into the same pull request, on top of the first
            edit.clear(), edit.update(SAMPLES)
            await engine.propose("no free samples")
            engine.start_run("draft")
            await settle(engine)
            await send(engine, accept_broken=True)
            assert len(repository.pulls) == 1 and len(repository.commits) == 2
            assert SAMPLES["add"][0] in repository.branches[pull["head"]] and FIX["add"][0] in repository.branches[pull["head"]]
            assert "discount up to 10%" in pull["body"] and "no free samples" in pull["body"] and "**Checked on AI buyers**" in pull["body"]

            await engine.catch_up(force=True)
            assert engine.state["live"] == 1
            repository.merge(1)
            await engine.catch_up(force=True)
            assert engine.state["live"] == 3 and engine.pending is None and "merged" in engine.view()["notice"]
            assert len(engine.state["versions"]) == 3  # the file is exactly version 3, no extra version appears

            engine.rollback()  # goes the same way: a draft first
            assert engine.state["live"] == 3 and engine.version(engine.state["draft"])["prompt"] == CONFIG["shop"]["prompt"]
            await send(engine, skip_check=True)
            assert repository.branches[repository.pulls[1]["head"]] == FILE
    asyncio.run(work())


def test_declined_version_is_set_aside():
    async def work():
        with setup() as (engine, repository, _):
            await engine.propose("a rule")
            await send(engine, skip_check=True)
            repository.close(1)
            await engine.catch_up(force=True)
            view = engine.view()
            assert view["live"] == 1 and view["aside"]["n"] == 2 and "closed without merging" in view["notice"]
            engine.resume()
            await send(engine, skip_check=True)
            assert len(repository.pulls) == 2 and repository.pulls[1]["state"] == "open"
    asyncio.run(work())


def test_changes_made_in_the_repository_are_picked_up():
    async def work():
        with setup(FILE.replace("politely", "warmly")) as (engine, repository, _):
            await engine.catch_up()
            assert "warmly" in engine.version(1)["prompt"][0]  # version 1 is what the bot really has
            await engine.propose("a rule")
            shown = engine.view()["draft"]["hash"]
            repository.branches["main"] = FILE.replace("politely", "cheerfully")
            with pytest.raises(Refused, match="changed after you saw it"):
                await engine.submit(shown, skip_check=True)
            view = engine.view()
            assert "cheerfully" in engine.version(view["live"])["prompt"][0]
            assert [x["op"] for x in view["draft"]["prompt_diff"]] == ["-", "+"]  # the draft was carried over, only its own edit is left
            assert await send(engine, skip_check=True)
            # The reviewer rewrote the line before merging: the app takes the text as merged
            repository.merge(1, repository.branches[repository.pulls[0]["head"]].replace(FIX["add"][0], "Delivery takes 2–4 days."))
            await engine.catch_up(force=True)
            assert "Delivery takes 2–4 days." in engine.version(engine.state["live"])["prompt"]
            # Somebody removed the line the draft changes: the draft can't be carried over
            engine.state["draft"] = engine.add_version(["x"], CONFIG["rules"], "y", "y", engine.state["live"])
            repository.branches["main"] = "Only this line.\n"
            await engine.catch_up(force=True)
            assert engine.state["draft"] is None and "no longer fits" in engine.view()["notice"]
            assert instructions(repository.branches["main"]) == engine.version(engine.state["live"])["prompt"]
    asyncio.run(work())


def test_refusals_leave_no_trace_and_the_draft_stays():
    async def work():
        with setup() as (engine, repository, _):
            await engine.propose("a rule")
            repository.refuse = {("POST", "pulls")}
            with pytest.raises(Refused, match="wasn't sent. GitHub refused \\(422"):
                await send(engine, skip_check=True)
            assert set(repository.branches) == {"main"} and engine.state["draft"] == 2 and not engine.busy()
        with setup(token="wrong") as (engine, repository, _):
            await engine.catch_up()
            assert "GITHUB_TOKEN" in engine.view()["review"]["trouble"] and "wrong" not in engine.text()
            await engine.propose("a rule")  # the app itself keeps working
            with pytest.raises(Refused, match="401"):
                await send(engine, skip_check=True)
        with pytest.raises(SystemExit):
            GitHub({"repository": "company/sales-bot", "file": "prompt.md"}, "")
    asyncio.run(work())


def test_checks_live_in_the_app():
    async def work():
        with setup(edit={**SAMPLES, "add": []}) as (engine, repository, _):
            await engine.propose("check for free samples")
            await send(engine, skip_check=True)
            assert engine.state["live"] == 2 and repository.pulls == []
    asyncio.run(work())


def test_panel_button_sends_and_model_cannot():
    async def work():
        with setup() as (engine, repository, _):
            async with Client(build(engine, "panel-secret")) as client:
                draft = (await client.call_tool("propose_rule", {"words": "a rule"})).structured_content["draft"]
                args = {"shown": draft["hash"], "skip_check": True}
                assert (await client.call_tool("release", args)).is_error and repository.pulls == []
                done = await client.call_tool("release", {**args, "key": "panel-secret"})
                assert done.structured_content["review"]["pending"]["number"] == 1 and done.structured_content["live"] == 1
                assert TOKEN not in str(done)
    asyncio.run(work())
