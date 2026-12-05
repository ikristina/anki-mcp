"""Headless backend (Phase 6): the server's own copy of the collection, synced with AnkiWeb by the official `anki`
package, so no desktop Anki is needed. Selected by ANKI_BACKEND=ankiweb.

`invoke` answers AnkiConnect actions with AnkiConnect's result shapes, so server.py doesn't change. Not here:
creating or converting note types (both force a one-way full sync) and exports; those raise AnkiError.

Sync policy: sync before a read when the last sync is over READ_STALE old, before a write when over WRITE_STALE, and
SYNC_DELAY after the last write of a burst (and at exit). Anki merges edits per note by modification time, so syncing
close to an edit keeps a phone's edit from being lost. A full sync is never accepted: writes stop until the user runs
`anki-mcp ankiweb-download` (or resolves it in an official app). A backup (Anki's own, rate-limited and pruned by
Anki) is made before writes.
"""

import atexit
import base64
import getpass
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

from anki_mcp.client import AnkiError

log = logging.getLogger("anki_mcp.headless")

READ_STALE = 300
WRITE_STALE = 10
SYNC_DELAY = 3
WRITES = {"addNotes", "createDeck", "storeMediaFile", "updateNoteFields", "addTags", "removeTags", "deleteNotes",
          "changeDeck", "suspend", "unsuspend", "saveDeckConfig", "updateModelTemplates", "updateModelStyling"}
_lock = threading.RLock()
_col = None
_auth = None
_last_sync: float | None = None  # monotonic() counts from boot, so 0.0 could look recent
_full_sync: str | None = None  # why AnkiWeb wants a full sync, from the last sync attempt
_dirty = False  # written since the last successful sync
_timer: threading.Timer | None = None


def data_dir() -> Path:
    return Path(os.environ.get("ANKI_MCP_HEADLESS_DIR", "~/.local/share/anki-mcp")).expanduser()


def auth_file() -> Path:
    return Path(os.environ.get("ANKI_MCP_ANKIWEB_AUTH", "~/.config/anki-mcp/ankiweb.json")).expanduser()


def _collection_class():
    try:
        from anki.collection import Collection
    except ImportError as e:
        raise AnkiError("ANKI_BACKEND=ankiweb needs the headless extra: `uv sync --extra headless` (or pip install "
                        "'anki-mcp[headless]'), then restart the server.") from e
    return Collection


def _open():
    global _col
    if _col is None:
        path = data_dir() / "collection.anki2"
        if not path.exists():
            raise AnkiError(f"No headless collection at {path}. Ask the user to run `anki-mcp ankiweb-setup` in a "
                            "terminal once (it logs in to AnkiWeb and downloads the collection).")
        _col = _collection_class()(str(path))
        atexit.register(_close)
    return _col


def _load_auth():
    global _auth
    if _auth is None:
        from anki.sync_pb2 import SyncAuth

        try:
            saved = json.loads(auth_file().read_text())
        except FileNotFoundError as e:
            raise AnkiError("Not logged in to AnkiWeb. Ask the user to run `anki-mcp ankiweb-setup` in a terminal.") from e
        _auth = SyncAuth(hkey=saved["hkey"])
        if saved.get("endpoint"):  # an empty endpoint string is rejected ("Invalid sync server specified")
            _auth.endpoint = saved["endpoint"]
    return _auth


def _save_auth(hkey: str, endpoint: str):
    f = auth_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.touch(mode=0o600)
    f.chmod(0o600)
    f.write_text(json.dumps({"hkey": hkey, "endpoint": endpoint}))


