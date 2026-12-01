"""The headless backend (ANKI_BACKEND=ankiweb) on a real temp collection: server tools run unchanged on top of it.
AnkiWeb is never contacted: headless._sync is replaced by a recorder."""

import time

import pytest

pytest.importorskip("anki")

from anki.collection import Collection  # noqa: E402

from anki_mcp import headless  # noqa: E402
from anki_mcp.client import AnkiError  # noqa: E402
from anki_mcp.server import NoteInput, add_notes, create_deck, describe_deck, list_decks, search_notes, sync  # noqa: E402


@pytest.fixture
def col(monkeypatch, tmp_path):
    for var, name in [("ANKI_MCP_PROFILES", "profiles.json"), ("ANKI_MCP_QUEUE", "queue.json"),
                      ("ANKI_MCP_HEADLESS_DIR", "headless"), ("ANKI_MCP_ANKIWEB_AUTH", "ankiweb.json")]:
        monkeypatch.setenv(var, str(tmp_path / name))
    monkeypatch.setenv("ANKI_BACKEND", "ankiweb")
    (tmp_path / "headless").mkdir()
    seed = Collection(str(tmp_path / "headless" / "collection.anki2"))
    n = seed.new_note(seed.models.by_name("Basic"))
    n["Front"], n["Back"] = "hola", "hello"
    seed.add_note(n, seed.decks.id("Spanish"))
    seed.close()

    syncs = []

    def fake_sync(strict=False):
        syncs.append(strict)
        headless._last_sync = time.monotonic()
        return "synced"

    monkeypatch.setattr(headless, "_sync", fake_sync)
    for attr in ("_col", "_auth", "_last_sync", "_full_sync"):
        monkeypatch.setattr(headless, attr, None)
    yield syncs
    headless._close()


def test_reads_run_on_the_local_copy_and_sync_first(col):
    assert {d["deck"]: d["own_cards"] for d in list_decks()}["Spanish"] == 1
    assert [n["fields"]["Front"] for n in search_notes('"deck:Spanish"')["notes"]] == ["hola"]
    assert describe_deck("Spanish")["note_types"][0]["note_type"] == "Basic"
    assert col == [False]  # one automatic sync before the first read, then the copy counts as fresh


def test_add_notes_checks_duplicates_adds_and_syncs_after(col):
    notes = [NoteInput(deck="Spanish", note_type="Basic", fields={"Front": "hola", "Back": "again"}),
             NoteInput(deck="Spanish", note_type="Basic", fields={"Front": "adiós", "Back": "bye"})]
    out = add_notes(notes)
    assert [r["status"] for r in out["results"]] == ["error", "added"]
    assert "duplicate" in out["results"][0]["error"]
    assert [n["fields"]["Front"] for n in search_notes("adiós")["notes"]] == ["adiós"]
    assert col.count(False) >= 2  # a sync after the write
    assert (headless.data_dir() / "backups").is_dir()


def test_writes_stop_while_ankiweb_wants_a_full_sync(col):
    list_decks()
    headless._full_sync = "both sides changed the note types"
    with pytest.raises(AnkiError, match="full sync"):
        create_deck("French")
    assert "French" not in [d["deck"] for d in list_decks()]


def test_sync_tool_syncs_strictly_and_unsupported_actions_say_so(col):
    assert sync()["synced"] is True
    assert col == [True]
    with pytest.raises(AnkiError, match="isn't supported with ANKI_BACKEND=ankiweb"):
        headless.invoke("deleteNotes", notes=[1])
