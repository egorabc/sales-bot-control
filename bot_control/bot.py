"""The person's own bot: the app sends it the buyers' messages at a separate test address.

python -m bot_control.bot    checks the connection: the bot answers by the instructions it is sent and refuses everything unsigned"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import ssl
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import truststore

TRUST = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def sign(secret: str, moment: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), moment.encode() + b"." + body, hashlib.sha256).hexdigest()


class Webhook:
    def __init__(self, url: str, secret: str):
        self.url, self.secret = url, secret
        self.id = hashlib.sha256(url.encode()).hexdigest()[:12]  # marks the runs: answers from different bots are not compared
        if not url.startswith(("https://", "http://")):
            raise SystemExit("url in [bot] must start with https://.")
        if len(secret) < 16:
            raise SystemExit("[bot] names a test address, but BOT_SECRET is empty or shorter than 16 characters.")

    async def ask(self, conversation: str, version: int, instructions: str, messages: list[dict]) -> str:
        return await self.post({"test": True, "conversation": conversation, "version": version,
                                "instructions": instructions, "messages": messages})

    async def post(self, content: dict, secret: str = "", age: int = 0) -> str:
        body, moment = json.dumps(content, ensure_ascii=False).encode(), str(int(time.time()) - age)
        request = urllib.request.Request(self.url, method="POST", data=body, headers={
            "Content-Type": "application/json", "User-Agent": "sales-bot-control",
            "X-Bot-Control-Time": moment, "X-Bot-Control-Signature": sign(secret or self.secret, moment, body)})

        def work() -> str:
            try:
                with urllib.request.urlopen(request, timeout=90, context=TRUST) as answer:
                    raw = answer.read(200_000)
            except urllib.error.HTTPError as problem:
                hint = " Check that BOT_SECRET is the same on both sides." if problem.code in (401, 403) else ""
                raise Refusal(f"the bot's test address answered {problem.code}.{hint}", problem.code) from None
            except OSError as problem:  # no network, a wrong name, a timeout
                raise RuntimeError(f"no answer from the bot's test address: {getattr(problem, 'reason', None) or problem}") from None
            try:
                text = json.loads(raw)["reply"]
            except (ValueError, KeyError, TypeError):
                text = None
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError('the bot\'s test address must return JSON like {"reply": "text"}')
            return text.strip()
        return await asyncio.to_thread(work)


class Refusal(RuntimeError):
    def __init__(self, text: str, code: int):
        super().__init__(text)
        self.code = code


async def check(bot: Webhook) -> list[tuple[bool, str]]:
    """What can be seen from outside. Whether actions are replaced with stubs can't be: that is for the person to look at."""
    def content(word: str) -> dict:
        return {"test": True, "conversation": f"check-{uuid.uuid4().hex}", "version": 1,
                "instructions": f"This is a connection check. Whatever the customer writes, reply with one word: {word}", "messages": [{"role": "user", "content": "Hi"}]}

    async def follows() -> tuple[bool, str]:
        for word in ("PINEAPPLE", "LANTERN"):  # two different ones: a bot that keeps the first text would fail on the second
            answer = await bot.post(content(word))
            if word not in answer.upper():
                return False, f"the bot answers by the instructions it is sent. Asked for {word}, it said: {answer[:100]}"
        return True, "the bot answers by the instructions it is sent"

    async def refuses(what: str, body: dict, **how) -> tuple[bool, str]:
        try:
            await bot.post(body, **how)
        except Refusal as refusal:
            return 400 <= refusal.code < 500, f"{what} is refused ({refusal.code})"
        return False, f"{what} is refused. It was answered"

    async def safe(step) -> tuple[bool, str]:
        try:
            return await step
        except RuntimeError as problem:
            return False, str(problem)

    live = content("PINEAPPLE")
    live["test"] = False
    return [await safe(step) for step in (
        follows(), refuses("a wrong signature", content("PINEAPPLE"), secret="another-secret-entirely"),
        refuses("a request signed an hour ago", content("PINEAPPLE"), age=3600), refuses("a request without the test mark", live))]


def connect(config: dict) -> Webhook | None:
    url = (config.get("bot") or {}).get("url")
    return Webhook(url, os.environ.get("BOT_SECRET", "")) if url else None


def main():
    root = Path(__file__).resolve().parent.parent
    bot = connect(tomllib.loads(Path(os.environ.get("BOT_CONTROL_CONFIG", root / "settings.toml")).read_text("utf-8")))
    if not bot:
        raise SystemExit("url in [bot] is empty: a model plays the bot from its instructions.")
    results = asyncio.run(check(bot))
    for good, text in results:
        print("ok  " if good else "FAIL", text)
    print("Look yourself: ask the test address for a person or an order, and make sure nothing appeared in your CRM and no message was sent.")
    raise SystemExit(0 if all(good for good, _ in results) else 1)


if __name__ == "__main__":
    main()