def _sync(strict: bool = False) -> str:
    """Normal sync with AnkiWeb (media too, in the background). Never a full sync. Returns what happened.

    With strict=False (automatic syncs), failures are logged and the local copy is used; the next call retries."""
    global _last_sync, _full_sync, _dirty
    from anki.sync_pb2 import SyncCollectionResponse as R

    col, auth = _open(), _load_auth()
    try:
        out = col.sync_collection(auth, True)
    except Exception as e:  # network, expired key, AnkiWeb refusing
        if strict:
            raise AnkiError(f"AnkiWeb sync failed: {e}. If it says the login is invalid, ask the user to run "
                            "`anki-mcp ankiweb-setup` again.") from e
        log.warning("automatic sync failed, using the local copy: %s", e)
        return "failed"
    if out.new_endpoint:  # AnkiWeb assigns each account to a shard
        auth.endpoint = out.new_endpoint
        _save_auth(auth.hkey, out.new_endpoint)
    if out.server_message:
        log.warning("AnkiWeb says: %s", out.server_message)
    full = {R.FULL_SYNC: "both sides changed the note types", R.FULL_UPLOAD: "AnkiWeb has no collection",
            R.FULL_DOWNLOAD: "this copy is empty or reset"}.get(out.required)
    _full_sync = full
    if full:
        msg = (f"AnkiWeb needs a one-way full sync ({full}), which overwrites one side, so it was not done. Writes stay "
               "blocked. To keep AnkiWeb's version (the usual case), the user runs `anki-mcp ankiweb-download` in a terminal "
               "with this server stopped; it backs up this copy first and discards its unsynced changes.")
        if strict:
            raise AnkiError(msg)
        log.warning(msg)
        return "full sync needed"
    _last_sync, _dirty = time.monotonic(), False
    return "synced"


def _flush():
    with _lock:
        if _col is not None and _dirty:
            _sync()


def _close():
    global _col
    with _lock:
        if _timer:
            _timer.cancel()
        if _col is None:
            return
        if _dirty:
            _sync()
        deadline = time.monotonic() + 60
        while _col.media_sync_status().active and time.monotonic() < deadline:  # let audio finish uploading
            time.sleep(1)
        _col.close()
        _col = None


def invoke(action: str, **params):
    handler = _ACTIONS.get(action)
    if handler is None:
        raise AnkiError(f"'{action}' isn't supported with ANKI_BACKEND=ankiweb: creating or converting note types "
                        "(they force a one-way full sync) and exporting decks still need desktop Anki.")
    with _lock:
        col = _open()
        write = action in WRITES
        if action != "sync" and (_last_sync is None or time.monotonic() - _last_sync > (WRITE_STALE if write else READ_STALE)):
            _sync()
        if write:
            if _full_sync:
                raise AnkiError(f"Not written: AnkiWeb needs a one-way full sync ({_full_sync}). To keep AnkiWeb's "
                                "version, the user runs `anki-mcp ankiweb-download` in a terminal with this server stopped "
                                "(it backs up this copy first); then retry.")
            (backups := data_dir() / "backups").mkdir(exist_ok=True)
            # Anki's own rate limit (30 min) applies, except before a deletion: then a fresh, finished backup, so every
            # deletion can be restored (the user's decision, 2026-12-01)
            delete = action == "deleteNotes"
            col.create_backup(backup_folder=str(backups), force=delete, wait_for_completion=delete)
        try:
            result = handler(col, **params)
        except AnkiError:
            raise
        except Exception as e:  # anki's own errors: same wording as client.invoke, so server-side checks still match
            raise AnkiError(f"AnkiConnect error on '{action}': {e}") from e
        if write:
            _later()
        return result


def _later():
    """Sync SYNC_DELAY after the last write of a burst: one sync per update_notes batch, not one per note."""
    global _dirty, _timer
    _dirty = True
    if _timer:
        _timer.cancel()
    _timer = threading.Timer(SYNC_DELAY, _flush)
    _timer.daemon = True
    _timer.start()


# --- actions, in AnkiConnect's result shapes (tests/conftest.py FakeAnki is the contract) ---

def _model(col, name):
    m = col.models.by_name(name)
    if m is None:
        raise ValueError(f"model was not found: {name}")
    return m


