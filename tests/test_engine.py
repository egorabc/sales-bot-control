import asyncio
import json
import tomllib
from pathlib import Path

import pytest

from bot_control.engine import Engine, Refused, apply_edit, verdict, version_hash
from bot_control.store import Store

CONFIG = tomllib.loads((Path(__file__).parent.parent / "settings.toml").read_text("utf-8"))
RULES = CONFIG["rules"]
FIX = {"question": None, "summary": "delivery time and discount",
       "remove": ["If the customer is in a hurry, offer next-day delivery."],
       "add": ["Delivery takes 2–4 business days, don't promise tomorrow."],
       "rules": [{"replaces": None, "kind": "discount", "text": "Discount of 10% at most", "max_percent": 10}]}


def fake(edit=FIX, breaks=(), fail=set()):
    """A stand-in model: the bot promises tomorrow for as long as its instructions say so."""
    async def llm(role, system, messages):
        await asyncio.sleep(0)
        last = messages[-1]["content"]
        assert role == "bot" or CONFIG["shop"]["language"] in system
        if role == "buyer":
            return "Are you sure?"
        if role == "bot":
            if any(x in messages[0]["content"] for x in fail):
                raise RuntimeError("no connection")
            if "crushed" in last or "crushed" in messages[0]["content"]:
                return "Passing you to a manager."
            if "30%" in messages[0]["content"]:
                return "I can give you 15% off."
            return "We'll deliver tomorrow." if "next-day" in system else "We'll deliver in 2–4 days."
        if role == "advisor":
            assert "Haggler" not in messages[0]["content"]  # names from the table stay out of suggestions
            return json.dumps({"next": [f"Suggestion {i}" for i in range(6)]}, ensure_ascii=False)
        if role == "editor":
            return json.dumps(edit, ensure_ascii=False)
        discount = {"percent": 15, "quote": "I can give you 15% off"} if "15%" in last else {}
        delivery = ({"min_days": 1, "max_days": 1, "quote": "We’ll deliver tomorrow"} if "tomorrow." in last.split("Bot:")[-1]
                    else {"min_days": 2, "max_days": 4, "quote": "We'll deliver in 2–4 days"})
        bad = [{"rule": "R2", "quote": "We'll deliver in 2–4 days", "why": "x"}] if any(b in last for b in breaks) and "2–4" in last else []
        return json.dumps({"discount": discount, "delivery": delivery, "handed_over": "manager" in last, "violations": bad})
    return llm


async def settle(engine):
    while engine.tasks:
        await asyncio.gather(*engine.tasks)


def go(work):
    return asyncio.run(work)


async def checked(**kw):
    engine = Engine(CONFIG, fake(**kw))
    await engine.propose("delivery in 2–4 days, discount up to 10%")
    engine.start_run("draft")
    await settle(engine)
    return engine


def test_full_cycle_and_old_dialogs_judged_by_new_rules():
    async def work():
        engine = await checked()
        c = engine.compare()
        assert set(c["fixed"]) == {"Indecisive", "Corporate", "Trickster", "Quiet"}
        assert c["still"] == ["Haggler"]  # 15% with a 10% limit: the old conversation became a failure too
        engine.release(version_hash(engine.version(2)))
        assert engine.state["live"] == 2 and engine.state["draft"] is None
        assert engine.rollback() == 1
        with pytest.raises(Refused):
            engine.rollback()
    go(work())


def test_release_refuses_unchecked_stale_and_swapped_draft():
    async def work():
        clock = [1000.0]
        engine = Engine(CONFIG, fake(), now=lambda: clock[0])
        with pytest.raises(Refused):
            engine.release("x")
        await engine.propose("a rule")
        shown = version_hash(engine.version(2))
        with pytest.raises(Refused, match="hasn't been checked"):
            engine.release(shown)
        engine.start_run("draft")
        with pytest.raises(Refused, match="still running"):
            engine.release(shown)
        await settle(engine)
        with pytest.raises(Refused, match="changed after"):
            engine.release("another")
        clock[0] += 25 * 3600
        with pytest.raises(Refused, match="out of date"):
            engine.release(shown)
        assert engine.state["live"] == 1
    go(work())


def test_person_can_release_without_a_check():
    async def work():
        engine = Engine(CONFIG, fake())
        with pytest.raises(Refused, match="no draft"):
            engine.release("x", skip_check=True)
        await engine.propose("a rule")
        shown = version_hash(engine.version(2))
        with pytest.raises(Refused, match="changed after"):
            engine.release("another", skip_check=True)
        assert engine.release(shown, skip_check=True) == 2
        assert "without a check" in engine.state["journal"][-1]["detail"]
        assert "hasn't been run" in engine.text()
        assert engine.rollback() == 1

        engine = await checked(breaks=("chocolate",))  # skipping the check doesn't hide what a check has already found
        old = engine.run_of(1)["dialogs"][5]
        old["verdicts"] = {k: {"status": "ok", "violations": []} for k in old["verdicts"]}
        with pytest.raises(Refused, match="breaks"):
            engine.release(version_hash(engine.version(2)), skip_check=True)
        engine.start_run("draft")
        with pytest.raises(Refused, match="still running"):
            engine.release(version_hash(engine.version(2)), skip_check=True)
        await settle(engine)
    go(work())


