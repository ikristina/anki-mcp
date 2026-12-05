"""In-memory stand-in for AnkiConnect, so tests run anywhere (CI included) without Anki or network.

It implements only the actions the server uses, and a small subset of Anki search syntax. An unknown action or
search term raises, so a test fails loudly if the server starts relying on something the fake doesn't model.
"""

import fnmatch
import json
import re
import shlex
import unicodedata
import zipfile

import pytest

from anki_mcp import rag, server
from anki_mcp.client import AnkiError, AnkiUnreachable
from anki_mcp.tts import audio_stem


@pytest.fixture(autouse=True)
def _never_open_anki(monkeypatch):
    """Tests must never launch the real Anki app (client.invoke opens it when AnkiConnect is down)."""
    monkeypatch.setenv("ANKI_MCP_AUTOLAUNCH", "0")

MODELS = {
    "Basic": ["Front", "Back"],
    "Basic (and reversed card)": ["Front", "Back", "Audio"],
    "Spanish": ["Word", "Meaning", "WordType", "Gender", "Audio"],
    "Ex-Yanki - Basic": ["Front", "Back", "YankiNamespace"],
    "Cloze": ["Text", "Back Extra"],
}
TEMPLATES = {
    "Basic": {"Card 1": [["Front"], ["Back"]]},
    "Basic (and reversed card)": {"Card 1": [["Front", "Audio"], ["Back"]], "Card 2": [["Back"], ["Front", "Audio"]]},
    "Spanish": {"Read": [["Word", "Audio"], ["Meaning"]], "Speak": [["Meaning"], ["Word", "Audio"]]},
    "Ex-Yanki - Basic": {"Card 1": [["Front"], ["Back"]]},
    "Cloze": {"Cloze": [["Text"], ["Back Extra"]]},
}