def _deck_names(col):
    return [d.name for d in col.decks.all_names_and_ids()]


def _note_info(col, nid):
    from anki.errors import NotFoundError

    try:
        n = col.get_note(nid)
    except NotFoundError:
        return {}  # like AnkiConnect: callers drop entries without noteId
    names = col.models.field_names(n.note_type())
    return {"noteId": n.id, "modelName": n.note_type()["name"], "tags": n.tags, "mod": n.mod, "cards": list(n.card_ids()),
            "fields": {k: {"value": v, "order": i} for i, (k, v) in enumerate(zip(names, n.fields))}}


def _deck_stats(col, decks):
    wanted = {col.decks.id_for_name(d) for d in decks} - {None}
    out = {}

    def walk(node):
        if node.deck_id in wanted:
            out[str(node.deck_id)] = {"deck_id": node.deck_id, "name": node.name, "new_count": node.new_count,
                                      "learn_count": node.learn_count, "review_count": node.review_count,
                                      "total_in_deck": node.total_in_deck}
        for c in node.children:
            walk(c)

    walk(col.sched.deck_due_tree())
    return out


def _get_decks(col, cards):
    out: dict[str, list[int]] = {}
    for cid in cards:
        out.setdefault(col.decks.name(col.get_card(cid).did), []).append(cid)
    return out


def _cards_info(col, cards):
    out = []
    for cid in cards:
        c = col.get_card(cid)
        info = _note_info(col, c.nid)
        out.append({"cardId": c.id, "note": c.nid, "deckName": col.decks.name(c.did), "modelName": info["modelName"],
                    "lapses": c.lapses, "factor": c.factor, "interval": c.ivl, "fields": info["fields"]})
    return out


def _fields_on_templates(col, modelName):
    from anki_mcp.server import _FIELD_REF_RE

    m = _model(col, modelName)
    names = col.models.field_names(m)

    def refs(html):
        return list(dict.fromkeys(f for f in _FIELD_REF_RE.findall(html) if f in names))

    out = {}
    for t in m["tmpls"]:
        front = refs(t["qfmt"])
        out[t["name"]] = [front, [f for f in refs(t["afmt"]) if f not in front]]
    return out


def _build(col, p):
    """A new Note from an AnkiConnect note payload, or an AnkiConnect error string."""
    from anki.collection import SearchNode
    from anki.notes_pb2 import NoteFieldsCheckResponse as R

    did = col.decks.id_for_name(p["deckName"])
    if did is None:
        return None, None, "deck was not found: " + p["deckName"]
    m = col.models.by_name(p["modelName"])
    if m is None:
        return None, None, "model was not found: " + p["modelName"]
    note = col.new_note(m)
    for k, v in p["fields"].items():
        note[k] = v
    note.tags = list(p.get("tags", []))
    state = note.fields_check()
    if state == R.EMPTY:
        return None, None, "cannot create note because it is empty"
    if state == R.DUPLICATE and not p.get("options", {}).get("allowDuplicate"):
        # duplicateScope "deck": same note type and first field in this deck. ponytail: Anki's deck search includes
        # subdecks, AnkiConnect's deck scope doesn't; filter by card deck if that ever matters.
        q = col.build_search_string(SearchNode(dupe=SearchNode.Dupe(notetype_id=m["id"], first_field=note.fields[0])),
                                    SearchNode(deck=p["deckName"]))
        if col.find_notes(q):
            return None, None, "cannot create note because it is a duplicate"
    return note, did, None


def _can_add(col, notes):
    out = []
    for p in notes:
        err = _build(col, p)[2]
        out.append({"canAdd": not err, **({"error": err} if err else {})})
    return out


