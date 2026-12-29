"""State in a file. Claude Desktop keeps two server processes: one answers the model, the other the panel.
So the file is the shared truth, not a backup."""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path


def patiently(action):
    """Windows refuses while a neighbouring process has the file open: wait a fraction of a second and try again."""
    for _ in range(40):
        try:
            return action()
        except PermissionError:
            time.sleep(0.025)
    return action()


def panel_key(state: Path) -> str:
    """The panel key lies next to the state, one for all processes. Whoever comes first creates it."""
    path = state.with_suffix(".key")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(f".{os.getpid()}.tmp")
    part.write_text(secrets.token_urlsafe(24), "utf-8")
    try:
        os.link(part, path)  # unlike replace, doesn't overwrite a neighbour's key
    except FileExistsError:
        pass
    finally:
        part.unlink()
    return patiently(lambda: path.read_text("utf-8"))


class Store:
    def __init__(self, path: Path):
        self.path, self.seen = path, None

    def fresh(self) -> dict | None:
        """The state if another process changed it, otherwise None."""
        if not self.path.exists():
            return None
        text = patiently(lambda: self.path.read_text("utf-8"))
        if text == self.seen:
            return None
        self.seen = text
        return json.loads(text)

    def save(self, state: dict):
        self.seen = json.dumps(state, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(f".{os.getpid()}.tmp")
        part.write_text(self.seen, "utf-8")
        patiently(lambda: os.replace(part, self.path))  # an interrupted write doesn't damage the previous state
