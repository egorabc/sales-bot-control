"""A stand-in GitHub over real HTTP: one repository, only what the app calls."""
import base64
import hashlib
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, unquote, urlsplit

TOKEN = "test-token"


class Repository:
    def __init__(self, text: str):
        self.branches, self.pulls, self.commits, self.refuse = {"main": text}, [], [], set()

    def merge(self, number: int, text: str | None = None):
        pull = self.pulls[number - 1]
        self.branches["main"] = self.branches[pull["head"]] if text is None else text
        pull.update(state="closed", merged_at="2026-12-28T12:00:00Z")

    def close(self, number: int):
        self.pulls[number - 1]["state"] = "closed"

    def answer(self, method: str, path: str, query: dict, body: dict) -> tuple[int, dict]:
        sha = lambda text: hashlib.sha1(text.encode()).hexdigest()
        if (method, path.split("/")[1] if path else "") in self.refuse:
            return 422, {"message": "Validation Failed"}
        if (method, path) == ("GET", ""):
            return 200, {"default_branch": "main"}
        if path == "/contents/prompt.md":
            branch = (query.get("ref") or [body.get("branch")])[0]
            if branch not in self.branches:
                return 404, {"message": "Not Found"}
            text = self.branches[branch]
            if method == "GET":
                return 200, {"encoding": "base64", "content": base64.encodebytes(text.encode()).decode(), "sha": sha(text)}
            if body["sha"] != sha(text):
                return 409, {"message": "prompt.md does not match"}
            self.branches[branch] = base64.b64decode(body["content"]).decode()
            self.commits.append(body["message"])
            return 200, {"commit": {"sha": sha(self.branches[branch])}}
        if (method, path) == ("GET", "/git/ref/heads/main"):
            return 200, {"object": {"sha": sha(self.branches["main"])}}
        if (method, path) == ("POST", "/git/refs"):
            self.branches[body["ref"].removeprefix("refs/heads/")] = self.branches["main"]
            return 201, {}
        if method == "DELETE" and path.startswith("/git/refs/heads/"):
            del self.branches[path.removeprefix("/git/refs/heads/")]
            return 204, {}
        if (method, path) == ("POST", "/pulls"):
            number = len(self.pulls) + 1
            self.pulls.append({"number": number, "state": "open", "merged_at": None, **body,
                               "html_url": f"https://github.com/company/sales-bot/pull/{number}"})
            return 201, self.pulls[-1]
        if path.startswith("/pulls/") and method in ("GET", "PATCH"):
            pull = self.pulls[int(path.removeprefix("/pulls/")) - 1]
            pull.update(body)
            return 200, pull
        return 404, {"message": "Not Found"}


@contextmanager
def serve(repository: Repository):
    class Handler(BaseHTTPRequestHandler):
        def handle_any(self):
            url = urlsplit(self.path)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                code, answer = 401, {"message": "Bad credentials"}
            else:
                code, answer = repository.answer(self.command, unquote(url.path).removeprefix("/repos/company/sales-bot"), parse_qs(url.query), body)
            data = b"" if code == 204 else json.dumps(answer).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