class FakeAnki:
    def __init__(self):
        self.models = {k: list(v) for k, v in MODELS.items()}  # per instance: create_note_type adds to it
        self.templates = dict(TEMPLATES)
        self.html = {m: {c: {"Front": " ".join(f"{{{{{f}}}}}" for f in sides[0]),
                             "Back": "{{FrontSide}}<hr id=answer>" + " ".join(f"{{{{{f}}}}}" for f in sides[1])}
                         for c, sides in cards.items()} for m, cards in TEMPLATES.items()}
        self.css = {m: ".card { color: black; }" for m in MODELS}
        self.deck_conf = {"Languages::Latin": 2}  # every other deck uses preset 1 (Default)
        self.configs = {1: {"id": 1, "name": "Default", "dyn": False, "new": {"perDay": 20}, "rev": {"perDay": 200}},
                        2: {"id": 2, "name": "Latin", "dyn": False, "new": {"perDay": 10}, "rev": {"perDay": 100}}}
        self.created_model: dict | None = None
        self.decks = ["Default", "Go", "DDIA", "DDIA::04_Transactions", "Languages", "Languages::Spanish",
                      "Languages::Latin", "Languages::_Pimsleur"]
        self.notes: dict[int, dict] = {}
        self.media: dict[str, str] = {}
        self.calls: list[str] = []
        self.fail_convert_ids: set[int] = set()
        self.offline = False  # True: every call fails like a closed Anki (add_notes then queues)
        self.sync_error: str | None = None  # e.g. "Sync status 2 not one of [0, 1]", as real AnkiConnect words it
        self._next_id = 1000
        self._clock = 1_700_000_000  # note modified times: every add or field/tag change bumps it
        for word, meaning, wt, g in [("la cumbre", "peak", "N", "f"), ("el perro", "dog", "N", "m"),
                                     ("correr", "to run", "V", ""), ("rápido", "fast", "Adj", ""),
                                     ("la casa", "house", "N", "f"), ("de nada", "you're welcome", "Expr", "")]:
            self.add("Languages::Spanish", "Spanish",
                     {"Word": word, "Meaning": meaning, "WordType": wt, "Gender": g, "Audio": "[sound:hypertts-abc.mp3]"},
                     tags=["Spanish::Duolingo::01_Basics"])
        self.add("Languages::Latin", "Basic (and reversed card)",
                 {"Front": "Puella rosam amat.", "Back": "The girl loves the rose.", "Audio": "[sound:anki-mcp-x.m4a]"}, tags=["latin"])
        self.add("Languages::Latin", "Basic (and reversed card)", {"Front": "Socius", "Back": "Companion", "Audio": ""}, tags=["latin"])
        self.add("Languages::Latin", "Basic (and reversed card)", {"Front": "Marcum <b>excitamus</b>.", "Back": "We wake Marcus.", "Audio": ""}, tags=["latin"])
        self.add("Go", "Ex-Yanki - Basic", {"Front": "Channels?", "Back": "Pipes.", "YankiNamespace": "ns"}, lapses=5)
        self.add("DDIA::04_Transactions", "Ex-Yanki - Basic", {"Front": "Isolation?", "Back": "I in ACID", "YankiNamespace": "ns"}, lapses=2)
        self.add("Languages::_Pimsleur", "Basic", {"Front": "Hola", "Back": "Hi"})

    # --- helpers -------------------------------------------------------------------------------------------------
    def add(self, deck, model, fields, tags=(), lapses=0):
        nid = self._next_id
        self._next_id += 1
        values = {f: fields.get(f, "") for f in self.models[model]}
        self._clock += 1
        self.notes[nid] = {"deck": deck, "model": model, "fields": values, "tags": list(tags), "lapses": lapses, "mod": self._clock, "suspended": False}
        return nid

    def _info(self, nid):
        n = self.notes[nid]
        return {"noteId": nid, "modelName": n["model"], "tags": n["tags"], "cards": [nid * 10],
                "fields": {f: {"value": v, "order": i} for i, (f, v) in enumerate(n["fields"].items())}}

    def _matches(self, n, term):
        neg = term.startswith("-")
        term = term.lstrip("-")
        if term.startswith("deck:"):
            raw = term[5:]
            wildcard = raw.endswith("::*") and not raw.endswith("\\*")
            name = re.sub(r"\\(.)", r"\1", raw[:-3] if wildcard else raw)
            ok = n["deck"].startswith(name + "::") if wildcard else (n["deck"] == name or n["deck"].startswith(name + "::"))
        elif term.startswith("note:"):
            raw = term[5:]  # escaped names match exactly; unescaped '*' is a wildcard
            ok = n["model"] == re.sub(r"\\(.)", r"\1", raw) if "\\" in raw else fnmatch.fnmatchcase(n["model"], raw)
        elif term.startswith("tag:"):
            pat = term[4:].lower()
            ok = any(fnmatch.fnmatchcase(t.lower(), pat) or t.lower().startswith(pat + "::") for t in n["tags"])
        elif term.startswith("nc:"):  # Anki's accent-insensitive plain-text search
            fold = lambda s: "".join(ch for ch in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(ch) != "Mn")  # noqa: E731
            ok = any(fold(term[3:]) in fold(v) for v in n["fields"].values())
        elif ":" not in term:  # plain text: case-insensitive substring of any field, '*' as wildcard
            ok = any(fnmatch.fnmatchcase(v.lower(), f"*{term.lower()}*") for v in n["fields"].values())
        elif (field := term.split(":")[0].lower()) in {f.lower() for fs in self.models.values() for f in fs}:
            # 'Front:Hola': the whole field, case-insensitive, '*' as wildcard (an eval run used it with move_cards)
            pat = term.split(":", 1)[1].strip('"').lower()
            ok = any(k.lower() == field and fnmatch.fnmatchcase(v.lower(), pat) for k, v in n["fields"].items())
        elif term == "prop:lapses>0":
            ok = n["lapses"] > 0
        elif term == "is:suspended":
            ok = bool(n.get("suspended"))
        elif term == "is:new":
            ok = n["lapses"] == 0
        else:
            raise AssertionError(f"FakeAnki doesn't understand search term {term!r}")
        return ok != neg

    def _find(self, query):
        terms = shlex.split(query, posix=False)
        terms = [t.replace('"', "") for t in terms]
        return [nid for nid, n in self.notes.items() if all(self._matches(n, t) for t in terms)]

    def _check(self, note):
        if note["deckName"] not in self.decks:
            return "deck was not found"
        first = self.models[note["modelName"]][0]
        dup = any(n["deck"] == note["deckName"] and n["model"] == note["modelName"]  # Anki: same deck and note type
                  and n["fields"][first] == note["fields"].get(first) for n in self.notes.values())
        if dup and not note.get("options", {}).get("allowDuplicate"):
            return "cannot create note because it is a duplicate"
        return None

    # --- AnkiConnect actions -------------------------------------------------------------------------------------
    def __call__(self, action, **p):
        self.calls.append(action)
        if self.offline:
            raise AnkiUnreachable("Cannot reach AnkiConnect at http://127.0.0.1:8765 (Connection refused).")
        p.pop("timeout", None)  # client option, not an AnkiConnect param
        handler = getattr(self, "a_" + action, None)
        if handler is None:
            raise AssertionError(f"FakeAnki doesn't implement action {action!r}")
        return handler(**p)

    def a_version(self):
        return 6

    def a_deckNames(self):
        return list(self.decks)

    def a_deckNamesAndIds(self):
        return {d: i + 1 for i, d in enumerate(self.decks)}

    def a_getDeckStats(self, decks):
        ids = self.a_deckNamesAndIds()
        return {str(ids[d]): {"name": d.split("::")[-1], "new_count": 0, "learn_count": 0, "review_count": 0,
                              "total_in_deck": sum(n["deck"] == d for n in self.notes.values())} for d in decks}

    def a_findNotes(self, query):
        return self._find(query)

    def a_findCards(self, query):
        return [nid * 10 for nid in self._find(query)]

    def a_getDecks(self, cards):
        out: dict[str, list[int]] = {}
        for c in cards:
            out.setdefault(self.notes[c // 10]["deck"], []).append(c)
        return out

    def a_notesModTime(self, notes):
        return [{"noteId": nid, "mod": self.notes[nid]["mod"]} for nid in notes if nid in self.notes]

    def a_notesInfo(self, notes):
        return [self._info(nid) for nid in notes if nid in self.notes]

    def a_suspend(self, cards, suspend=True):
        for c in cards:
            self.notes[c // 10]["suspended"] = suspend
        return True

    def a_unsuspend(self, cards):
        return self.a_suspend(cards, False)

    def a_cardsToNotes(self, cards):
        return sorted({c // 10 for c in cards})

    def a_removeTags(self, notes, tags):
        for nid in notes:
            self.notes[nid]["tags"] = [t for t in self.notes[nid]["tags"] if t not in tags.split()]
        return None

    def a_changeDeck(self, cards, deck):
        for c in cards:  # like real Anki: the note's modified time is untouched, and a missing deck is created
            self.notes[c // 10]["deck"] = deck
        self.a_createDeck(deck) if deck not in self.decks else None
        return None

    def a_cardsInfo(self, cards):
        out = []
        for c in cards:
            n = self.notes[c // 10]
            out.append({"cardId": c, "note": c // 10, "deckName": n["deck"], "modelName": n["model"], "lapses": n["lapses"], "factor": 2500,
                        "interval": 3, "fields": self._info(c // 10)["fields"]})
        return out

    def a_modelNames(self):
        return list(self.models)

    def a_modelFieldNames(self, modelName):
        if modelName not in self.models:
            raise AnkiError(f"model was not found: {modelName}")
        return self.models[modelName]

    def a_modelTemplates(self, modelName):
        if modelName not in self.templates:
            raise AnkiError(f"model was not found: {modelName}")
        return {name: dict(sides) for name, sides in self.html[modelName].items()}

    def a_modelStyling(self, modelName):
        return {"css": self.css[modelName]}

    def a_updateModelTemplates(self, model):
        for name, sides in model["templates"].items():
            if name not in self.html[model["name"]]:
                raise AnkiError(f"template was not found: {name}")
            self.html[model["name"]][name].update(sides)
        return None

    def a_updateModelStyling(self, model):
        self.css[model["name"]] = model["css"]
        return None

    def a_getDeckConfig(self, deck):
        return json.loads(json.dumps(self.configs[self.deck_conf.get(deck, 1)])) if deck in self.decks else False

    def a_multi(self, actions):  # like AnkiConnect without a per-action version: bare results
        return [self(a["action"], **a.get("params", {})) for a in actions]

    def a_saveDeckConfig(self, config):
        self.configs[config["id"]] = config
        return True

    def a_updateNoteModel(self, note):
        """Like AnkiConnect: change the note type, set every field of the new type from `fields`, replace the tags."""
        n = self.notes[note["id"]]
        if note["modelName"] not in self.models:
            raise AnkiError(f"Model '{note['modelName']}' not found")
        if self.fail_convert_ids and note["id"] in self.fail_convert_ids:
            raise AnkiError("AnkiConnect error on 'updateNoteModel': Explicit conversion mappings are required.")
        n["model"] = note["modelName"]
        n["fields"] = {f: note["fields"].get(f, "") for f in self.models[n["model"]]}
        n["tags"] = list(note["tags"])
        self._clock += 1
        n["mod"] = self._clock
        return None

    def a_createModel(self, modelName, inOrderFields, cardTemplates, css=None, isCloze=False):
        if modelName in self.models:
            raise AnkiError("Model name already exists")
        self.models[modelName] = list(inOrderFields)
        self.templates[modelName] = {t["Name"]: [[], []] for t in cardTemplates}
        self.html[modelName] = {t["Name"]: {"Front": t["Front"], "Back": t["Back"]} for t in cardTemplates}
        self.css[modelName] = css or ""
        self.created_model = {"name": modelName, "fields": inOrderFields, "templates": cardTemplates, "css": css}
        return {"name": modelName}

    def a_modelFieldsOnTemplates(self, modelName):
        return self.templates[modelName]

    def a_canAddNotesWithErrorDetail(self, notes):
        return [{"canAdd": not (e := self._check(n)), **({"error": e} if e else {})} for n in notes]

    def a_addNotes(self, notes):
        ids = []
        for note in notes:
            fields = dict(note["fields"])
            for a in note.get("audio", []):
                self.media[a["filename"]] = a["data"]
                for f in a["fields"]:
                    fields[f] = fields.get(f, "") + f"[sound:{a['filename']}]"
            for pic in note.get("picture", []):  # like AnkiConnect: store the file, append an <img> to each field
                self.media[pic["filename"]] = pic["data"]
                for f in pic["fields"]:
                    fields[f] = fields.get(f, "") + f'<img src="{pic["filename"]}">'
            ids.append(None if self._check(note) else self.add(note["deckName"], note["modelName"], fields, note["tags"]))
        return ids

    def a_storeMediaFile(self, filename, data):
        self.media[filename] = data
        return filename

    def a_updateNoteFields(self, note):
        self.notes[note["id"]]["fields"].update(note["fields"])
        self._clock += 1
        self.notes[note["id"]]["mod"] = self._clock
        return None

    def a_addTags(self, notes, tags):
        for nid in notes:
            self.notes[nid]["tags"] += [t for t in tags.split() if t not in self.notes[nid]["tags"]]
        return None

    def a_deleteNotes(self, notes):
        for nid in notes:
            del self.notes[nid]
        return None

    def a_createDeck(self, deck):
        parts = deck.split("::")  # like Anki, creates missing parents too
        self.decks += [p for p in ("::".join(parts[:i]) for i in range(1, len(parts) + 1)) if p not in self.decks]
        return len(self.decks)

    def a_exportPackage(self, deck, path, includeSched=False):
        if deck not in self.decks:
            return False
        sounds = {s for nid in self._find(f'"deck:{deck}"') for v in self.notes[nid]["fields"].values()
                  for s in re.findall(r"\[sound:([^\]]+)\]", v)}
        self.exported = {"deck": deck, "path": path, "includeSched": includeSched}
        with zipfile.ZipFile(path, "w") as z:  # the real layout: collection, media map, media files named 0..n-1
            z.writestr("collection.anki21", b"fake")
            z.writestr("media", json.dumps({str(i): name for i, name in enumerate(sorted(sounds))}))
            for i, _ in enumerate(sorted(sounds)):
                z.writestr(str(i), b"ID3fake")
        return True

    def a_sync(self):
        if self.sync_error:
            raise AnkiError(f"AnkiConnect error on 'sync': {self.sync_error}")
        return None


@pytest.fixture
def anki(monkeypatch, tmp_path):
    fake = FakeAnki()
    # Never read or write the user's real ~/.config/anki-mcp/profiles.json.
    monkeypatch.setenv("ANKI_MCP_PROFILES", str(tmp_path / "profiles.json"))
    monkeypatch.setenv("ANKI_MCP_QUEUE", str(tmp_path / "queue.json"))
    monkeypatch.setenv("ANKI_MCP_HISTORY", str(tmp_path / "convert_history.jsonl"))
    monkeypatch.setenv("ANKI_MCP_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("ANKI_MCP_COLLECTION", str(tmp_path / "no-collection.anki2"))  # full_sync_pending -> None unless a test makes one
    monkeypatch.setattr(server, "invoke", fake)
    monkeypatch.setattr(rag, "invoke", fake)
    # Never reach the real Redis index or load the embedding model from a unit test: tests that need them patch these.
    def no_index():
        raise AnkiError("semantic index is not available in unit tests")

    monkeypatch.setattr(rag, "get_store", no_index)
    monkeypatch.setattr(rag, "get_embedder", no_index)
    # Deterministic, offline audio: no gTTS network calls, no eSpeak/afconvert binaries needed.
    monkeypatch.setattr(server, "synthesize", lambda text, voice: (f"{audio_stem(text, voice)}.mp3", b"ID3fake"))
    return fake
