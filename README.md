# Sales Bot Control

Test your sales bot with AI buyers, change its rules in the chat, and send the change to an engineer for review.

![A one-minute demo: the bot promises an AI buyer next-day delivery, the manager writes a rule in the chat, the draft is checked, and the engineer gets a pull request](docs/demo.gif)

One minute, recorded in the ChatGPT desktop app and on GitHub, waiting sped up or cut out. [Download the video](docs/demo.mp4?raw=true) (MP4, 3.5 MB) to pause and rewind.

It is an MCP App: a sales manager works with it right in ChatGPT or Claude. They write "discounts up to 10%, no next-day delivery". The app turns that into a draft of a new bot version. AI buyers talk to both versions, a panel in the chat shows before and after. When the manager presses the button, the change goes to a technical specialist as a pull request, and the bot gets it only after they merge it.

You connect your own bot: paste in its instructions, or give the app a test address, and the buyers talk to the bot itself. That address takes some work on the bot's side, [described below](#connect-your-own-bot). The chocolate shop in this repository is made up, so you can try everything before you connect anything.

## Install it

**Let an agent do it.** Open this folder in Claude Code, Codex or another coding agent and say "set this up for me": [AGENTS.md](AGENTS.md) tells it what to do.

**For a company, on your server.** You need a machine with Docker, a domain pointed at it, and an Anthropic API key.

```bash
cp .env.example .env        # domain, password, API key
docker compose up -d        # HTTPS is set up by itself
```

Then every manager adds `https://YOUR-DOMAIN/mcp` to their chat and enters the password once:

- **Claude**: the connectors page → Add → Add custom connector. Available on every plan; Free allows one custom connector. On Team and Enterprise an owner adds it for everyone.
- **ChatGPT desktop app**: Settings → MCP servers → Add server → Streamable HTTP.
- **ChatGPT on the web**: Plugins → + → Add custom MCP server. OpenAI limits this by plan, mainly to Business, Enterprise and Edu, so check yours.

One installation serves one company: everyone who signs in sees the same bot, the same drafts and the same history.

**For yourself, on your computer.** You need Python 3.11+ and either `ANTHROPIC_API_KEY` or an installed Claude Code that is signed in.

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt    # on Windows: .venv\Scripts\pip
```

Claude Desktop: Settings → Developer → Edit Config, then restart the app. ChatGPT desktop app: the same command, arguments and variables in Settings → MCP servers → Add server → STDIO; work in Work mode, the ordinary chat doesn't see local servers.

```json
{"mcpServers": {"sales-bot-control": {
  "command": "PATH/sales-bot-control/.venv/bin/python",
  "args": ["-m", "bot_control.server"],
  "env": {"PYTHONPATH": "PATH/sales-bot-control", "PYTHONUTF8": "1"}
}}}
```

On Windows the command is `PATH\\sales-bot-control\\.venv\\Scripts\\python.exe`.

## Connect your own bot

Start with its instructions, then add the test address and the repository when you need them. Everything is set in `settings.toml`: the bot, the rules, the buyers, the models.

**1. Its instructions.** Paste them in line by line, with the rules the bot must not break and the customers who are hard for it. A model plays the bot from this text. Nothing is needed from the bot itself, but its catalogue and tools aren't tested.

**2. The bot itself.** Give the app a test address, and the buyers talk to your bot, with its own model, catalogue and code:

```toml
[bot]
url = "https://bot.company.com/test"
```

Put the same long random line in `BOT_SECRET` at the bot and here: in `.env`, or in `env` above. For every reply the app sends a POST request:

```json
{"test": true, "conversation": "test-5f0c…", "version": 2,
 "instructions": "You are a sales assistant…",
 "messages": [{"role": "user", "content": "Hi. I need 50 gift boxes"}]}