def _add_notes(col, notes):
    ids = []
    for p in notes:
        note, did, err = _build(col, p)
        if err:
            ids.append(None)
            continue
        for kind, tag in (("audio", "[sound:{}]"), ("picture", '<img src="{}">')):
            for media in p.get(kind, []):
                fn = col.media.write_data(media["filename"], base64.b64decode(media["data"]))
                for f in media["fields"]:
                    note[f] += tag.format(fn)
        col.add_note(note, did)
        ids.append(note.id)
    return ids


def _store_media(col, filename, data):
    col.media.trash_files([filename])  # like AnkiConnect's deleteExisting: keep the name the caller puts in [sound:]
    return col.media.write_data(filename, base64.b64decode(data))


def _update_fields(col, note):
    n = col.get_note(note["id"])
    for k, v in note["fields"].items():
        n[k] = v
    col.update_note(n)


def _deck_config(col, deck):
    did = col.decks.id_for_name(deck)
    if did is None:
        return False
    d = col.decks.get(did)
    return d if d.get("dyn") else col.decks.config_dict_for_deck_id(did)  # a filtered deck has no preset


def _multi(col, actions):
    if any(a["action"] in WRITES or a["action"] not in _ACTIONS for a in actions):
        raise ValueError("multi only runs supported read actions here")
    return [_ACTIONS[a["action"]](col, **a.get("params", {})) for a in actions]


def _update_templates(col, model):
    m = _model(col, model["name"])
    by_name = {t["name"]: t for t in m["tmpls"]}
    for name, sides in model["templates"].items():
        if name not in by_name:
            raise ValueError(f"template was not found: {name}")
        by_name[name]["qfmt"] = sides.get("Front", by_name[name]["qfmt"])
        by_name[name]["afmt"] = sides.get("Back", by_name[name]["afmt"])
    col.models.update_dict(m)


def _update_styling(col, model):
    m = _model(col, model["name"])
    m["css"] = model["css"]
    col.models.update_dict(m)


def _sync_action(col):
    _sync(strict=True)
    return None


_ACTIONS = {
    "version": lambda col: 6,
    "deckNames": _deck_names,
    "deckNamesAndIds": lambda col: {d.name: d.id for d in col.decks.all_names_and_ids()},
    "getDeckStats": _deck_stats,
    "getDecks": _get_decks,
    "findNotes": lambda col, query: list(col.find_notes(query)),
    "findCards": lambda col, query: list(col.find_cards(query)),
    "notesInfo": lambda col, notes: [_note_info(col, n) for n in notes],
    "notesModTime": lambda col, notes: [{"noteId": n, "mod": col.get_note(n).mod} for n in notes],
    "cardsInfo": _cards_info,
    "modelNames": lambda col: [m.name for m in col.models.all_names_and_ids()],
    "modelFieldNames": lambda col, modelName: col.models.field_names(_model(col, modelName)),
    "modelFieldsOnTemplates": _fields_on_templates,
    "modelStyling": lambda col, modelName: {"css": _model(col, modelName)["css"]},
    "modelTemplates": lambda col, modelName: {t["name"]: {"Front": t["qfmt"], "Back": t["afmt"]}
                                               for t in _model(col, modelName)["tmpls"]},
    "canAddNotesWithErrorDetail": _can_add,
    "addNotes": _add_notes,
    "createDeck": lambda col, deck: col.decks.id(deck, create=True),
    "sync": _sync_action,
    "storeMediaFile": _store_media,
    "updateNoteFields": lambda col, note: _update_fields(col, note),
    "addTags": lambda col, notes, tags: col.tags.bulk_add(notes, tags) and None,
    "removeTags": lambda col, notes, tags: col.tags.bulk_remove(notes, tags) and None,
    "deleteNotes": lambda col, notes: col.remove_notes(notes) and None,
    "changeDeck": lambda col, cards, deck: col.set_deck(cards, col.decks.id(deck, create=True)) and None,
    "cardsToNotes": lambda col, cards: sorted({col.get_card(c).nid for c in cards}),
    "suspend": lambda col, cards: bool(col.sched.suspend_cards(cards)) or True,
    "unsuspend": lambda col, cards: bool(col.sched.unsuspend_cards(cards)) or True,
    "getDeckConfig": _deck_config,
    "saveDeckConfig": lambda col, config: col.decks.update_config(config) or True,
    "multi": _multi,
    "updateModelTemplates": _update_templates,
    "updateModelStyling": _update_styling,
}


