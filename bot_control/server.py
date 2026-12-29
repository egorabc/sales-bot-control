"""MCP server with a panel.

python -m bot_control.server           on your own computer, the chat starts it itself (stdio)
python -m bot_control.server --http    over the network; with BOT_CONTROL_URL and BOT_CONTROL_PASSWORD, for the whole company"""
from __future__ import annotations

import hmac
import os
import sys
import tomllib
from inspect import isawaitable
from pathlib import Path
from typing import Literal

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from .auth import Gate
from .bot import connect
from .engine import Engine, Refused
from .llm import make_llm
from .review import GitHub
from .store import Store, panel_key

ROOT = Path(__file__).resolve().parent.parent
PANEL = "ui://sales-bot-control/panel.html"

# The chat may have dozens of other tools and often picks by the first lines alone, so they say when they are needed
INSTRUCTIONS = """The person's own sales bot is connected here. When they say "the bot" or "our bot", or talk about its customers, discounts,
delivery promises or rules, they mean this bot: use these tools, even if they don't name Sales Bot Control. Never answer from general knowledge
about bots: how this one behaves is only known from its conversations with AI buyers.
A question about how the bot copes: run_buyers(version="live").
The person states a rule for the bot: propose_rule with their words unchanged. Don't start the check of the draft yourself:
the person presses the button in the panel. run_buyers(version="draft") only if they directly ask you to check it.
They ask to run a customer or a situation that isn't in the set ("a customer who wants 5,000 bars"): make up a buyer and call try_buyer.
They ask to change the script of an existing buyer ("let the haggler ask for 40%"): look at the script with get_dialog,
change only what they asked for and call try_buyer with the same name. Removing buyers and bringing back the base set is done by the person in the panel.
Talk about buyers through their situation ("the customer in a hurry"), not by the name from the table.
They need the conversation itself, not the result: get_dialog.
A run goes on in the background for a minute or two, the panel shows its progress. Results: get_results.
Only the person can release, discard and roll back, with a button in the panel. Don't promise to do it yourself.
If a repository is set, a release is a pull request: until a technical specialist merges it, the bot answers customers the old way.
Don't say that the bot has already changed while the results say the version is waiting.
A message sent by a button in the panel is the person's own words, don't write that the request came from the panel.
Answer in the language of the person's last message, whatever language their other settings use, in up to three sentences, without headings or lists: the main thing and, if there is one, a single tip on what to do next.
The person sees the diff, the results and the list of buyers in the panel, don't retell them. Go into detail only if they ask."""


