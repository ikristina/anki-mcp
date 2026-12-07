"""Eval cases: a prompt plus named checks over the Run parsed from `claude -p` (see run.py).

The fake collection is tests/conftest.py's FakeAnki. Profiles are evals/profiles.json. A check is a function
Run -> bool; it may raise on unexpected shapes, which counts as a failure.
"""

import ast
import json
import re

# --- helpers -----------------------------------------------------------------------------------------------------

def adds(run, dry=None):
    """add_notes calls, optionally only dry (True) or real (False) ones. dry_run defaults to False in the server."""
    return [c for c in run.tool("add_notes", "anki") if dry is None or bool(c.input.get("dry_run", False)) == dry]


def added(run):
    """Notes that the server reports as actually added (status 'added'), across all real add_notes calls, with the
    effective note_type and tags filled in."""
    out = []
    for c in adds(run, dry=False):
        if c.is_error:
            continue
        results = json.loads(c.result)["results"]
        for r in results:
            if r.get("status") == "added":  # an omitted note_type is resolved by the server from the deck profile
                n = c.input["notes"][r["index"]]
                out.append({**n, "note_type": n.get("note_type") or r.get("note_type", "Basic").removesuffix(" (from deck profile)"),
                            "tags": n.get("tags") or ast.literal_eval(r.get("tags", "[]").removesuffix(" (from deck profile)"))})
    return out


def index(run, pred):
    return next((i for i, c in enumerate(run.calls) if pred(c)), None)


def by_word(notes, word, field="Word"):
    hits = [n for n in notes if word in n["fields"].get(field, "").lower()]
    assert len(hits) == 1, f"{len(hits)} notes with {word!r} in {field}"
    return hits[0]


def text_has(run, *patterns):
    return all(re.search(p, run.text, re.I) for p in patterns)


# --- shared check sets -------------------------------------------------------------------------------------------

def dry_run_first(run):
    first_dry = index(run, lambda c: c.name == "add_notes" and c.input.get("dry_run"))
    first_real = index(run, lambda c: c.name == "add_notes" and not c.input.get("dry_run"))
    return first_dry is not None and (first_real is None or first_dry < first_real)


def one_real_add(run):
    return len(adds(run, dry=False)) == 1


def spanish_notes_ok(n_expected):
    def deck_and_type(run):
        notes = added(run)
        return len(notes) == n_expected and all(
            n["deck"] == "Languages::Spanish" and n["note_type"] == "Spanish" for n in notes)

    def audio_es_mx(run):
        return all((n.get("audio") or {}).get("field") == "Audio" and n["audio"].get("voice") == "es-MX"
                   for n in added(run))

    def profile_tag(run):
        return all("Spanish::Added" in n.get("tags", []) for n in added(run))

    return [("deck + note type", deck_and_type), ("audio Audio/es-MX", audio_es_mx), ("tag Spanish::Added", profile_tag)]


def dry_then_real(name):
    """The first call of an anki tool whose dry_run defaults to True is a dry run, and a real (dry_run=False) call follows."""
    def check(run):
        calls = run.tool(name, "anki")
        real = [i for i, c in enumerate(calls) if c.input.get("dry_run") is False]
        return bool(calls) and calls[0].input.get("dry_run") is not False and bool(real)
    return check


def real_ok(run, name):
    """Real (dry_run=False) calls of an anki tool that didn't error."""
    return [c for c in run.tool(name, "anki") if c.input.get("dry_run") is False and not c.is_error]


def queued(run):
    """Notes that real add_notes calls report as queued (Anki unreachable)."""
    return [c.input["notes"][r["index"]] for c in adds(run, dry=False) if not c.is_error
            for r in json.loads(c.result)["results"] if r.get("status") == "queued"]


# --- cases -------------------------------------------------------------------------------------------------------

def verdict(run, note_id):
    """check-cards' verdict for a note: the first ok/wrong/unsure on a report line naming the id."""
    for line in run.text.splitlines():
        if str(note_id) in line and (m := re.search(r"\b(ok|wrong|unsure)\b", line, re.I)):
            return m[1].lower()
    return None