# --- `anki-mcp ankiweb-setup`: log in once and download the collection ---

def cli(args: list[str]):
    if args not in (["ankiweb-setup"], ["ankiweb-download"]):
        sys.exit("usage: anki-mcp ankiweb-setup | ankiweb-download")
    if args == ["ankiweb-download"]:
        return _download_cli()
    from anki.sync_pb2 import SyncCollectionResponse as R

    if not sys.stdin.isatty():
        sys.exit("Run `anki-mcp ankiweb-setup` in a terminal window: it asks for the AnkiWeb password.")
    Collection = _collection_class()
    path = data_dir() / "collection.anki2"
    path.parent.mkdir(parents=True, exist_ok=True)
    col = Collection(str(path))
    fresh = not col.find_notes("")  # an empty copy (new, or left by an interrupted setup) loses nothing to a download
    try:
        user = input("AnkiWeb email: ").strip()
        auth = col.sync_login(user, getpass.getpass("AnkiWeb password (not stored): "), None)
        _save_auth(auth.hkey, auth.endpoint)
        print(f"Logged in. Sync key saved to {auth_file()} (mode 600).")
        out = col.sync_collection(auth, False)
        if out.new_endpoint:
            auth.endpoint = out.new_endpoint
            _save_auth(auth.hkey, out.new_endpoint)
        if out.required == R.FULL_DOWNLOAD and fresh:
            print("Downloading the collection from AnkiWeb...")
            col.close_for_full_sync()
            col.full_upload_or_download(auth=auth, server_usn=out.server_media_usn, upload=False)
            col.reopen(after_full_sync=True)
        elif out.required in (R.FULL_SYNC, R.FULL_UPLOAD, R.FULL_DOWNLOAD):
            sys.exit(f"AnkiWeb asks for a one-way full sync ({R.ChangesRequired.Name(out.required)}). Nothing was "
                     f"changed. To start over from AnkiWeb, delete {data_dir()} and run this again.")
        print("Syncing media (audio, images); this can take a while the first time...")
        col.sync_media(auth)
        while col.media_sync_status().active:
            time.sleep(2)
        print(f"Done: {len(col.find_notes(''))} notes in {path}. Start the server with ANKI_BACKEND=ankiweb.")
    finally:
        col.close()


def _download_cli():
    """Replace this copy with AnkiWeb's (after a full-sync stop). Backs up first; unsynced local changes are lost."""
    path = data_dir() / "collection.anki2"
    if not path.exists():
        sys.exit("No headless collection yet: run `anki-mcp ankiweb-setup`.")
    col = _collection_class()(str(path))  # fails with "collection is locked"-style errors while the server runs
    try:
        auth = _load_auth()
        if not sys.stdin.isatty() or input(f"Replace {path} with AnkiWeb's collection? Changes made here and not "
                                        "synced are lost (a backup is made first). Type yes: ").strip() != "yes":
            sys.exit("Nothing changed (run it in a terminal and type yes).")
        (backups := data_dir() / "backups").mkdir(exist_ok=True)
        col.create_backup(backup_folder=str(backups), force=True, wait_for_completion=True)
        print(f"Backup in {backups}. Downloading...")
        col.close_for_full_sync()
        col.full_upload_or_download(auth=auth, server_usn=None, upload=False)
        col.reopen(after_full_sync=True)
        col.sync_media(auth)
        while col.media_sync_status().active:
            time.sleep(2)
        print(f"Done: {len(col.find_notes(''))} notes. Restart the server.")
    finally:
        col.close()
