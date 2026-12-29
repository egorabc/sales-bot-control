import asyncio

from mcp.client import Client

from bot_control.engine import Engine
from bot_control.server import PANEL, build
from bot_control.store import panel_key
from tests.test_engine import CONFIG, fake, settle


def test_model_sees_no_release_and_panel_flow_works():
    async def work():
        engine = Engine(CONFIG, fake())
        async with Client(build(engine, "panel-secret")) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            hidden = {n for n, t in tools.items() if ((t.meta or {}).get("ui") or {}).get("visibility") == ["app"]}
            assert hidden == {"retry", "release", "rollback", "discard", "drop_buyer", "restore_buyers", "defer", "resume"}
            page = (await client.read_resource(PANEL)).contents[0]
            assert page.mime_type == "text/html;profile=mcp-app"

            refused = await client.call_tool("release", {"shown": "x", "key": "panel-secret"})
            assert refused.is_error and refused.structured_content["live"] == 1
            await client.call_tool("propose_rule", {"words": "discount up to 10%"})
            await client.call_tool("run_buyers", {"version": "draft"})
            await settle(engine)
            state = (await client.call_tool("get_results", {})).structured_content
            assert state["draft"]["blocked"] is None
            # The model sees the text and the structure of a result but not _meta: the key must be in neither
            answer = await client.call_tool("get_results", {})
            assert answer.meta["sales-bot-control/key"] == "panel-secret"
            assert "panel-secret" not in str(answer.structured_content) and "panel-secret" not in answer.content[0].text
            for name in hidden:
                args = {"shown": state["draft"]["hash"], "name": "Quiet"} if name in ("release", "drop_buyer") else {}
                denied = await client.call_tool(name, args)
                assert denied.is_error and "only a person" in denied.content[0].text and not (denied.meta or {}).get("sales-bot-control/key")
            same = (await client.call_tool("get_results", {})).structured_content
            assert {**same, "note": ""} == {**state, "note": ""}
            done = await client.call_tool("release", {"shown": state["draft"]["hash"], "key": "panel-secret"})
            assert done.structured_content["live"] == 2
            talk = (await client.call_tool("get_dialog", {"buyer": "quiet"})).content[0].text
            assert "Bot:" in talk and "Role: You answer" in talk
    asyncio.run(work())


def test_processes_share_one_panel_key(tmp_path):
    keys = {panel_key(tmp_path / "state.json") for _ in range(3)}
    assert len(keys) == 1 and len(keys.pop()) > 20
    assert [p.name for p in tmp_path.iterdir()] == ["state.key"]