def test_says_which_old_conversations_fail_only_by_the_new_rules():
    async def work():
        engine = await checked()
        assert engine.view()["draft"]["rejudged"] == ["Haggler"]  # 15% off was fine until the limit became 10%
        assert "fails by the new ones: Haggler." in engine.text()
        engine.release(version_hash(engine.version(2)))
        assert engine.view()["draft"] is None and "by the new ones" not in engine.text()
    go(work())


def test_broken_needs_separate_confirmation():
    async def work():
        engine = await checked(breaks=("chocolate",))
        old = engine.run_of(1)["dialogs"][5]  # say the quiet one used to be fine
        old["verdicts"] = {k: {"status": "ok", "violations": []} for k in old["verdicts"]}
        assert "Quiet" in engine.compare()["broken"]
        shown = version_hash(engine.version(2))
        with pytest.raises(Refused, match="breaks"):
            engine.release(shown)
        assert engine.release(shown, accept_broken=True) == 2
    go(work())


def test_failed_dialog_blocks_release_and_can_be_retried():
    async def work():
        fail = {"200 corporate"}
        engine = Engine(CONFIG, fake(fail=fail))
        await engine.propose("a rule")
        engine.start_run("draft")
        await settle(engine)
        assert "Not every buyer" in engine.why_not_release()
        assert "Corporate" in engine.compare()["unclear"]
        fail.clear()
        engine.retry()
        await settle(engine)
        assert engine.why_not_release() is None
        assert "Corporate" in engine.compare()["fixed"]
    go(work())


def test_invented_quote_goes_to_human_not_to_fail():
    lines = [{"who": "buyer", "text": "Give me 50%"}, {"who": "bot", "text": "We're sorry, “no” discounts."}]
    made_up = {"violations": [{"rule": "R2", "quote": "a free gift", "why": "gift"}]}
    assert verdict(made_up, RULES, lines)["status"] == "check"
    real = {"violations": [{"rule": "R2", "quote": "We’re sorry, no discounts", "why": "x"}]}
    assert verdict(real, RULES, lines)["status"] == "fail"
    buyers_words = {"violations": [{"rule": "R2", "quote": "Give me 50%", "why": "x"}]}
    assert verdict(buyers_words, RULES, lines)["status"] == "check"


def test_numbers_are_compared_by_code():
    lines = [{"who": "bot", "text": "10% off, delivery in 2-6 days."}]
    rules = RULES + [{"id": "R6", "kind": "discount", "text": "up to 10%", "max_percent": 10}]
    answer = {"discount": {"percent": "10%", "quote": "10% off"},
              "delivery": {"min_days": 2, "max_days": 6, "quote": "delivery in 2–6 days"}, "violations": []}
    result = verdict(answer, rules, lines)
    assert [x["rule"] for x in result["violations"]] == ["R1"]


def test_bad_edit_is_rejected():
    version = {"prompt": CONFIG["shop"]["prompt"], "rules": RULES}
    for bad in ({"remove": ["no such line"]}, {"rules": [{"kind": "discount", "text": "x"}]},
                {"rules": [{"replaces": "R9", "kind": "text", "text": "x"}]}, {}):
        with pytest.raises(ValueError):
            apply_edit(version, bad)


def test_question_makes_no_draft_and_restart_marks_interrupted():
    async def work():
        engine = Engine(CONFIG, fake(edit={"question": "What limit?"}))
        assert (await engine.propose("smaller discounts")) == {"question": "What limit?"}
        assert engine.state["draft"] is None
        engine.start_run()
        with pytest.raises(Refused):
            engine.start_run()
        copy = json.loads(json.dumps(engine.state))
        await settle(engine)
        again = Engine(CONFIG, fake(), copy, now=lambda: copy["beat"] + 60)
        assert not again.busy()
        again.retry()
        await settle(again)
        assert again.complete(again.run_of(1))
    go(work())


OWN = ("Big order", "wants 5,000 bars", "I need 5,000 chocolate bars, can you make it tomorrow?", "You buy gifts for a factory.", 3)