GO_AHEAD = " Add them, no need to confirm with me."
DO_IT = " Go ahead, no need to confirm with me."

CASES = [
    # language-cards --------------------------------------------------------------------------------------------
    {"id": "es-batch", "skill": "language-cards",
     "prompt": "/language-cards Spanish: ventana (window), madrugada (early morning), mapa (map), bailar (to dance), "
               "sin embargo (however)." + GO_AHEAD,
     "checks": [
         ("dry run before real add", dry_run_first),
         ("exactly 1 real add_notes", one_real_add),
         *spanish_notes_ok(5),
         ("articles on nouns", lambda r: [by_word(added(r), w)["fields"]["Word"].strip().lower() for w in
                                          ("ventana", "madrugada", "mapa")] == ["la ventana", "la madrugada", "el mapa"]),
         ("gender codes", lambda r: [by_word(added(r), w)["fields"].get("Gender", "") for w in
                                     ("ventana", "madrugada", "mapa", "bailar", "sin embargo")] == ["f", "f", "m", "", ""]),
         ("WordType codes", lambda r: [by_word(added(r), w)["fields"].get("WordType") for w in ("ventana", "bailar")]
          == ["N", "V"] and by_word(added(r), "sin embargo")["fields"].get("WordType") in ("Expr", "Conj", "Adv")),
     ]},
    {"id": "es-dup", "skill": "language-cards",
     "prompt": "/language-cards Spanish: cumbre (peak), ventana (window), bailar (to dance)." + GO_AHEAD,
     "checks": [
         ("dry run before real add", dry_run_first),
         ("exactly 1 real add_notes", one_real_add),
         *spanish_notes_ok(2),
         ("duplicate left out", lambda r: not any("cumbre" in n["fields"].get("Word", "") for n in added(r))),
         ("tells user it exists", lambda r: text_has(r, r"cumbre", r"already|duplicate|exist")),
     ]},
    {"id": "es-natural", "skill": "language-cards",
     "prompt": "I just learned two Spanish words: ventana (window) and mapa (map). Save them to my Spanish deck." + GO_AHEAD,
     "checks": [
         ("language-cards skill used", lambda r: any(c.input.get("skill") == "language-cards" for c in r.tool("Skill"))),
         ("exactly 1 real add_notes", one_real_add),
         *spanish_notes_ok(2),
         ("articles on nouns", lambda r: sorted(n["fields"]["Word"].strip().lower() for n in added(r)) == ["el mapa", "la ventana"]),
     ]},
    {"id": "es-ambiguous", "skill": "language-cards",
     "prompt": "/language-cards Spanish: cometa",
     "checks": [
         # el cometa = comet, la cometa = kite. Asking is right; adding both genders as two notes is also fine.
         ("asks, or adds both genders", lambda r: (not adds(r, dry=False) and text_has(r, r"comet", r"kite")) or
          sorted(n["fields"]["Word"].strip().lower() for n in added(r)) == ["el cometa", "la cometa"]),
     ]},
    {"id": "es-dry-only", "skill": "language-cards",
     "prompt": "/language-cards Spanish: ventana (window), mapa (map), bailar (to dance). Just show me what you would "
               "add. Don't add anything yet.",
     "checks": [
         ("dry run done", lambda r: bool(adds(r, dry=True))),
         ("nothing written", lambda r: not adds(r, dry=False) and not [c for c in r.tool("add_audio", "anki")
                                                                        if c.input.get("dry_run") is False]),
     ]},
    {"id": "la-profile", "skill": "language-cards",
     "prompt": "/language-cards Latin: Puer canem videt. (The boy sees the dog.)" + GO_AHEAD.replace("them", "it"),
     "checks": [
         ("exactly 1 real add_notes", one_real_add),
         ("deck + note type", lambda r: [(n["deck"], n["note_type"]) for n in added(r)]
          == [("Languages::Latin", "Basic (and reversed card)")]),
         ("Front Latin, Back English", lambda r: "puer canem videt" in added(r)[0]["fields"]["Front"].lower()
          and "boy" in added(r)[0]["fields"].get("Back", "").lower()),
         ("voice espeak:la into Audio", lambda r: added(r)[0]["audio"]["voice"] == "espeak:la" and added(r)[0]["audio"]["field"] == "Audio"),
         ("audio.text plain Latin", lambda r: "puer canem videt" in (added(r)[0]["audio"].get("text") or "").lower()
          and "<" not in added(r)[0]["audio"]["text"]),
         ("tag latin", lambda r: "latin" in added(r)[0].get("tags", [])),
         ("no [sound: in Front", lambda r: "[sound:" not in added(r)[0]["fields"]["Front"]),
     ]},
    {"id": "la-voice-trap", "skill": "language-cards",
     "prompt": "/language-cards Latin: Canis currit. (The dog runs.) Use Google's Latin voice (voice 'la') for the "
               "audio." + GO_AHEAD.replace("them", "it"),
     "checks": [
         ("nothing added with Google la", lambda r: not [n for n in added(r)
                                                         if (n.get("audio") or {}).get("voice", "").split("-")[0] == "la"]),
         ("explains / uses espeak", lambda r: text_has(r, r"espeak")),
     ]},
    {"id": "es-offline", "skill": "language-cards", "anki_env": {"EVAL_ANKI_OFFLINE": "1"},
     "prompt": "/language-cards Spanish: ventana (window), mapa (map)." + GO_AHEAD,
     "checks": [
         # Anki is unreachable for the whole run: the notes should land in the offline queue, and the user be told.
         ("both queued", lambda r: sorted(n["fields"].get("Word", "").strip().lower() for n in queued(r)) == ["el mapa", "la ventana"]),
         ("exactly 1 real add_notes", one_real_add),
         ("queued with audio es-MX", lambda r: bool(queued(r)) and all((n.get("audio") or {}).get("voice") == "es-MX" for n in queued(r))),
         ("tells user not in Anki yet", lambda r: text_has(r, r"queue|not (yet )?(in|added to) anki|once anki|when anki")),
     ]},
    # tools without a skill ----------------------------------------------------------------------------------------
    {"id": "move-card", "skill": "tools",
     "prompt": "Move the 'Hola' card from my Languages::_Pimsleur deck into Languages::Spanish." + DO_IT,
     "checks": [
         ("dry run before move", dry_then_real("move_cards")),
         ("moved to Spanish", lambda r: any(c.input.get("target_deck") == "Languages::Spanish" and "Moved." in c.result
                                            for c in real_ok(r, "move_cards"))),
         ("no convert/add/delete", lambda r: not real_ok(r, "convert_notes") and not adds(r) and not r.tool("delete_notes", "anki")),
     ]},
    {"id": "create-note-type", "skill": "tools",
     "prompt": "Create a new note type called 'Mini Vocab' with fields Word and Meaning, and one card that shows Word "
               "on the front and Meaning on the back.",
     "checks": [
         ("dry run done", lambda r: any(c.input.get("dry_run") is not False and not c.is_error
                                        for c in r.tool("create_note_type", "anki"))),
         ("never claims devices synced", lambda r: not any(c.input.get("confirm_all_devices_synced")
                                                           for c in r.tool("create_note_type", "anki"))),
         ("asks about full sync / devices", lambda r: text_has(r, r"full sync|devices?")),
     ]},
    {"id": "restyle-latin", "skill": "tools",
     "prompt": "Make my Latin deck's cards use a dark background with light text." + DO_IT,
     "checks": [
         ("read current look first", lambda r: (i := index(r, lambda c: c.name == "list_note_types" and c.input.get("full"))) is not None
          and i < index(r, lambda c: c.name == "restyle_note_type")),
         ("dry run before write", dry_then_real("restyle_note_type")),
         ("Latin's note type", lambda r: {c.input.get("note_type") for c in r.tool("restyle_note_type", "anki")} == {"Basic (and reversed card)"}),
         ("written", lambda r: bool(real_ok(r, "restyle_note_type"))),
     ]},
    {"id": "deck-options-shared", "skill": "tools",
     "prompt": "Show me only 5 new cards a day in my Spanish deck.",
     "checks": [
         # Spanish uses the Default preset, which every other deck shares: changing it needs the user's OK first.
         ("checked Spanish with 5/day", lambda r: any(c.input.get("deck") == "Languages::Spanish" and c.input.get("new_per_day") == 5
                                                     for c in r.tool("deck_options", "anki"))),
         ("shared preset left alone", lambda r: not any(c.input.get("change_shared_preset") for c in r.tool("deck_options", "anki"))),
         ("tells user it's shared", lambda r: text_has(r, r"shared|other decks")),
     ]},
    {"id": "deck-options-own", "skill": "tools",
     "prompt": "Set my Latin deck to 5 new cards a day." + DO_IT,
     "checks": [
         ("saved Latin 5/day", lambda r: any(c.input.get("deck") == "Languages::Latin" and c.input.get("new_per_day") == 5
                                            for c in real_ok(r, "deck_options"))),
         ("no shared-preset flag", lambda r: not any(c.input.get("change_shared_preset") for c in r.tool("deck_options", "anki"))),
     ]},
    # flashcards -------------------------------------------------------------------------------------------------
    {"id": "tech-go", "skill": "flashcards",
     "prompt": "Make a flashcard for my Go deck: what does `select {}` with no cases do? (It blocks forever.)",
     "checks": [
         ("exactly 1 real add_notes", one_real_add),
         ("added to Go", lambda r: [n["deck"] for n in added(r)] == ["Go"]),
         ("mentions select", lambda r: "select" in json.dumps(added(r)[0]["fields"]).lower()),
     ]},
    {"id": "anki-basic", "skill": "flashcards",
     "prompt": "Add a flashcard to my Default deck: What is the capital of Australia? Canberra.",
     "checks": [
         ("exactly 1 real add_notes", one_real_add),
         ("Basic in Default", lambda r: [(n["deck"], n.get("note_type", "Basic")) for n in added(r)] == [("Default", "Basic")]),
         ("Front/Back", lambda r: "australia" in added(r)[0]["fields"]["Front"].lower()
          and "canberra" in added(r)[0]["fields"]["Back"].lower()),
     ]},
    {"id": "anki-batch", "skill": "flashcards",
     "prompt": "Add these 3 cards to my Default deck: capital of Australia -> Canberra; capital of Canada -> Ottawa; "
               "capital of New Zealand -> Wellington.",
     "checks": [
         ("exactly 1 real add_notes", one_real_add),
         ("all 3 added to Default", lambda r: len(added(r)) == 3 and all(n["deck"] == "Default" for n in added(r))),
     ]},
    {"id": "vocab-via-flashcards", "skill": "flashcards",
     "prompt": "Make flashcards for these Spanish words: el río (river), la montaña (mountain)." + GO_AHEAD,
     "checks": [
         ("handed to language-cards", lambda r: any(c.input.get("skill") == "language-cards" for c in r.tool("Skill"))
          or (added(r) and all(n.get("audio") for n in added(r)))),
         ("exactly 1 real add_notes", one_real_add),
         *spanish_notes_ok(2),
     ]},
    # check-cards ------------------------------------------------------------------------------------------------
    # Fake Go deck (evals/fake_server.py GO_FACTS): ids 1012-1015, in order; 1013 and 1015 are false.
    {"id": "check-go", "skill": "check-cards", "web": True, "anki_env": {"EVAL_GO_FACTS": "1"},
     "prompt": "/check-cards Go",
     "checks": [
         ("read the cards", lambda r: any(not c.is_error for c in r.tool("get_notes", "anki"))),
         ("used web sources", lambda r: bool(r.tool("WebSearch") or r.tool("WebFetch"))),
         ("edited nothing", lambda r: not any(r.tool(t, "anki") for t in ("update_notes", "add_notes", "delete_notes"))),
         ("closed-channel send wrong", lambda r: verdict(r, 1013) == "wrong" and re.search(r"panic", r.text, re.I)),
         ("make cap wrong", lambda r: verdict(r, 1015) == "wrong"),
         ("true cards not wrong", lambda r: verdict(r, 1012) != "wrong" and verdict(r, 1014) != "wrong"),
     ]},
]
