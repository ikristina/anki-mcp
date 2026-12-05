"""The headless backend (ANKI_BACKEND=ankiweb) on a real temp collection: server tools run unchanged on top of it.
AnkiWeb is never contacted: headless._sync is replaced by a recorder."""

import time

import pytest

pytest.importorskip("anki")

from anki.collection import Collection  # noqa: E402

from anki_mcp import headless  # noqa: E402
from anki_mcp.client import AnkiError  # noqa: E402
from anki_mcp.server import (LookEdit, NoteInput, NoteUpdate, add_notes, create_deck, deck_options, delete_notes,  # noqa: E402
                             describe_deck, get_notes, list_decks, move_cards, restyle_note_type, search_notes,
                             suspend_cards, sync, update_notes)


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
    seed.db.execute("update col set ls = scm")  # as after ankiweb-setup's download: no full sync pending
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
    assert "similar_check" not in out and "within a few seconds" in out["sync"]  # no semantic index on this backend
    assert [n["fields"]["Front"] for n in search_notes("adiós")["notes"]] == ["adiós"]
    headless._flush()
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
        headless.invoke("createModel", modelName="X")


def _nid():
    return search_notes('"deck:Spanish"')["notes"][0]["note_id"]


def _scm():
    return headless._col.db.scalar("select scm from col")


def test_edits_write_locally_and_sync_once_after_the_burst(col, monkeypatch):
    monkeypatch.setattr(headless, "SYNC_DELAY", 0.05)
    nid, scm = _nid(), _scm()
    update_notes([NoteUpdate(note_id=nid, fields={"Back": "hello!"}, add_tags=["x"])], dry_run=False)
    assert get_notes([nid], raw=True)[0]["fields"]["Back"] == "hello!"
    assert col == [False]  # only the sync before the first call so far: the post-write one waits for the burst to end
    time.sleep(0.3)
    assert col == [False, False]
    assert _scm() == scm  # a normal sync: no schema change


def test_move_suspend_options_restyle_delete(col):
    list_decks()
    scm = _scm()
    create_deck("Archive")
    assert move_cards('"deck:Spanish"', "Archive", dry_run=False)["moved"] == 1
    assert suspend_cards('"deck:Archive"', dry_run=False)["changed"] == 1
    assert headless.invoke("findCards", query="is:suspended")
    assert deck_options("Archive", new_per_day=7, dry_run=False, change_shared_preset=True)["new_per_day"] == 7
    restyle_note_type("Basic", [LookEdit(new=".card { color: red; }")], dry_run=False)
    assert "red" in headless.invoke("modelStyling", modelName="Basic")["css"]
    assert _scm() == scm  # none of these need a full sync
    nid = search_notes('"deck:Archive"')["notes"][0]["note_id"]
    def newest():  # backup names have 1 s resolution, so a forced one may overwrite the last: compare times
        return max((f.stat().st_mtime_ns for f in (headless.data_dir() / "backups").glob("*.colpkg")), default=0)
    before = newest()
    time.sleep(0.01)
    delete_notes([nid], dry_run=False)
    assert newest() > before  # a fresh backup, despite Anki's 30-min limit
    assert not search_notes('"deck:Archive"')["notes"]


def test_store_media_keeps_the_name_it_was_given(col):
    import base64
    assert headless.invoke("storeMediaFile", filename="a.mp3", data=base64.b64encode(b"1").decode()) == "a.mp3"
    assert headless.invoke("storeMediaFile", filename="a.mp3", data=base64.b64encode(b"2").decode()) == "a.mp3"


def test_the_server_indexes_its_own_copy_and_add_notes_uses_it(col, monkeypatch):
    from test_rag import FakeEmbedder, MemoryStore

    from anki_mcp import rag

    store, emb = MemoryStore(), FakeEmbedder()
    assert rag.sync_index(store, emb)["indexed"] == 1  # notesModTime and notesInfo answered by the headless copy
    assert [it["deck"] for it in store.items.values()] == ["Spanish"]
    monkeypatch.setenv("ANKI_MCP_REDIS_URL", "redis://redis:6379")
    monkeypatch.setattr(rag, "get_store", lambda: store)
    monkeypatch.setattr(rag, "get_embedder", lambda: emb)
    out = add_notes([NoteInput(deck="Spanish", note_type="Basic", fields={"Front": "hola", "Back": "hello"})], dry_run=True,
                    allow_duplicates=True)
    assert "similar_check" not in out and emb.embedded[-1:] == ["hola | hello"]  # the semantic check ran