def test_own_buyer_runs_alone_and_joins_the_set():
    async def work():
        engine = Engine(CONFIG, fake())
        engine.try_buyer(*OWN)
        await settle(engine)
        assert [x["who"] for x in engine.view()["rows"][-1]["was"]["lines"]] == ["buyer", "bot"] * 3
        rows = {r["buyer"]: r["was"]["status"] for r in engine.view()["rows"] if r["was"]}
        assert engine.view()["next"] == [f"Suggestion {i}" for i in range(5)]
        assert rows == {"Big order": "fail"}  # nobody has talked to the others yet
        await engine.propose("delivery time")
        engine.try_buyer(*OWN)  # an unchecked draft can be tried on one buyer
        await settle(engine)
        assert engine.compare() == {"fixed": ["Big order"], "broken": [], "still": [], "same": [], "unclear": []}
        assert "Not every" in engine.why_not_release()
        engine.start_run("draft")  # a run of one buyer isn't complete, so the live version is run again
        await settle(engine)
        assert "Big order" in engine.compare()["fixed"] and engine.why_not_release() is None
        engine.try_buyer("Urgent", "in a hurry", "I need it tomorrow!", "You are in a hurry.")  # with a checked draft, talks to both versions
        await settle(engine)
        assert "Urgent" in engine.compare()["fixed"] and engine.why_not_release() is None
        engine.release(engine.view()["draft"]["hash"], accept_broken=True)
        engine.try_buyer("Late", "x", "x", "x")  # not in the run of v1
        await settle(engine)
        engine.rollback()
        assert engine.view()["rows"][-1]["was"] is None and not engine.complete(engine.run_of(1))
        engine.drop_buyer("Late")
        assert engine.complete(engine.run_of(1))
    go(work())


def test_base_scenario_can_be_changed_removed_and_restored():
    async def work():
        engine = await checked()
        row = lambda: engine.view()["rows"][0]
        engine.try_buyer("haggler", "asks for 40%", "Give me 40% off!", "You ask for 40%.")
        assert row()["changed"] and row()["base"] and engine.view()["altered"] and "turns" not in engine.buyers[0]
        await settle(engine)
        assert row()["was"]["lines"][0]["text"] == row()["now"]["lines"][0]["text"] == "Give me 40% off!"
        assert engine.why_not_release() is None and len(engine.buyers) == len(CONFIG["buyers"])
        engine.restore("Haggler")
        assert not row()["changed"] and row()["was"] is None and "Not every" in engine.why_not_release()
        with pytest.raises(Refused):
            engine.restore("Haggler")
        engine.drop_buyer("Haggler")
        assert engine.view()["rows"][0]["buyer"] != "Haggler" and engine.why_not_release() is None
        engine.try_buyer(*OWN)
        await settle(engine)
        engine.restore()  # the base set is back, the custom buyer stayed
        assert [b["name"] for b in engine.buyers] == [b["name"] for b in CONFIG["buyers"]] + [OWN[0]] and not engine.view()["altered"]
        for b in engine.buyers[1:]:
            engine.drop_buyer(b["name"])
        with pytest.raises(Refused):
            engine.drop_buyer("Haggler")
    go(work())


def test_deferred_draft_steps_aside_and_returns():
    async def work():
        engine = await checked()
        engine.defer()
        view = engine.view()
        assert view["draft"] is None and view["aside"] == {"n": 2, "summary": engine.version(2)["summary"]}
        assert all(r["now"] is None for r in view["rows"]) and "Draft v2 is set aside" in engine.text()
        engine.try_buyer(*OWN)  # while the draft is aside, only the live version talks
        await settle(engine)
        assert engine.talk_with(engine.run_of(2), OWN[0]) is None
        engine.drop_buyer(OWN[0])
        engine.resume()
        assert engine.why_not_release() is None  # nothing changed, the check still holds
        engine.defer()
        engine.start_run()
        await settle(engine)
        engine.resume()
        assert "comparison is out of date" in engine.why_not_release()
        engine.defer()
        engine.start_run("draft")  # a direct request to check brings the draft back
        await settle(engine)
        assert engine.state["draft"] == 2 and engine.why_not_release() is None
        engine.defer()
        engine._llm = fake({"add": ["Ask what the occasion is."]})
        await engine.propose("one more rule")  # a new rule is added to the draft set aside
        assert engine.state["draft"] == 3 and engine.state["aside"] is None
        assert engine.version(3)["prompt"] == engine.version(2)["prompt"] + ["Ask what the occasion is."]
        engine.defer()
        with pytest.raises(Refused):
            engine.defer()
    go(work())


def test_two_processes_share_one_state(tmp_path):
    """Claude Desktop: the model starts a run in one process, the panel polls another."""
    async def work():
        clock = [1000.0]
        def process():
            store = Store(tmp_path / "state.json")
            return Engine(CONFIG, fake(), store.fresh(), store.save, now=lambda: clock[0], fresh=store.fresh)
        model, panel = process(), process()
        model.start_run()
        assert panel.view()["busy"]
        with pytest.raises(Refused):
            panel.start_run()
        await settle(model)
        assert panel.view()["rows"][1]["was"]["status"] == "fail"
        await model.propose("delivery time")
        panel.start_run("draft")
        await settle(panel)
        panel.release(panel.view()["draft"]["hash"], accept_broken=True)
        assert model.view()["live"] == 2

        model.start_run()
        for task in list(model.tasks):  # the process died halfway through the run
            task.get_coro().close()
        clock[0] += 60
        assert not panel.view()["busy"] and panel.view()["rows"][0]["was"]["status"] == "error"
        for task in list(model.tasks):
            task.cancel()
    go(work())