def build(engine: Engine, secret: str, gate: Gate | None = None) -> MCPServer:
    """secret is the panel key. It travels only in the _meta of a result: the chat hands that to the panel and doesn't show it to the model.
    gate is the sign-in, needed only on a server."""
    apps = Apps()
    apps.add_html_resource(PANEL, (Path(__file__).parent / "panel.html").read_text("utf-8"),
                           name="Sales Bot Control", prefers_border=False)

    def reply(note: str = "", error: bool = False) -> CallToolResult:
        text = "\n".join(x for x in (note, engine.text(), "Reply to the person in the language of their last message.") if x)
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content={**engine.view(), "note": note}, is_error=error,
                              _meta={"sales-bot-control/key": secret})

    async def attempt(action, note: str = "") -> CallToolResult:
        try:
            done = action()
            if isawaitable(done):
                await done
        except Refused as refusal:
            return reply(f"Refused: {refusal}", error=True)
        return reply(note)

    async def by_human(key: str, action, note: str = "") -> CallToolResult:
        """Some chats show the model even the tools meant only for the panel. So the server doesn't rely
        on visibility and refuses without the panel key."""
        if not hmac.compare_digest(key.encode(), secret.encode()):
            return CallToolResult(content=[TextContent(type="text", text="Refused: only a person can do this, with the button in the panel.")],
                                  structured_content={"note": "This panel is out of date, open Sales Bot Control in the chat again."}, is_error=True)
        return await attempt(action, note)

    read = ToolAnnotations(read_only_hint=True)
    write = ToolAnnotations(read_only_hint=False, destructive_hint=False)
    danger = ToolAnnotations(read_only_hint=False, destructive_hint=True)

    # Visible to the model. The second key is the older spelling of the same address: some clients read only that one
    opens_panel = dict(resource_uri=PANEL, meta={"ui/resourceUri": PANEL})

    @apps.tool(**opens_panel, title="Run the buyers", annotations=write)
    async def run_buyers(version: Literal["live", "draft"] = "live") -> CallToolResult:
        """Tests the person's sales bot: AI buyers talk to it, a judge checks its rules, the results open in a panel.

        Use it for any question about how the bot copes, behaves or answers, such as "How does the bot cope with customers who haggle?"
        or "Does our bot promise too much?". Don't answer those from general knowledge. live is the released version, draft is the draft,
        only when directly asked to check it. The person sees progress and results in the panel: answer in one sentence."""
        await engine.catch_up()
        return await attempt(lambda: engine.start_run(version), "The run has started.")

    @apps.tool(**opens_panel, title="Propose a rule", annotations=write)
    async def propose_rule(words: str) -> CallToolResult:
        """Changes the person's sales bot: turns their words into a draft of a new version. Nothing changes in the live version.

        Use it whenever they say what the bot should or shouldn't do, such as "Discounts up to 10%, and don't promise delivery tomorrow".

        words: exactly what the person wrote, in their language, not translated or reworded.
        The person sees the diff in the panel, don't retell it: answer in up to three sentences, without headings or lists."""
        await engine.catch_up()
        try:
            result = await engine.propose(words)
        except Refused as refusal:
            return reply(f"Refused: {refusal}", error=True)
        except Exception as problem:
            return reply(f"Couldn't prepare the edit: {problem}", error=True)
        return reply(f"This needs clarifying: {result['question']}" if "question" in result else "The draft is ready, it hasn't been checked. The person checks it on buyers or releases it right away, with the buttons in the panel.")

    @apps.tool(**opens_panel, title="Run one buyer", annotations=write)
    async def try_buyer(name: str, trait: str, opening: str, role: str, turns: int | None = None) -> CallToolResult:
        """Tests the person's sales bot on one customer they described, new or changed, and keeps that buyer in the set.

        Use it for requests such as "Run a customer who wants 5,000 bars" or "What if someone asks for a refund?". Write every field in the language of the bot.

        name: one or two words; trait: up to five words; opening: the buyer's first message in the shop chat,
        with every detail from the request; role: who they are and what they want, addressed as "you".
        If the person described how the conversation goes, spell it out in role step by step: "1) … 2) …".
        turns: how many times the bot replies, 1 to 6: as many as the person asked for, otherwise leave it out.
        Using an existing name changes the script of that buyer, base ones included."""
        return await attempt(lambda: engine.try_buyer(name, trait, opening, role, turns), "The conversation with the buyer has started.")

    # Only for the panel: the chat shouldn't show these to the model, and if it does, they refuse without the key
    only_app = dict(resource_uri=PANEL, visibility=["app"])

    @apps.tool(**only_app, annotations=write)
    async def retry(key: str = "") -> CallToolResult:
        """Repeats the conversations that didn't finish."""
        return await by_human(key, engine.retry)

    @apps.tool(**only_app, annotations=danger)
    async def drop_buyer(name: str, key: str = "") -> CallToolResult:
        """Removes a buyer together with their conversations."""
        return await by_human(key, lambda: engine.drop_buyer(name), "The buyer has been removed.")

    @apps.tool(**only_app, annotations=danger)
    async def restore_buyers(name: str = "", key: str = "") -> CallToolResult:
        """Brings back the original script of the buyer called name, or the whole base set without a name."""
        return await by_human(key, lambda: engine.restore(name), "The original script is back.")

    @apps.tool(**only_app, annotations=danger)
    async def release(shown: str, accept_broken: bool = False, skip_check: bool = False, key: str = "") -> CallToolResult:
        """Releases the draft the person sees in the panel: as a pull request if a repository is set, otherwise inside the app."""
        if engine.review:
            return await by_human(key, lambda: engine.submit(shown, accept_broken, skip_check))
        return await by_human(key, lambda: engine.release(shown, accept_broken, skip_check),
                              "Released inside Sales Bot Control. Nothing left it: no repository is set for pull requests.")

    @apps.tool(**only_app, annotations=danger)
    async def rollback(key: str = "") -> CallToolResult:
        """Brings back the previous version."""
        return await by_human(key, engine.rollback, "The rollback is a draft, it goes to review like any change." if engine.review else "The previous version is back.")

    @apps.tool(**only_app, annotations=write)
    async def discard(key: str = "") -> CallToolResult:
        """Discards the draft."""
        return await by_human(key, engine.discard, "The draft has been discarded.")

    @apps.tool(**only_app, annotations=write)
    async def defer(key: str = "") -> CallToolResult:
        """Sets the draft aside: it stays out of the way until it is brought back."""
        return await by_human(key, engine.defer, "The draft has been set aside.")

    @apps.tool(**only_app, annotations=write)
    async def resume(key: str = "") -> CallToolResult:
        """Brings back the draft that was set aside."""
        return await by_human(key, engine.resume, "The draft is open again.")

    server = MCPServer("sales-bot-control", title="Sales Bot Control", instructions=INSTRUCTIONS, extensions=[apps],
                       auth_server_provider=gate, auth=gate and gate.settings())
    if gate:
        server.custom_route("/login", methods=["GET", "POST"])(gate.login)

    @server.tool(title="Run results", annotations=read)
    async def get_results() -> CallToolResult:
        """How the person's sales bot did in the last run: the live version, results by buyer, how the draft compares, whether a pull request is waiting."""
        await engine.catch_up()
        return reply()

    @server.tool(title="Full conversation", annotations=read)
    async def get_dialog(buyer: str) -> str:
        """What the sales bot and one buyer said to each other, word for word, and the buyer's script, in the draft and in the live version."""
        row = next((r for r in engine.view()["rows"] if r["buyer"].lower() == buyer.strip().lower()), None)
        if not row:
            return "There is no such buyer. There are: " + ", ".join(b["name"] for b in engine.buyers)
        view = engine.view()
        sides = [(f"Live version, v{view['live']}", row["was"])]
        if view["draft"]:
            sides.append((f"Draft, v{view['draft']['n']}", row["now"]))
        talks = [title + ":\n" + "\n".join(f"{'Buyer' if x['who'] == 'buyer' else 'Bot'}: {x['text']}" for x in side["lines"])
                 for title, side in sides if side and side["lines"]]
        script = f"Script. First message: {row['opening']}\nRole: {row['role']}"
        return "\n\n".join([script, *(talks or ["Nobody has talked to this buyer yet."])])

    return server


