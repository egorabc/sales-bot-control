"""Access to the model. The engine knows only the function llm(role, system, messages)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path


def claude_program() -> str | None:
    """CLAUDE_BIN is the full path, for when an app starts the server without the right PATH."""
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude")


def make_llm(settings: dict):
    provider = settings["provider"]
    if provider == "auto":
        has_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        provider = "claude-cli" if not has_key and claude_program() else "anthropic"
    if provider == "anthropic":
        return anthropic_llm(settings)
    if provider == "claude-cli":
        return cli_llm(settings)
    raise ValueError(f"unknown provider: {provider}")


def anthropic_llm(settings: dict):
    from anthropic import AsyncAnthropic
    client = None

    async def llm(role: str, system: str, messages: list[dict]) -> str:
        nonlocal client
        client = client or AsyncAnthropic()  # the key is needed at the first run, not when the server starts
        reply = await client.messages.create(
            model=settings[role], max_tokens=8000, system=system, messages=messages,
            output_config={"effort": "low" if role in ("bot", "buyer") else "medium"})
        if reply.stop_reason != "end_turn":
            raise RuntimeError(f"the model stopped: {reply.stop_reason}")
        return "".join(b.text for b in reply.content if b.type == "text")

    return llm


def cli_llm(settings: dict):
    """Local use without a key: through an installed Claude Code and its sign-in. Slower than the API."""
    program = claude_program()
    if not program:
        raise RuntimeError("claude not found: install Claude Code or set ANTHROPIC_API_KEY")

    async def llm(role: str, system: str, messages: list[dict]) -> str:
        names = {"user": "THEM", "assistant": "YOU"}
        talk = messages[0]["content"] if len(messages) == 1 else (
            "\n\n".join(f"{names[m['role']]}: {m['content']}" for m in messages) + "\n\nWrite only your own next message.")
        # The system prompt goes in a file: Windows mangles long text with line breaks on the command line.
        # --safe-mode keeps the computer owner's personal settings, CLAUDE.md and connectors out of the conversation.
        with tempfile.TemporaryDirectory(prefix="bot-control-") as folder:
            prompt = Path(folder) / "system.txt"
            prompt.write_text(system, "utf-8")
            return await run(role, prompt, talk, folder)

    async def run(role: str, prompt: Path, talk: str, folder: str) -> str:
        process = await asyncio.create_subprocess_exec(
            program, "-p", "--safe-mode", "--model", settings[role], "--effort", "low" if role in ("bot", "buyer") else "medium",
            "--system-prompt-file", str(prompt), "--tools", "", "--no-session-persistence", "--output-format", "json", cwd=folder,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(process.communicate(talk.encode()), 180)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError("the model didn't answer within 3 minutes") from None
        try:
            reply = json.loads(out)
        except ValueError:
            raise RuntimeError(err.decode(errors="replace")[:300] or "claude returned no answer") from None
        if reply.get("is_error"):
            raise RuntimeError(str(reply.get("result"))[:300])
        return reply["result"]

    return llm
