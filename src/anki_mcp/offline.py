"""Offline queue: add_notes batches saved while AnkiConnect can't be reached, applied by the next add_notes that reaches it.

`$ANKI_MCP_QUEUE`, else `~/.config/anki-mcp/queue.json`: a list of {"queued_at", "allow_duplicates", "notes": [...]},
each note as add_notes received it. Checking against the collection and making audio both need Anki, so they run on flush.
"""

import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from anki_mcp.client import AnkiError


def path() -> Path:
    return Path(os.environ.get("ANKI_MCP_QUEUE") or Path.home() / ".config" / "anki-mcp" / "queue.json")


@contextmanager
def locked():
    """Exclusive across processes: the stdio and HTTP servers can run at once, and a lost write loses the user's notes."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def load() -> list[dict]:
    p = path()
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError as e:
        raise AnkiError(f"Offline queue {p} is invalid ({e}). Ask the user to fix or move it; add_notes is blocked until then.") from e


def save(batches: list[dict]) -> None:
    p = path()
    if not batches:
        p.unlink(missing_ok=True)
        return
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(batches, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(p)  # atomic: a crash never leaves a half-written file


def push(notes: list[dict], allow_duplicates: bool) -> int:
    """Append one batch; returns how many notes now wait in all."""
    with locked():
        batches = load()
        batches.append({"queued_at": datetime.now().isoformat(timespec="seconds"), "allow_duplicates": allow_duplicates, "notes": notes})
        save(batches)
        return sum(len(b["notes"]) for b in batches)