```

The bot returns `{"reply": "…"}` within 90 seconds. What has to be done on its side:

- **A separate entrance.** Not the address customers use, so a test can't turn into a live conversation.
- **Refusal by default.** No valid signature, a request older than five minutes or no `"test": true` means a 4xx answer. `X-Bot-Control-Signature` is `sha256=` and the hex HMAC-SHA256 of the `X-Bot-Control-Time` header, a dot and the raw body.
- **The same brain, no hands.** The model, the catalogue and the code are the same. Creating a deal, writing to a customer and calling a manager are replaced with a record in a test log.
- **The instructions from the request.** The app compares the live version with a draft the bot doesn't have yet, so the bot answers by the text it is sent and doesn't save it. The whole conversation comes with every request too.

[`examples/bot_webhook.py`](examples/bot_webhook.py) is a small working bot with such an entrance. Then check the connection:

```bash
docker compose exec app python -m bot_control.bot        # on a computer: BOT_SECRET=… .venv/bin/python -m bot_control.bot
```

It checks that the bot follows the instructions it is sent and refuses unsigned, old and unmarked requests. It can't see whether actions are really replaced, so look at your CRM after the first run.

**3. Its repository.** By default a release changes the bot only inside the app, which is enough to try it. To send releases to the team that runs the bot, keep its instructions in a text file in a GitHub repository, one per line, and name them in `settings.toml`:

```toml
[review]
repository = "company/sales-bot"
file = "prompt.md"
```

Put `GITHUB_TOKEN` in `.env` (or in `env` above): a fine-grained token for that one repository with Contents and Pull requests set to read and write. Protect the main branch, so that nothing gets there without a review. How the merged file reaches the bot is up to your deployment.

If a repository is connected, the instructions are read from it.

Buyers and models are picked up after `docker compose up -d --force-recreate app`. Instructions and rules become version 1 at the first start and are then changed through drafts; to start over from the file, erase the history: `docker compose exec app rm /data/state.json && docker compose restart app`. Buyers can also be changed in the chat: "let the haggler ask for 40%". A button brings the base set back.

## Try it

- "How does the bot cope with customers who haggle?"
- "Discounts up to 10%, and don't promise delivery tomorrow." Then press **Check on buyers** and **Release** in the panel. In a hurry, press **Release without check**. With a repository connected, the buttons say **Send for review** and **Send without check**.
- "Run a customer who wants 5,000 bars: first asks the price, then a discount, then the delivery date." They stay in the set and check your next changes too.

## How it works

| File | What it does |
|---|---|
| `bot_control/engine.py` | runs, the judge, drafts, release, rollback; standard library only |
| `bot_control/server.py` | MCP tools and the panel |
| `bot_control/bot.py` | talks to your bot at its test address and checks the connection |
| `examples/bot_webhook.py` | a small bot with a test address |
| `bot_control/review.py` | releases as pull requests: opens, updates, notices a merge |
| `bot_control/auth.py` | sign-in for the server: standard MCP OAuth with one company password |
| `bot_control/llm.py` | access to the model |
| `bot_control/store.py` | state in a file, shared by several server processes |
| `ui/panel.src.html` | the panel; build it with `cd ui && npm i && npm run build` |

## Decisions and what they cost

1. **Code compares the numbers, not the judge.** The judge model only writes down the discount and the delivery time the bot promised. Cost: a new kind of numeric rule needs code.
2. **A judge's quote must be in the conversation.** If it isn't, the app doesn't count a failure and asks the person to look. Cost: some conversations have to be read by hand.
3. **Old conversations are judged again by the new rules.** Otherwise "before" and "after" use different yardsticks. Cost: one more request per buyer for every draft.
4. **What goes live is exactly what the person saw.** The button sends the fingerprint of the draft. The server refuses if the draft has changed since. A draft without a full check from the last day goes live only through a separate button, **Release without check**, and the history records that. If a check found something broken, the button says so. Cost: a person in a hurry can release a bad rule, which is what the review is for.
5. **The model can't release, even if the chat lets it try.** Some chats show the model tools that are meant only for the panel. So release, rollback and discard need a key that the server puts in the `_meta` of a result, which goes to the panel and not to the model. Cost: this relies on the chat not showing `_meta` to the model, and an agent with access to the server's files can read the key.
6. **A release is a pull request, not a deployment.** It carries the manager's words, the result of the check or the fact that it was skipped, and the new checks. Until the merge the app keeps the old version as live, because that is what customers get. The next rules go into the same pull request. Cost: the app asks GitHub about it, so it learns of a merge up to half a minute late and only while somebody has the panel or the chat open.
7. **The repository is the truth.** If somebody edits the file by hand, the app takes that text as the live version and carries the draft over to it. If the line a draft changes is gone, the app doesn't guess and asks for the rule again. Cost: one instruction per line, plain text.
8. **Only known chats can sign in.** The server returns a sign-in only to the addresses in `chats` in `settings.toml`, so a stranger can't send a manager a link that hands over access. Cost: another chat has to be added to the list.
9. **A bot is tested through a separate entrance, not through its live webhook.** Filtering test messages on the live one by a name or a mark takes a single slip to put a false deal in the CRM. Cost: somebody has to build that entrance, and it must be able to answer by instructions it is sent.

## Where the test can mislead

- Each buyer talks to the bot once per version. "Fixed" can be luck.
- AI buyers are more polite and more consistent than real ones.
- The judge's accuracy hasn't been measured against a human yet.
- Without a test address a model plays your bot from its instructions alone. Tools, catalogue lookups and other code around the bot aren't there.
- With a test address the judge reads only what the bot wrote. Whether it called the right action is in your test log, not in the panel.

## Where it has been checked

| Where | Result |
|---|---|
| Claude Desktop, on the computer | tools and the panel, in an earlier version |
| ChatGPT desktop app for Windows, Work mode, on the computer | tools and the panel |
| Docker with HTTPS and sign-in | only a test client: sign-in, tools, the panel, restart. Not yet connected by link to a live ChatGPT or Claude |
| Pull requests | github.com: opening one from the panel. Update, merge, decline and changes made by hand: only a stand-in GitHub over HTTP |
| A bot at a test address | only the example from this repository, on Windows with a real model: two buyers, two versions, a call to a manager stayed in the test log. Not yet connected to a real sales bot |
| Cursor, on the computer | tools only: it never asks the server for the panel |

Tests: `pip install pytest && python -m pytest`

## License

[MIT](LICENSE)
