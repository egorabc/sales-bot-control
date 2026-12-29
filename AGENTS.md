# For agents

Sales Bot Control is an MCP server with a panel. The person who asks you is often not technical: do the steps yourself, ask one question at a time, and don't retell this file.

## Set it up on this computer

1. Find Python 3.11 or newer. Make the environment in this folder: `python -m venv .venv`, then `.venv/bin/pip install -r requirements.txt` (Windows: `.venv\Scripts\pip`).
2. Check the model access: `claude --version` works and Claude Code is signed in, or `ANTHROPIC_API_KEY` is set. If neither, ask the person to do one of the two themselves. Never ask for a key in the chat.
3. Check the server. It must print `ok`:

   ```bash
   .venv/bin/python -c "import asyncio, sys; from mcp.client import Client; from mcp.client.stdio import StdioServerParameters, stdio_client
   async def main():
       async with Client(stdio_client(StdioServerParameters(command=sys.executable, args=['-m', 'bot_control.server']))) as c:
           print('ok' if any(t.name == 'run_buyers' for t in (await c.list_tools()).tools) else 'no tools')
   asyncio.run(main())"
   ```

4. Connect the chat the person uses. Take absolute paths, keep the other servers in the file, and make a copy of the file first.
   - **ChatGPT desktop app or Codex**, `~/.codex/config.toml`:

     ```toml
     [mcp_servers.sales-bot-control]
     command = "/absolute/path/sales-bot-control/.venv/bin/python"
     args = ["-m", "bot_control.server"]
     env = { PYTHONPATH = "/absolute/path/sales-bot-control", PYTHONUTF8 = "1" }
     startup_timeout_sec = 30
     ```

   - **Claude Desktop**, `claude_desktop_config.json` (Settings → Developer → Edit Config): the JSON from [README.md](README.md).
   - If Sales Bot Control doesn't find Claude Code, add `CLAUDE_BIN` with its full path to `env`.
5. Ask the person to quit the app completely and open it again. In ChatGPT they need Work mode. First message: "How does the bot cope with customers who haggle?"

## Connect the person's own bot

Everything is in `settings.toml`. Ask for, in this order:

1. The bot's instructions. Put them into `prompt`, one per line, word for word. Don't improve them: Sales Bot Control must test what the bot really has.
2. The promises it must not break: the discount limit, the delivery time, anything else. A number goes into a `discount` or `delivery` rule, the rest into `text`.
3. Three to six kinds of difficult customers. Write each buyer as a person with a goal, not as a test.
4. The language, in `language`.

If there is already a history, `data/state.json` (or the path in `BOT_CONTROL_STATE`) keeps the old version 1. Ask before you delete it.

### Let the buyers talk to the bot itself

Without this a model plays the bot from its instructions. Offer it when the bot has a catalogue, tools or code that matter.

1. The bot needs a separate test entrance. The contract is in [README.md](README.md#connect-your-own-bot), a working one is `examples/bot_webhook.py`. If you can work in the bot's code, propose the change there and let its owner review it. Never point `url` at the address customers use.
2. Go through every action the bot can do outside: deals, messages, calls to people, stock, writes to its database and memory. In the test entrance each one only writes to a test log. If you can't tell what an action does, ask.
3. Verify the signature over the raw body, not over JSON that was parsed and written again. In n8n that is the Raw Body option of the Webhook node; the test Webhook leads to the same agent, and before every action outside there is a branch for tests.
4. Put `url` into `[bot]`. The person puts the same long random line into `BOT_SECRET` on both sides themselves: `.env` in Docker, `env` of the server in the chat's settings on a computer.
5. Run `python -m bot_control.bot`. Every line must say `ok`. Then ask the person to look into the CRM: nothing new should be there.

## Send releases as pull requests

Fill in `[review]` in `settings.toml`. The file in the repository holds only the bot's instructions, one per line; `#` headings and empty lines are fine. The person creates the token on GitHub and puts it into `GITHUB_TOKEN` themselves: fine-grained, that one repository, Contents and Pull requests read and write. Suggest protecting the main branch.

## Put it on a server

`cp .env.example .env`, let the person fill it in, `docker compose up -d`. It needs a domain pointed at the machine and open ports 80 and 443. The address for the chats is `https://DOMAIN/mcp`.

## Change the code

- Tests: `pip install pytest && python -m pytest`. They don't call a model and don't need a network.
- The panel is built: edit `ui/panel.src.html`, then `cd ui && npm i && npm run build`. Don't edit `bot_control/panel.html`.
- `bot_control/engine.py` uses only the standard library, `bot_control/review.py` and `bot_control/bot.py` add `truststore` for certificates.
- Release, rollback and discard belong to the person. Don't give them to the model, don't read the panel key and don't call them yourself.