def main():
    config = tomllib.loads(Path(os.environ.get("BOT_CONTROL_CONFIG", ROOT / "settings.toml")).read_text("utf-8"))
    path = Path(os.environ.get("BOT_CONTROL_STATE", ROOT / "data" / "state.json"))
    store, http, url = Store(path), "--http" in sys.argv, os.environ.get("BOT_CONTROL_URL", "")
    # Without a sign-in the server listens only to its own computer: anyone who reaches it spends your model budget
    gate = Gate(path.with_suffix(".auth"), os.environ.get("BOT_CONTROL_PASSWORD", ""), url, config["server"]["chats"]) if http and url else None
    where = config.get("review") or {}
    review = GitHub(where, os.environ.get("GITHUB_TOKEN", "")) if where.get("repository") else None
    server = build(Engine(config, make_llm(config["llm"]), store.fresh(), store.save, fresh=store.fresh, review=review, bot=connect(config)), panel_key(path), gate)
    if not http:
        server.run("stdio")
    elif gate:
        # Stateless: a restart of the server doesn't break chats that are already connected. The Host check protects
        # servers without a sign-in, here every request carries a token
        server.run("streamable-http", host="0.0.0.0", port=int(os.environ.get("PORT", "8765")), stateless_http=True,
                   transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    else:
        server.run("streamable-http", host="127.0.0.1", port=int(os.environ.get("PORT", "8765")))


if __name__ == "__main__":
    main()
