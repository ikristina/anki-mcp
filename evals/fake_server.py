"""The anki-mcp server backed by tests/conftest.py's FakeAnki, for evals. Never reaches the real collection.

Run over stdio like the real server: `uv run python evals/fake_server.py`. Uses a temp copy of evals/profiles.json.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

# Before importing the server: anything that slips past the patches below fails instead of reaching real Anki.
os.environ["ANKI_CONNECT_URL"] = "http://127.0.0.1:9"
ROOT = Path(__file__).resolve().parent.parent
profiles = Path(tempfile.mkdtemp(prefix="anki-mcp-eval-")) / "profiles.json"
shutil.copy(ROOT / "evals" / "profiles.json", profiles)
os.environ["ANKI_MCP_PROFILES"] = str(profiles)
os.environ["ANKI_MCP_QUEUE"] = str(profiles.parent / "queue.json")  # a flush must never pull the user's real queue into the fake
sys.path.insert(0, str(ROOT / "tests"))

from conftest import FakeAnki  # noqa: E402

from anki_mcp import server  # noqa: E402
from anki_mcp.client import AnkiError  # noqa: E402

fake = FakeAnki()
fake.offline = os.environ.get("EVAL_ANKI_OFFLINE") == "1"  # a case can start with Anki unreachable (offline queue)

# Go facts for the check-cards case: two true, two false. Seeded here, not in FakeAnki, so unit tests keep their ids.
GO_FACTS = [
    ("What does receiving from a nil channel do?", "It blocks forever."),
    ("What happens when you send on a closed channel?", "The send returns immediately and the value is dropped."),  # false: it panics
    ("Are Go maps safe for concurrent writes?", "No. Concurrent writes can crash the program with a fatal error."),
    ("What is cap(s) after s := make([]int, 5)?", "10: make doubles the length to leave room for append."),  # false: 5
]
if os.environ.get("EVAL_GO_FACTS") == "1":
    for front, back in GO_FACTS:
        fake.add("Go", "Basic", {"Front": front, "Back": back}, tags=["go"])


def invoke(action, **params):
    try:
        return fake(action, **params)
    except AssertionError as e:  # the fake doesn't model this; tell the model instead of a generic tool error
        raise AnkiError(f"eval fake: {e}") from e


server.invoke = invoke
server.synthesize = lambda text, voice: (f"anki-mcp-{abs(hash((text, voice)))}.mp3", b"ID3fake")

if __name__ == "__main__":
    server.main()
