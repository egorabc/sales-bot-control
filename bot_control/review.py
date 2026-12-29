"""Release as a pull request: a technical specialist reads the change before the live bot gets it.

The repository holds the bot's instructions in a text file, one per line. Empty lines and lines starting with # are left alone."""
from __future__ import annotations

import asyncio
import base64
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from typing import Callable

import truststore

# The computer's own certificate check: Python's copy of the Windows store can stumble over an expired root
TRUST = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


class Trouble(Exception):
    """GitHub is out of reach or refused. The text is shown to the person."""


def instructions(text: str) -> list[str]:
    return [x.strip() for x in text.splitlines() if x.strip() and not x.strip().startswith("#")]


def carry(old: list[str], new: list[str], lines: list[str]) -> list[str]:
    """Repeats the edit old -> new on lines, which may have headings, empty lines and other people's changes."""
    free, at = list(range(len(lines))), []
    for x in old:
        found = next((i for i in free if lines[i].strip() == x.strip()), None)
        if found is not None:
            free.remove(found)
        at.append(found)
    gone, put = set(), {}
    for op, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        for i in range(a, b):
            if at[i] is None:
                raise ValueError(f"The repository no longer has the line “{old[i]}”.")
            gone.add(at[i])
        if a < b:
            place = at[a]
        else:  # a new line goes after its neighbour above, or before the one below
            above = next((at[i] for i in range(a - 1, -1, -1) if at[i] is not None), None)
            below = next((at[i] for i in range(a, len(old)) if at[i] is not None), len(lines))
            place = below if above is None else above + 1
        put.setdefault(place, []).extend(new[c:d])
    result = []
    for i in range(len(lines) + 1):
        result += put.get(i, [])
        if i < len(lines) and i not in gone:
            result.append(lines[i])
    return result


class GitHub:
    def __init__(self, settings: dict, token: str):
        self.repository, self.file = settings["repository"], settings["file"].strip("/")
        self.base, self.api = settings.get("base", ""), settings.get("api") or "https://api.github.com"
        self.token = token
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", self.repository):
            raise SystemExit("repository in [review] must look like company/sales-bot.")
        if not token:
            raise SystemExit("[review] names a repository, but GITHUB_TOKEN is empty.")

    async def call(self, method: str, path: str, body: dict | None = None) -> dict:
        def work():
            request = urllib.request.Request(
                f"{self.api}/repos/{self.repository}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2026-03-10", "User-Agent": "sales-bot-control", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=10, context=TRUST) as answer:
                    return json.loads(answer.read() or b"{}")
            except urllib.error.HTTPError as problem:
                try:
                    why = json.loads(problem.read()).get("message", "")
                except (ValueError, AttributeError):
                    why = ""
                hint = {401: "check GITHUB_TOKEN", 403: "check the rights of GITHUB_TOKEN",
                        404: f"check that {self.repository} and {self.file} exist and GITHUB_TOKEN can see them"}.get(problem.code)
                raise Trouble(f"GitHub refused ({problem.code}{', ' + why if why else ''})" + (f": {hint}." if hint else ".")) from None
            except (OSError, ValueError) as problem:
                why = getattr(problem, "reason", "")
                raise Trouble("GitHub's certificate didn't pass the check on this computer." if isinstance(why, ssl.SSLError) else "GitHub doesn't answer.") from None
        return await asyncio.to_thread(work)

    async def branch(self) -> str:
        self.base = self.base or (await self.call("GET", ""))["default_branch"]
        return self.base

    async def read(self, branch: str = "") -> tuple[str, str]:
        """The text of the file and its fingerprint: GitHub refuses a write if the file has changed since."""
        branch = branch or await self.branch()
        found = await self.call("GET", f"/contents/{urllib.parse.quote(self.file)}?ref={urllib.parse.quote(branch, safe='')}")
        if not isinstance(found, dict) or found.get("encoding") != "base64":
            raise Trouble(f"{self.file} isn't a text file of up to 1 MB.")
        try:
            return base64.b64decode(found["content"]).decode("utf-8"), found["sha"]
        except UnicodeDecodeError:
            raise Trouble(f"{self.file} isn't a UTF-8 text file.") from None

    async def verdict(self, number: int) -> str:
        found = await self.call("GET", f"/pulls/{number}")
        return "merged" if found.get("merged_at") else found["state"]

    async def send(self, branch: str, number: int | None, edit: Callable[[list[str]], list[str]], title: str, body: str) -> dict:
        """Opens a pull request, or adds a commit to the one that is already open."""
        if not number:
            head = await self.call("GET", f"/git/ref/heads/{urllib.parse.quote(await self.branch())}")
            await self.call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": head["object"]["sha"]})
        try:
            text, sha = await self.read(branch)
            end = "\r\n" if "\r\n" in text else "\n"
            fresh = end.join(edit(text.split(end)))
            if fresh != text:
                await self.call("PUT", f"/contents/{urllib.parse.quote(self.file)}", {
                    "message": title, "branch": branch, "sha": sha, "content": base64.b64encode(fresh.encode()).decode()})
            if number:
                found = await self.call("PATCH", f"/pulls/{number}", {"title": title, "body": body})
            else:
                found = await self.call("POST", "/pulls", {"title": title, "body": body, "head": branch, "base": await self.branch()})
        except (Trouble, ValueError):
            if not number:  # don't leave a branch nobody will look at
                try:
                    await self.call("DELETE", f"/git/refs/heads/{branch}")
                except Trouble:
                    pass
            raise
        return {"number": found["number"], "url": found["html_url"], "branch": branch}


def describe(chain: list[dict], live: dict, check: dict | str, connected: bool = False) -> tuple[str, str]:
    """The title and the text of a pull request. The manager's words go in a code block: they are data, not markup."""
    block = lambda lines, kind="text": [f"```{kind}", *(x.replace("```", "'''") for x in lines), "```", ""]
    title = "Sales bot: " + "; ".join(x["summary"] for x in chain)
    body = ["A sales manager asks to change the bot's instructions. Sent from Sales Bot Control.", "",
            "**In the manager's words**", "", *block([line for x in chain for line in (x["words"] or x["summary"]).splitlines()])]
    if isinstance(check, str):
        body += [f"**Not fully checked on AI buyers.** {check} The manager sent it anyway.", ""]
    else:
        titles = {"fixed": "Fixed", "broken": "Broken", "still": "Still failing", "unclear": "Unclear", "same": "Unchanged"}
        body += ["**Checked on AI buyers**, one conversation each" + (", answered by the bot itself at its test address" if connected else ""), "", *(f"- {titles[k]}: {', '.join(check[k]) or 'none'}" for k in titles), ""]
    rules = lambda version: [f"{r['id']} · {r['text']}" for r in version["rules"]]
    old, new = rules(live), rules(chain[-1])
    if old != new:
        body += ["**What Sales Bot Control will check from now on**", "",
                 *block([f"- {x}" for x in old if x not in new] + [f"+ {x}" for x in new if x not in old], "diff")]
    body += ["Merge it, and Sales Bot Control takes this text as the live version. Close it, and the manager sees that it was declined."]
    return " ".join(title.split())[:120], "\n".join(body)
