"""A small sales bot with a test entrance for Sales Bot Control. Take the idea, or the file, into your own bot.

BOT_SECRET=... python -m examples.bot_webhook    then put url = "http://127.0.0.1:8900/test" in [bot] in settings.toml

One brain, two pairs of hands. The live entrance and the test entrance call the same answer(). They differ in where
the instructions come from and in what happens when the bot decides to do something."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# What the code around the instructions adds. Your bot has its own: tools, a catalogue, the customer's history
ACTIONS = """
When you pass the customer to a person, start the message with [CALL_MANAGER]. The customer doesn't see this mark."""


async def answer(llm, instructions: str, messages: list[dict], do) -> str:
    """The brain, the same for customers and for tests. do(action, details) is the only way it reaches the outside."""
    text = (await llm("bot", instructions + ACTIONS, messages)).strip()
    if "[CALL_MANAGER]" in text:
        text = text.replace("[CALL_MANAGER]", "").strip()
        do("call_manager", messages[-1]["content"])
    return text


# The live entrance would be:
#   await answer(llm, instructions_from_your_repository, messages, do=really_call_the_manager)


def genuine(secret: str, headers, body: bytes) -> bool:
    """The signature covers the time and the raw body. The time keeps an old request from being sent again."""
    moment = headers.get("X-Bot-Control-Time", "")
    if not (moment.isascii() and moment.isdigit()) or abs(time.time() - int(moment)) > 300:
        return False
    right = "sha256=" + hmac.new(secret.encode(), moment.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(right.encode(), headers.get("X-Bot-Control-Signature", "").encode())


def serve(llm, secret: str, port: int = 8900, record=lambda *what: print("TEST ONLY, nothing was done:", *what, flush=True)) -> ThreadingHTTPServer:
    if len(secret) < 16:
        raise SystemExit("Set BOT_SECRET, at least 16 characters, the same here and in Sales Bot Control.")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            if self.path != "/test" or not 0 < size <= 1_000_000:
                return self.reply(404, {"error": "not found"})
            body = self.rfile.read(size)
            if not genuine(secret, self.headers, body):
                return self.reply(401, {"error": "wrong signature or time"})
            request = json.loads(body)
            if request.get("test") is not True:  # refuse by default: this entrance never serves customers
                return self.reply(400, {"error": "tests only"})
            try:
                # Nothing is saved: the text of the version and the whole conversation come with every request
                text = asyncio.run(answer(llm, request["instructions"], request["messages"],
                                          do=lambda action, details: record(request["conversation"], action, details)))
            except Exception as problem:
                print("The bot failed:", problem, flush=True)
                return self.reply(502, {"error": "the bot failed, see its log"})
            self.reply(200, {"reply": text})

        def reply(self, code: int, content: dict):
            raw = json.dumps(content, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    from bot_control.llm import make_llm  # only to have a model to talk to; your bot already has one

    settings = tomllib.loads((Path(__file__).parent.parent / "settings.toml").read_text("utf-8"))["llm"]
    server = serve(make_llm(settings), os.environ.get("BOT_SECRET", ""))
    print("The test entrance is at http://127.0.0.1:8900/test", flush=True)
    server.serve_forever()
