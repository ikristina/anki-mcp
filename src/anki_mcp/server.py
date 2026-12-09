"""Anki MCP server: lets an agent browse decks, search notes, find weak cards, and add notes.

Design rules (see LEARNINGS.md):
- Results are compact and paginated: a collection can hold tens of thousands of notes.
- Errors say what went wrong AND what to do next, because the reader is a model.
- Writes support dry_run and tag everything they create, so they are easy to audit.
"""

import base64
import copy
import difflib
import hashlib
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from anki_mcp import offline, profiles, telemetry
from anki_mcp.client import AnkiError, AnkiUnreachable, invoke
from anki_mcp.profiles import DeckProfile
from anki_mcp.telemetry import log, notes_written
from anki_mcp.tts import audio_stem, synthesize, validate_voice

mcp = MCPServer(
    "anki",
    instructions="Access to the user's local Anki flashcard collection. Call list_decks first to learn exact deck "
    "names. Before adding notes to a deck, call get_deck_profile and follow the user's saved conventions. Search "
    "results are previews; use get_notes for full content. When creating several cards, send them in one add_notes "
    "call, and use dry_run=True first if unsure about deck or field names. A request for a new deck is a design job, "
    "not a one-step create: before create_deck, ask the user what the deck is for, what it covers, how big it should be, "
    "what each card shows and how it should look (with options, skipping what they already said), show mockups of the "
    "look, and add cards only after they pick. Then attach fitting pictures without asking: maps, flags, places, "
    "artworks or documents through image.url (Wikimedia Commons thumbnails work well), or a drawn diagram for technical "
    "cards. create_deck's description has the steps.",
    middleware=[telemetry.ToolMetrics()],
)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

PREVIEW_CHARS = 120
ADDED_TAG = "mcp-added"
_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_TAG_RE = re.compile(r"<(?:br|/?div|/?p|/?li)\b[^>]*>", re.IGNORECASE)


def _plain(value: str, limit: int | None = PREVIEW_CHARS) -> str:
    """Strip HTML so previews are readable and cheap in tokens; also the text sent to TTS.

    Block tags become line breaks; inline tags (<b>, <i>, <span>) vanish without adding spaces,
    so 'Marcum <b>excitamus</b>.' reads 'Marcum excitamus.' rather than 'Marcum excitamus .'.
    """
    text = html.unescape(_TAG_RE.sub("", _BLOCK_TAG_RE.sub("\n", value)))
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    if limit and len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


_CLOZE_RE = re.compile(r"\{\{c\d+::(.*?)\}\}", re.DOTALL)
_IPA_RE = re.compile(r"\(?\s*/[^/\n]+/\s*\)?")


def _cloze_text(value: str) -> str:
    """The words inside {{c1::...}} deletions, for TTS: hints ('::hint') and IPA ('/ˈvɪr.əl/', '(/skɔːrn/)') dropped.

    '{{c1::curtail}}ed' gives 'curtail'; several deletions are joined with ', ' (repeats spoken once).
    """
    words: list[str] = []
    for body in _CLOZE_RE.findall(value):
        word = _IPA_RE.sub(" ", _plain(body.split("::")[0], None)).strip()
        word = re.sub(r"\s+", " ", word)
        if word and word not in words:
            words.append(word)
    return ", ".join(words)


_ALT_RE = re.compile(r"<span\b[^>]*\b(?:class=\"[^\"]*\balt\b[^\"]*\"|part=\"alt\")[^>]*>.*?</span>", re.IGNORECASE | re.DOTALL)


def _speech_text(value: str, cloze_only: bool) -> str:
    """Text to voice: no [sound:] tags, and no alternative answers (<span class="alt">, used by Memrise-style templates)."""
    value = _ALT_RE.sub("", _SOUND_RE.sub("", value))
    return _cloze_text(value) if cloze_only else _plain(value, None)


def _fields(note: dict, limit: int | None) -> dict[str, str]:
    ordered = sorted(note["fields"].items(), key=lambda kv: kv[1]["order"])
    return {name: _plain(f["value"], limit) for name, f in ordered}


def _raw_fields(note: dict) -> dict[str, str]:
    ordered = sorted(note["fields"].items(), key=lambda kv: kv[1]["order"])
    return {name: f["value"] for name, f in ordered}


def _decks_for_notes(notes: list[dict]) -> dict[int, str]:
    """Map note id -> deck name (via each note's first card)."""
    first_card = {n["noteId"]: n["cards"][0] for n in notes if n.get("cards")}
    if not first_card:
        return {}
    card_to_deck = {c: deck for deck, cards in invoke("getDecks", cards=list(first_card.values())).items() for c in cards}
    return {nid: card_to_deck.get(cid, "?") for nid, cid in first_card.items()}


def _deck_term(deck: str, children: bool = False) -> str:
    """Anki search term for this deck (which includes its subdecks), or with children=True for only its subdecks.

    '_' and '*' are wildcards in Anki search, so the name is escaped.
    """
    escaped = re.sub(r'([\\"*_])', r"\\\1", deck)
    return f'"deck:{escaped}::*"' if children else f'"deck:{escaped}"'


def _similar_decks(deck: str, decks) -> list[str]:
    """Substring matches first ('Golang' -> 'Leetcode::golang'), then typo matches on the last segment ('Spansh' -> Spanish)."""
    low = deck.lower()
    hits = sorted(d for d in decks if low in d.lower() or d.lower() in low)
    leaf = {d.split("::")[-1].lower(): d for d in decks}
    hits += [leaf[m] for m in difflib.get_close_matches(low.split("::")[-1], leaf, n=5, cutoff=0.6)]
    hits += difflib.get_close_matches(deck, decks, n=5, cutoff=0.6)
    return list(dict.fromkeys(hits))[:5]


@mcp.tool(annotations=READ_ONLY)
def list_decks() -> list[dict]:
    """List all Anki decks with card counts (new / learning / due for review / own cards).

    Subdecks use '::' as the separator, e.g. 'DDIA::04_Transactions'. Counts include subdecks except 'own_cards'.
    """
    names = {str(i): n for n, i in invoke("deckNamesAndIds").items()}
    stats = invoke("getDeckStats", decks=list(names.values()))  # keyed by id; its "name" is only the leaf
    return sorted(
        (
            {
                "deck": names[deck_id],
                "new": s["new_count"],
                "learning": s["learn_count"],
                "due": s["review_count"],
                "own_cards": s["total_in_deck"],
            }
            for deck_id, s in stats.items()
        ),
        key=lambda d: d["deck"],
    )


@mcp.tool(annotations=READ_ONLY)
def search_notes(
    query: Annotated[
        str,
        Field(
            description="Anki search syntax. Examples: 'deck:Go', '\"deck:DDIA::04_Transactions\" isolation', "
            "'tag:leetcode', 'front:*heap*', 'added:7' (last 7 days), 'is:due'. Quote deck names containing spaces."
        ),
    ],
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict:
    """Search notes and return compact previews (HTML stripped, fields truncated).

    Returns total match count so you can paginate with offset. Use get_notes for full field content.
    """
    ids = invoke("findNotes", query=query)
    page = ids[offset : offset + limit]
    notes = invoke("notesInfo", notes=page) if page else []
    decks = _decks_for_notes(notes)
    return {
        "total": len(ids),
        "offset": offset,
        "returned": len(notes),
        "notes": [
            {
                "note_id": n["noteId"],
                "deck": decks.get(n["noteId"], "?"),
                "note_type": n["modelName"],
                "tags": n["tags"],
                "fields": _fields(n, PREVIEW_CHARS),
            }
            for n in notes
        ],
    }


@mcp.tool(annotations=READ_ONLY)
def get_notes(
    note_ids: Annotated[list[int], Field(min_length=1, max_length=50)],
    raw: Annotated[
        bool,
        Field(description="True: field values exactly as stored (HTML, [sound:] tags). Use before update_notes."),
    ] = False,
) -> list[dict]:
    """Get the full content of specific notes (HTML stripped, not truncated). Get ids from search_notes."""
    notes = [n for n in invoke("notesInfo", notes=note_ids) if n.get("noteId")]
    decks = _decks_for_notes(notes)
    return [
        {
            "note_id": n["noteId"],
            "deck": decks.get(n["noteId"], "?"),
            "note_type": n["modelName"],
            "tags": n["tags"],
            "fields": _raw_fields(n) if raw else _fields(n, None),
        }
        for n in notes
    ]


@mcp.tool(annotations=READ_ONLY)
def find_similar_notes(
    text: Annotated[
        str | None,
        Field(description="Words, a sentence or a question to look up by meaning (any language), e.g. 'consensus' or 'el gato'."),
    ] = None,
    note_id: Annotated[int | None, Field(description="Instead of text: find notes similar to this existing note (it is left out).")] = None,
    deck: Annotated[str | None, Field(description="Exact deck name (includes subdecks) to search in. Omit for the whole collection.")] = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 5,
) -> dict:
    """Find notes by meaning, not keywords: 'cards about consensus' finds Raft and Paxos cards, 'cat' finds 'el gato'.

    Use it before adding a card to catch near-duplicates that exact search misses ('cumbre' vs 'la cumbre', or the
    same question worded differently), and to find related cards. Results carry a similarity from 0 to 1 (about 0.8+
    is usually a near-duplicate, 0.5-0.7 related), and `index.indexed_at` says when the index was last refreshed:
    notes added since then are missing. Needs the optional semantic index; if it isn't set up the error says how.
    Matching is fuzzy, so for exact words use search_notes.
    """
    from anki_mcp import rag  # optional dependencies stay out of every other tool's way

    if (text is None) == (note_id is None):
        raise AnkiError("Give exactly one of `text` or `note_id`.")
    if note_id is not None:
        found = [n for n in invoke("notesInfo", notes=[note_id]) if n.get("noteId")]
        if not found:
            raise AnkiError(f"No note with id {note_id}. Get ids from search_notes.")
        text = rag.note_text(found[0])
        if not text:
            raise AnkiError(f"Note {note_id} has no text to compare (image-only?).")
    result = rag.find_similar(text, k=limit, deck=deck, exclude_id=note_id)
    for r in result["results"]:
        r["text"] = _plain(r["text"], PREVIEW_CHARS)
    return result


@mcp.tool(annotations=READ_ONLY)
def get_weak_cards(
    deck: Annotated[str | None, Field(description="Exact deck name (includes subdecks). Omit for all decks.")] = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 15,
) -> list[dict]:
    """Find the cards the user struggles with most: highest lapse count (times forgotten), then lowest ease.

    Good for 'quiz me on my weak spots' or deciding which topics need rewritten/extra cards.
    Suspended cards are excluded.
    """
    query = "prop:lapses>0 -is:suspended"
    if deck:
        query = f"{_deck_term(deck)} {query}"
    card_ids = invoke("findCards", query=query)[:3000]
    if not card_ids:
        return []
    cards = invoke("cardsInfo", cards=card_ids)
    cards.sort(key=lambda c: (-c["lapses"], c["factor"]))
    return [
        {
            "card_id": c["cardId"],
            "note_id": c["note"],
            "deck": c["deckName"],
            "lapses": c["lapses"],
            "ease": c["factor"] / 1000,
            "interval_days": c["interval"],
            "fields": _fields(c, PREVIEW_CHARS),
        }
        for c in cards[:limit]
    ]


_SOUND_RE = re.compile(r"\[sound:([^\]]+)\]")
_CATEGORICAL_MAX = 15  # a field with at most this many distinct short values is treated as a code list


def _audio_source(filename: str) -> str:
    """Guess which tool made an audio file from its name: hypertts-…, google-…, anki-mcp-…"""
    if filename.startswith("anki-mcp-"):
        return "anki-mcp"
    head = re.split(r"[-_]", filename, maxsplit=1)[0]
    return head if head != filename and head.isalpha() else "other"


def _field_stats(values: list[str]) -> dict:
    stats: dict = {"fill_rate": round(sum(bool(v.strip()) for v in values) / len(values), 2)}
    sounds = [s for v in values for s in _SOUND_RE.findall(v)]
    texts = [_plain(_SOUND_RE.sub("", v), None) for v in values]
    texts = [t for t in texts if t]
    if sounds:
        stats["audio"] = {
            "notes_with_audio": sum(bool(_SOUND_RE.search(v)) for v in values),
            "sources": dict(Counter(_audio_source(s) for s in sounds).most_common(3)),
            "shares_field_with_text": bool(texts),
        }
    if texts:
        stats["avg_chars"] = round(sum(map(len, texts)) / len(texts))
        counts = Counter(texts)
        if len(texts) >= 5 and len(counts) <= _CATEGORICAL_MAX and stats["avg_chars"] <= 15:
            stats["values"] = dict(counts.most_common())
        else:
            stats["example"] = texts[-1][:80]
    return stats


@mcp.tool(annotations=READ_ONLY)
def describe_deck(
    deck: Annotated[str, Field(description="Exact deck name from list_decks.")],
    sample_size: Annotated[int, Field(ge=20, le=2000, description="Most recent notes to analyze.")] = 500,
) -> dict:
    """Work out a deck's format from its existing notes, so new notes can match it. Call before adding notes to a
    deck you haven't described yet in this conversation.

    Reports, per note type: fields in order with fill rate, which field holds audio ([sound:...]) and which tool made it,
    the allowed values of short code fields (e.g. WordType, Gender), and which fields each card template shows on the
    front/back. Also: tag patterns, subdecks and a few recent sample notes.
    Only notes directly in this deck are analyzed, not subdecks.
    """
    decks = set(invoke("deckNames"))
    if deck not in decks:
        raise AnkiError(f"Deck '{deck}' does not exist. Similar: {_similar_decks(deck, decks) or 'none'}. Use list_decks.")
    subdecks = sorted(d for d in decks if d.startswith(deck + "::"))
    own_ids = invoke("findNotes", query=f"{_deck_term(deck)} -{_deck_term(deck, children=True)}")
    result: dict = {
        "deck": deck,
        "notes": len(own_ids),
        "subdecks": subdecks[:30],
    }
    if saved := profiles.load().get(deck):
        result["profile"] = saved.model_dump(exclude_defaults=True)
    if not own_ids:
        result["hint"] = "No notes directly in this deck. Describe one of its subdecks instead." if subdecks else "Empty deck. Use list_note_types to pick a note type."
        return result

    analyzed = sorted(own_ids)[-sample_size:]  # note ids are creation timestamps: keep the most recent
    notes = invoke("notesInfo", notes=analyzed)
    result["analyzed_notes"] = len(notes)

    by_type: dict[str, list[dict]] = {}
    for n in notes:
        by_type.setdefault(n["modelName"], []).append(n)
    result["note_types"] = []
    for name, group in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
        order = sorted(group[0]["fields"], key=lambda f: group[0]["fields"][f]["order"])
        templates = invoke("modelFieldsOnTemplates", modelName=name)
        result["note_types"].append(
            {
                "note_type": name,
                "notes": len(group),
                "fields": {f: _field_stats([n["fields"][f]["value"] for n in group]) for f in order},
                "templates": {t: {"front": sides[0], "back": sides[1]} for t, sides in templates.items()},
            }
        )

    tags = Counter(t for n in notes for t in n["tags"])
    patterns = Counter("::".join(t.split("::")[:-1]) + "::*" for t in tags.elements() if "::" in t)
    result["tags"] = {"most_common": dict(tags.most_common(8)), "hierarchies": dict(patterns.most_common(5))}
    result["samples"] = [{"note_type": n["modelName"], "fields": _fields(n, 80), "tags": n["tags"]} for n in notes[-3:]]
    return result


MAX_TEMPLATE_DETAIL = 5


@mcp.tool(annotations=READ_ONLY)
def list_note_types(
    name: Annotated[
        str | None,
        Field(description="Case-insensitive substring of the note type name, e.g. 'memrise'. Omit to list all."),
    ] = None,
    full: Annotated[bool, Field(description="Also return the CSS and each card template's HTML (only when at most 5 types match), e.g. before restyle_note_type.")] = False,
) -> list[dict]:
    """List the collection's note types (models) with their fields in order and how many notes use each.

    Use it to pick a note type for add_notes or set_deck_profile when a deck is empty or you need a type the deck
    doesn't use yet, e.g. one just imported with a shared deck. When at most 5 types match, each also shows which
    fields its card templates put on the front/back (full=True: the CSS and template HTML too). To see how a deck
    actually fills the fields, use describe_deck.
    """
    names = sorted(invoke("modelNames"), key=str.lower)
    if name:
        matches = [n for n in names if name.lower() in n.lower()]
        if not matches:
            close = difflib.get_close_matches(name, names, n=5, cutoff=0.5)
            raise AnkiError(f"No note type matches '{name}'. Similar: {close or 'none'}. Omit name to list all.")
        names = matches
    if full and len(names) > MAX_TEMPLATE_DETAIL:
        raise AnkiError(f"full=True needs at most {MAX_TEMPLATE_DETAIL} matching note types, {len(names)} match. Pass a more specific name.")
    result = []
    for n in names:
        escaped = re.sub(r'([\\"*_])', r"\\\1", n)
        entry = {"note_type": n, "fields": invoke("modelFieldNames", modelName=n),
                 "notes": len(invoke("findNotes", query=f'"note:{escaped}"'))}
        if len(names) <= MAX_TEMPLATE_DETAIL:
            templates = invoke("modelFieldsOnTemplates", modelName=n)
            entry["templates"] = {t: {"front": sides[0], "back": sides[1]} for t, sides in templates.items()}
        if full:
            entry["css"] = invoke("modelStyling", modelName=n)["css"]
            entry["template_html"] = {t: {"front": s["Front"], "back": s["Back"]} for t, s in invoke("modelTemplates", modelName=n).items()}
        result.append(entry)
    return result


# Keys models tend to invent, with what to use instead. Unknown keys used to be dropped silently (pydantic's default):
# an eval run passed audio.text_field (copied from the deck profile), which does nothing here.
_KEY_HINTS = {
    "text_field": "put the text to speak in 'text' (the plain text of the profile's text_field)",
    "notetype": "use 'note_type'", "model": "use 'note_type'", "modelName": "use 'note_type'",
    "deckName": "use 'deck'", "tag": "use 'tags' (a list)",
}


class _AgentInput(BaseModel):
    """Rejects unknown keys with a fix-it message instead of silently ignoring them."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _no_unknown_keys(cls, data):
        if isinstance(data, dict) and (unknown := [k for k in data if k not in cls.model_fields]):
            hints = "; ".join(f"'{k}': {_KEY_HINTS[k]}" for k in unknown if k in _KEY_HINTS)
            raise ValueError(f"Unknown key(s) {unknown} in {cls.__name__}. Allowed: {list(cls.model_fields)}."
                             + (f" {hints}." if hints else ""))
        return data


class NoteInput(_AgentInput):
    deck: str = Field(description="Exact existing deck name, e.g. 'Go' or 'DDIA::04_Transactions'.")
    fields: dict[str, str] = Field(
        description="Field name -> content. For note_type 'Basic' use {'Front': ..., 'Back': ...}; "
        "for 'Cloze' use {'Text': 'The {{c1::answer}} ...', 'Back Extra': ...}. "
        "Plain text newlines become line breaks; HTML is allowed."
    )
    note_type: str | None = Field(
        default=None,
        description="Anki note type (model) name. Omit it to use the deck profile's note_type (else 'Basic'). A value "
        "that differs from the deck profile's is still used, and the result carries a warning.",
    )
    tags: list[str] = Field(default_factory=list, description="Tags without spaces, e.g. ['leetcode', 'heap']. Omit them "
                            "to use the deck profile's tags; given tags replace the profile's.")
    audio: "AudioSpec | None" = Field(default=None, description="Generate pronunciation audio (free Google Translate voice).")
    image: "ImageSpec | None" = Field(default=None, description="Attach a picture to a field, from a file or an https URL, e.g. {'field': 'Image', 'url': 'https://upload.wikimedia.org/.../cat.jpg'}.")


class AudioSpec(_AgentInput):
    field: str = Field(description="Field that receives the [sound:...] tag, e.g. 'Audio' (Spanish) or 'Sound' (French).")
    voice: str = Field(
        description="Google voice as language[-REGION] ('es-MX', 'fr', 'de', 'pt-BR', 'no'), "
        "or an offline engine: 'espeak:<lang>' (e.g. 'espeak:la' for Latin), 'macos:<Voice>' (e.g. 'macos:Alice') "
        "or 'piper:<voice>' (a local neural voice, e.g. 'piper:la_LA-vox-medium') or 'edge:<voice>' (Microsoft neural, e.g. 'edge:es-MX-JorgeNeural'), or 'random:<voice>,<voice>' to pick one per note. Use the deck profile's voice."
    )
    text: str | None = Field(
        default=None,
        description="Plain text to speak. Default: the note type's first field. There is no 'text_field' key: when the "
        "deck profile's audio.text_field isn't the first field, pass that field's plain text here.",
    )


class ImageSpec(_AgentInput):
    field: str = Field(description="Field that receives the <img> tag, e.g. 'Image'.")
    path: str | None = Field(default=None, description="Absolute path of an image file on the machine running this server "
                             "(.png .jpg .jpeg .gif .webp, at most 10 MB). Give either path or url.")
    url: str | None = Field(default=None, description="https URL of a web image (PNG, JPEG, GIF or WebP, at most 10 MB). The "
                            "server downloads it and stores it in Anki's media, so it shows offline on every device. Use the "
                            "image file's own URL (e.g. upload.wikimedia.org/...), not the page around it, and only images "
                            "the user may reuse (public domain or openly licensed).")

    @model_validator(mode="after")
    def _one_source(self):
        if (self.path is None) == (self.url is None):
            raise ValueError("Give exactly one of 'path' (a file on the server) or 'url' (an https image URL).")
        return self


IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
MAX_IMAGE_BYTES = 10_000_000
IMAGE_TIMEOUT = 20
_IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"GIF87a", ".gif"), (b"GIF89a", ".gif"))


def _image_suffix(data: bytes) -> str | None:
    """The file type from the bytes themselves; a server's Content-Type header can lie (HTML error pages, octet-stream)."""
    for magic, suffix in _IMAGE_MAGIC:
        if data.startswith(magic):
            return suffix
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _check_public_https(url: str) -> None:
    """Refuse anything but https to a public address: the server must not become a way to reach the user's own network."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise AnkiError(f"Image URL {url!r} must start with https:// and name a host.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError as e:
        raise AnkiError(f"Can't resolve the host of image URL {url!r} ({e}). Check the URL.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise AnkiError(f"Image URL {url!r} points to a private or local address ({ip}); only public https images are fetched.")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public_https(newurl)  # every hop, not just the first URL
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url(url: str) -> bytes:
    """GET an image, at most MAX_IMAGE_BYTES (one byte more means too big). Tests replace this."""
    opener = urllib.request.build_opener(_CheckedRedirects)
    req = urllib.request.Request(url, headers={"User-Agent": "anki-mcp (+https://github.com/ikristina/anki-mcp)",
                                               "Accept": "image/*"})
    try:
        with opener.open(req, timeout=IMAGE_TIMEOUT) as resp:
            return resp.read(MAX_IMAGE_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise AnkiError(f"Image URL {url!r} answered HTTP {e.code}. Check the URL, or use another copy of the image.") from e
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise AnkiError(f"Couldn't download image {url!r}: {getattr(e, 'reason', e)}. Check the URL and that the server has internet.") from e


def _fetch_image(url: str) -> tuple[str, bytes]:
    _check_public_https(url)
    data = _open_url(url)
    if len(data) > MAX_IMAGE_BYTES:
        raise AnkiError(f"Image {url!r} is over 10 MB. Use a smaller version (e.g. a thumbnail URL).")
    if not (suffix := _image_suffix(data)):
        raise AnkiError(f"{url!r} didn't return a PNG, JPEG, GIF or WebP image (maybe a web page). Use the image file's own URL.")
    return f"anki-mcp-{hashlib.sha256(data).hexdigest()[:12]}{suffix}", data


def _read_image(spec: ImageSpec) -> tuple[str, bytes]:
    """Validate an image (local file or https URL) and name it by its content, so adding the same picture twice stores one file."""
    if spec.url is not None:
        return _fetch_image(spec.url.strip())
    p = Path(spec.path).expanduser()
    if not p.is_absolute() or p.suffix.lower() not in IMAGE_TYPES:
        raise AnkiError(f"Image {spec.path!r} must be an absolute path to a {'/'.join(sorted(IMAGE_TYPES))} file.")
    if not p.is_file():
        raise AnkiError(f"Image {spec.path!r} does not exist on the server. Check the path, or give a web image as url instead.")
    if (size := p.stat().st_size) > MAX_IMAGE_BYTES:
        raise AnkiError(f"Image {spec.path!r} is {size // 1_000_000} MB; the limit is 10 MB. Resize it first.")
    data = p.read_bytes()
    return f"anki-mcp-{hashlib.sha256(data).hexdigest()[:12]}{p.suffix.lower()}", data


NoteInput.model_rebuild()


def _to_html(value: str) -> str:
    if "\n" in value and not _TAG_RE.search(value):
        return value.replace("\n", "<br>")
    return value


def _attach_audio(addable, notes, field_cache, results):
    """Synthesize audio for notes that asked for it; AnkiConnect stores the file and fills the field.

    A note whose audio fails is reported as an error and not added, so no card is silently missing sound.
    """
    kept = []
    for i, payload in addable:
        spec = notes[i].audio
        if spec:
            text = spec.text or _speech_text(notes[i].fields[field_cache[notes[i].note_type][0]], False)
            try:
                filename, mp3 = synthesize(text, spec.voice)
            except AnkiError as e:
                results[i] = {"index": i, "status": "error", "error": str(e)}
                continue
            payload["audio"] = [{"data": base64.b64encode(mp3).decode(), "filename": filename, "fields": [spec.field]}]
        kept.append((i, payload))
    return kept


def _resolve_note_types(notes: list[NoteInput]) -> dict[int, dict]:
    """Fill omitted note types and tags from the deck profile (else Basic); flag note types that differ from it.

    An eval run left note_type out for the Spanish deck, validated against Basic, and needed two extra calls to recover.
    """
    saved = profiles.load()
    notices: dict[int, dict] = {}
    for i, note in enumerate(notes):
        want = saved[note.deck].note_type if note.deck in saved else None
        if note.note_type is None:
            note.note_type = want or "Basic"
            if want:
                notices[i] = {"note_type": f"{want} (from deck profile)"}
        elif want and note.note_type != want:
            notices[i] = {"warning": f"The deck profile for '{note.deck}' uses note type '{want}', not "
                                     f"'{note.note_type}'. Check that this is intended."}
        if not note.tags and note.deck in saved and saved[note.deck].tags:
            note.tags = list(saved[note.deck].tags)
            notices.setdefault(i, {})["tags"] = f"{note.tags} (from deck profile)"
    return notices


def _similar_warnings(addable, notes, field_cache) -> tuple[dict[int, list[dict]], str | None]:
    """Near-duplicates of each note about to be added: the same word apart from article/case/accents (needs only
    Anki), plus notes close in meaning from the semantic index when it's set up. Warns, never blocks.

    Returns ({note index: matches}, why the semantic part was skipped or None).
    """
    from anki_mcp import rag  # optional dependencies stay out of every other tool's way

    saved = profiles.load()
    scope = {i: notes[i].deck if (p := saved.get(notes[i].deck)) and p.similar_scope == "deck" else None for i, _ in addable}
    found: dict[int, list[dict]] = {}
    for i, _ in addable:
        first = notes[i].fields.get(field_cache[notes[i].note_type][0], "")
        if hits := rag.lexical_matches(invoke, first, deck=scope[i]):
            found[i] = hits
    if os.environ.get("ANKI_BACKEND") == "ankiweb" and not os.environ.get("ANKI_MCP_REDIS_URL"):  # no index on this server
        return {i: hits[:3] for i, hits in found.items()}, None
    skipped = None
    try:
        for i, _ in addable:
            fields = {name: {"order": k, "value": notes[i].fields.get(name, "")} for k, name in enumerate(field_cache[notes[i].note_type])}
            text = rag.note_text({"fields": fields})
            if not text:
                continue
            seen = {h["note_id"] for h in found.get(i, [])}
            for h in rag.find_similar(text, k=3, deck=scope[i])["results"]:
                if h["similarity"] >= rag.SIMILAR_THRESHOLD and h["note_id"] not in seen:
                    found.setdefault(i, []).append({"note_id": h["note_id"], "deck": h["deck"], "text": _plain(h["text"], PREVIEW_CHARS),
                                                    "match": f"similar meaning ({h['similarity']:.2f})"})
    except Exception as e:  # Redis down, model missing, no index: the lexical check above still ran
        skipped = f"semantic check skipped: {str(e).splitlines()[0][:150]}" if str(e) else "semantic check skipped"
        log.info("add_notes: %s", skipped)
    return {i: hits[:3] for i, hits in found.items()}, skipped


def _add_notes(notes: list[NoteInput], dry_run: bool, allow_duplicates: bool) -> dict:
    """add_notes without the offline queue: validate, then add what is valid."""
    decks = set(invoke("deckNames"))
    field_cache: dict[str, list[str]] = {}
    results: list[dict] = [{} for _ in notes]
    candidates: list[tuple[int, dict]] = []
    similar: dict[int, list[dict]] = {}
    similar_skipped: str | None = None
    images: dict[int, tuple[str, bytes]] = {}
    notices = _resolve_note_types(notes)

    for i, note in enumerate(notes):
        if note.deck not in decks:
            near = _similar_decks(note.deck, decks)
            results[i] = {"index": i, "status": "error", "error": f"Deck '{note.deck}' does not exist. Similar: {near or 'none'}. Use list_decks."}
            continue
        if note.note_type not in field_cache:
            try:
                field_cache[note.note_type] = invoke("modelFieldNames", modelName=note.note_type)
            except AnkiError:
                field_cache[note.note_type] = []
        expected = field_cache[note.note_type]
        if not expected:
            results[i] = {"index": i, "status": "error", "error": f"Note type '{note.note_type}' does not exist. Try 'Basic' or 'Cloze'."}
            continue
        unknown = set(note.fields) - set(expected)
        if unknown:
            results[i] = {"index": i, "status": "error", "error": f"Unknown fields {sorted(unknown)} for '{note.note_type}'. Valid fields: {expected}."}
            continue
        if note.audio:
            try:
                validate_voice(note.audio.voice)
            except AnkiError as e:
                results[i] = {"index": i, "status": "error", "error": str(e)}
                continue
        if note.audio and note.audio.field not in expected:
            results[i] = {"index": i, "status": "error", "error": f"Audio field '{note.audio.field}' not in '{note.note_type}'. Valid fields: {expected}."}
            continue
        if note.audio and not (note.audio.text or _plain(note.fields.get(expected[0], ""), None)):
            results[i] = {"index": i, "status": "error", "error": f"No text to speak: set audio.text or fill '{expected[0]}'."}
            continue
        if note.image:
            if note.image.field not in expected:
                results[i] = {"index": i, "status": "error", "error": f"Image field '{note.image.field}' not in '{note.note_type}'. Valid fields: {expected}."}
                continue
            try:
                images[i] = _read_image(note.image)
            except AnkiError as e:
                results[i] = {"index": i, "status": "error", "error": str(e)}
                continue
        candidates.append(
            (
                i,
                {
                    "deckName": note.deck,
                    "modelName": note.note_type,
                    "fields": {k: _to_html(v) for k, v in note.fields.items()},
                    "tags": sorted(set(note.tags) | {ADDED_TAG}),
                    "options": {"allowDuplicate": allow_duplicates, "duplicateScope": "deck"},
                },
            )
        )

    if candidates:
        checks = invoke("canAddNotesWithErrorDetail", notes=[p for _, p in candidates])
        addable = []
        for (i, payload), check in zip(candidates, checks):
            if check["canAdd"]:
                addable.append((i, payload))
            else:
                results[i] = {"index": i, "status": "error", "error": check.get("error", "cannot add")}

        similar, similar_skipped = ({}, None) if allow_duplicates or not addable else _similar_warnings(addable, notes, field_cache)
        if dry_run:
            for i, _ in addable:
                results[i] = {"index": i, "status": "valid"}
        elif addable := _attach_audio(addable, notes, field_cache, results):
            for i, payload in addable:  # AnkiConnect stores the file and appends <img src> to the field
                if i in images:
                    name, data = images[i]
                    payload["picture"] = [{"data": base64.b64encode(data).decode(), "filename": name, "fields": [notes[i].image.field]}]
            ids = invoke("addNotes", notes=[p for _, p in addable])
            for (i, _), nid in zip(addable, ids):
                results[i] = {"index": i, "status": "added", "note_id": nid} if nid else {"index": i, "status": "error", "error": "Anki rejected the note."}

    for i, extra in notices.items():
        results[i].update(extra)
    for i, hits in similar.items():
        results[i]["similar"] = hits
    summary = {s: sum(r["status"] == s for r in results) for s in ("added", "valid", "error")}
    if added := Counter(notes[i].deck for i, r in enumerate(results) if r["status"] == "added"):
        for deck, n in added.items():
            notes_written.add(n, {"operation": "add", "anki.deck": deck})
        log.info("added %d notes: %s", summary["added"], dict(added))
    out = {"dry_run": dry_run, "summary": summary, "results": results}
    if similar_skipped:
        out["similar_check"] = similar_skipped
    if summary["added"] and os.environ.get("ANKI_BACKEND") == "ankiweb":
        out["sync"] = "Syncs to AnkiWeb by itself within a few seconds; no need to call sync."
    return out


def _flush_queue() -> list[dict]:
    """Add the batches queued while Anki was unreachable. A batch leaves the queue once it has been tried, so a failure
    halfway keeps the rest; a note that fails is returned in full, so the user can fix and re-add it."""
    with offline.locked():
        batches = offline.load()
        done = []
        for k, b in enumerate(batches):
            try:
                r = _add_notes([NoteInput.model_validate(n) for n in b["notes"]], False, b["allow_duplicates"])
            except ValidationError as e:  # a server upgrade changed NoteInput: report the notes instead of blocking add_notes
                r = {"summary": {"added": 0, "valid": 0, "error": len(b["notes"])},
                     "results": [{"index": i, "status": "error", "error": f"Queued note no longer valid: {e.errors()[0]['msg']}"} for i in range(len(b["notes"]))]}
            for res in r["results"]:
                if res["status"] == "error":
                    res["note"] = b["notes"][res["index"]]
            done.append({"queued_at": b["queued_at"], "summary": r["summary"], "results": r["results"]})
            offline.save(batches[k + 1:])
        return done


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=False, open_world_hint=True))
def add_notes(
    notes: Annotated[list[NoteInput], Field(min_length=1, max_length=50)],
    dry_run: Annotated[bool, Field(description="Validate only; add nothing. Use to preview a batch.")] = False,
    allow_duplicates: bool = False,
) -> dict:
    """Add one or more notes. Every note gets tagged 'mcp-added' so the user can review them in Anki.

    Each note is validated first (deck exists, note type exists, field names match, not a duplicate
    of an existing first field in the same deck). Invalid notes are reported and skipped;
    valid ones are still added. Prefer one batched call over many single-note calls.
    Set `audio` on a note to generate pronunciation (needs internet; skipped in dry_run), `image` to attach a picture from a file or an https URL (downloaded into Anki's media).
    Unknown keys in a note or its audio (e.g. 'text_field', 'notetype') are rejected, not ignored.
    An omitted note_type comes from the deck profile (else 'Basic'); one that differs from the profile's gets a warning.
    Omitted tags come from the deck profile too.
    A note that Anki accepts can still carry `similar`: existing notes (any deck, or only the target deck when its
    profile has similar_scope='deck') with the same word apart from
    article, case or accents ('cumbre' vs 'la cumbre') or a similar meaning, per the semantic index when it is set up
    (`similar_check` says if that part was skipped). Warnings only, never a block: show them to the user, who
    decides. `allow_duplicates=True` skips this check.
    Offline queue: when Anki can't be reached (and dry_run is False), the notes are saved unchecked with status
    'queued' instead of failing. The next add_notes call that reaches Anki adds them first and reports them under
    `queue`; a queued note that fails then comes back in full in its result's `note`, so show it to the user.
    """
    if dry_run:
        try:
            return _add_notes(notes, True, allow_duplicates)
        except AnkiUnreachable as e:  # an eval run: the skill's dry run failed here, and the agent never reached the queue
            raise AnkiUnreachable(f"{e} A dry run needs Anki, so nothing was checked. To keep these notes anyway, call "
                                  "add_notes with dry_run=False: they wait in the offline queue, unchecked, and are "
                                  "added with audio the next time add_notes reaches Anki.") from e
    try:
        invoke("version")  # probe before writing anything: after a timed-out write, Anki may still apply it later
    except AnkiUnreachable as e:
        waiting = offline.push([n.model_dump(exclude_none=True) for n in notes], allow_duplicates)
        return {"dry_run": False, "summary": {"added": 0, "valid": 0, "error": 0, "queued": len(notes)},
                "results": [{"index": i, "status": "queued"} for i in range(len(notes))],
                "queued": f"{e} So these notes are NOT in Anki yet and were not checked: they wait in the offline queue "
                          f"({waiting} notes in all) and the next add_notes call that reaches Anki adds them, with audio. "
                          "Tell the user."}
    flushed = _flush_queue()
    out = _add_notes(notes, False, allow_duplicates)
    if flushed:
        out["queue"] = flushed
    return out


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=True))
def add_audio(
    query: Annotated[str, Field(description="Anki search for the notes to voice, e.g. '\"deck:Languages::Latin\"'.")],
    text_field: Annotated[str, Field(description="Field whose text is spoken, e.g. 'Front' (Latin) or 'Word' (Spanish/French).")],
    audio_field: Annotated[str, Field(description="Field that receives the [sound:...] tag, e.g. 'Audio' or 'Sound'.")],
    voice: Annotated[
        str,
        Field(
            description="Latin: 'espeak:la' (Google's 'la' is NOT Latin and is rejected). Spanish: 'es-MX'. French: 'fr'. "
            "Other: Google 'de', 'pt-BR', …, or offline 'espeak:<lang>' / 'macos:<Voice>' / 'piper:<voice>' / 'edge:<voice>'. "
            "Prefer the deck profile's voice."
        ),
    ],
    limit: Annotated[int, Field(ge=1, le=50, description="Max notes to voice in this call; call again for the rest.")] = 20,
    dry_run: Annotated[bool, Field(description="Default True: report what would change. Set False to write.")] = True,
    cloze_only: Annotated[
        bool,
        Field(
            description="Speak only the {{c1::...}} words of text_field, not the whole field. Drops cloze hints and "
            "IPA transcriptions ('/ˈvɪr.əl/', '(/skɔːrn/)'). Notes without a cloze are skipped. For Cloze decks."
        ),
    ] = False,
    texts: Annotated[
        dict[int, str] | None,
        Field(
            description="Note id -> exact text to speak instead of text_field, e.g. the macronized form "
            "{1234: 'cīvitātēs'} when the deck profile asks for it. Notes not listed speak text_field."
        ),
    ] = None,
    replace: Annotated[
        bool,
        Field(
            description="Replace existing [sound:] tags in audio_field (e.g. re-voicing a deck with a better voice). "
            "Notes already holding this exact voice + text are skipped, so re-running still converges. Only when the "
            "user asked to re-voice."
        ),
    ] = False,
) -> dict:
    """Add pronunciation audio to EXISTING notes that don't have it yet (use add_notes' `audio` option for new notes).

    Skips notes whose audio_field already holds a [sound:...] tag, so it is safe to re-run until 'remaining' is 0.
    replace=True re-voices them instead (old files stay in Anki's media folder until Tools → Check Media).
    Cloze notes: set cloze_only=True so only the hidden word is spoken (audio_field can be 'Back Extra').
    Only fills one field per note (no schema change, no full sync, review history untouched).
    Workflow: dry run → voice ~5 notes and let the user listen in Anki → continue in batches.
    """
    validate_voice(voice)
    texts = texts or {}
    ids = invoke("findNotes", query=query)
    notes = invoke("notesInfo", notes=ids) if ids else []
    counts = Counter()
    missing_fields: dict[str, list[str]] = {}
    todo: list[tuple[dict, str]] = []
    for n in notes:
        fields = n["fields"]
        if text_field not in fields or audio_field not in fields:
            counts[f"skipped_missing_field ({n['modelName']})"] += 1
            missing_fields.setdefault(n["modelName"], list(fields))
        elif not (text := texts.get(n["noteId"], "").strip() or _speech_text(fields[text_field]["value"], cloze_only)):
            counts["skipped_no_cloze" if cloze_only else "skipped_empty_text"] += 1
        elif _SOUND_RE.search(audio := fields[audio_field]["value"]) and (not replace or audio_stem(text, voice) in audio):
            counts["already_has_audio"] += 1
        else:
            if _SOUND_RE.search(fields[text_field]["value"]):
                counts["warning_text_field_also_has_sound"] += 1
            todo.append((n, text))

    batch = todo[:limit]
    result: dict = {"matched": len(notes), **counts, "eligible": len(todo), "dry_run": dry_run}
    if not notes:
        result["hint"] = "No notes match the query. Check the deck name with list_decks (quote names with spaces)."
        return result
    if missing_fields:
        result["available_fields"] = missing_fields
    if dry_run:
        result["would_voice"] = [{"note_id": n["noteId"], "text": t[:80], "replaces": _SOUND_RE.findall(n["fields"][audio_field]["value"])} for n, t in batch]
        result["remaining_after"] = len(todo) - len(batch)
        return result

    done, failed = [], []
    for n, text in batch:
        try:
            filename, data = synthesize(text, voice)
            invoke("storeMediaFile", filename=filename, data=base64.b64encode(data).decode())
            current = n["fields"][audio_field]["value"]
            current = _SOUND_RE.sub("", current).strip() if replace else current
            invoke("updateNoteFields", note={"id": n["noteId"], "fields": {audio_field: f"{current}[sound:{filename}]"}})
            done.append({"note_id": n["noteId"], "text": text[:80]})
        except AnkiError as e:
            failed.append({"note_id": n["noteId"], "text": text[:80], "error": str(e)})
            if "not installed" in str(e) or "Unknown TTS" in str(e) or "no real" in str(e):
                break  # the voice itself is unusable; don't repeat the same error for every note
    result.update(voiced=done, failed=failed, remaining=len(todo) - len(done))
    notes_written.add(len(done), {"operation": "audio", "tts.voice": voice})
    log.info("voiced %d notes with %s (%d failed, %d remaining)", len(done), voice, len(failed), result["remaining"])
    result["note"] = "If a note is open in Anki's browser/editor, reopen it to see the change."
    return result


EDITED_TAG = "mcp-edited"
DIFF_CHARS = 300
DIFF_CONTEXT = 40


def _diff_preview(old: str, new: str) -> dict:
    """Old and new values for update_notes' diff, cut to the part that changed.

    Values up to DIFF_CHARS are shown whole. Longer ones lose their common prefix and suffix, keeping
    DIFF_CONTEXT characters on each side, so notes that share long boilerplate (e.g. an HTML header) still
    show the edit. Each side is capped at DIFF_CHARS; cuts are marked with '…'.
    """
    if len(old) <= DIFF_CHARS and len(new) <= DIFF_CHARS:
        return {"old": old, "new": new}
    p = len(os.path.commonprefix([old, new]))
    s = len(os.path.commonprefix([old[p:][::-1], new[p:][::-1]]))
    start = max(0, p - DIFF_CONTEXT)

    def cut(v: str) -> str:
        end = min(len(v), len(v) - s + DIFF_CONTEXT)
        piece, tail = v[start:end], end < len(v)
        if len(piece) > DIFF_CHARS:
            piece, tail = piece[:DIFF_CHARS], True
        return ("…" if start else "") + piece + ("…" if tail else "")

    return {"old": cut(old), "new": cut(new)}


class NoteUpdate(BaseModel):
    note_id: int = Field(description="Note id from search_notes / get_notes.")
    fields: dict[str, str] = Field(
        default_factory=dict,
        description="Field name -> complete new value (raw HTML, as get_notes(raw=True) shows it). Only the fields "
        "listed change; to edit part of a field, copy its raw value and change just that part.",
    )
    add_tags: list[str] = Field(default_factory=list, description="Tags to add (existing tags are kept).")
    image: ImageSpec | None = Field(default=None, description="Append a picture to a field, from a file or an https URL, e.g. {'field': 'Image', 'url': 'https://upload.wikimedia.org/.../cat.jpg'}. Skipped if the field already shows that exact picture.")


@mcp.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True, open_world_hint=False))
def update_notes(
    updates: Annotated[list[NoteUpdate], Field(min_length=1, max_length=50)],
    dry_run: Annotated[bool, Field(description="Default True: show old -> new per field. Set False to write.")] = True,
) -> dict:
    """Edit fields of EXISTING notes and/or add tags, e.g. tidy notes the user typed on their phone.

    Read the notes with get_notes(raw=True) first, so formatting and [sound:] tags aren't lost. Refused per note:
    unknown fields and edits that would remove a [sound:] tag from the note (moving it to another field is fine)
    (audio is only added, via add_audio). Changed notes get the tag 'mcp-edited'. Review history is untouched.
    Dry run by default: show the user the old -> new diff, then call again with dry_run=False. In `changes`, values
    over 300 characters are cut to the changed part with a little context; '…' marks a cut.
    `image` appends a picture (file or https URL) to a field (stored in Anki's media folder on the real run).
    """
    found = {n["noteId"]: n for n in invoke("notesInfo", notes=[u.note_id for u in updates]) if n.get("noteId")}
    results, apply = [], []
    for u in updates:
        n = found.get(u.note_id)
        if n is None:
            results.append({"note_id": u.note_id, "status": "error", "error": "Note not found. Get ids from search_notes."})
            continue
        unknown = sorted((set(u.fields) | ({u.image.field} if u.image else set())) - set(n["fields"]))
        if unknown:
            results.append({"note_id": u.note_id, "status": "error",
                            "error": f"Unknown fields {unknown} for '{n['modelName']}'. Valid fields: {list(n['fields'])}."})
            continue
        new = {f: _to_html(v) for f, v in u.fields.items() if _to_html(v) != n["fields"][f]["value"]}
        image = None
        if u.image:
            try:
                image = _read_image(u.image)
            except AnkiError as e:
                results.append({"note_id": u.note_id, "status": "error", "error": str(e)})
                continue
            base = new.get(u.image.field, n["fields"][u.image.field]["value"])
            if (img := f'<img src="{image[0]}">') in base:
                image = None
            else:
                new[u.image.field] = base + img
        after = {f: new.get(f, x["value"]) for f, x in n["fields"].items()}  # moving a tag to another field is fine
        lost = sorted({s for x in n["fields"].values() for s in _SOUND_RE.findall(x["value"])} - {s for v in after.values() for s in _SOUND_RE.findall(v)})
        if lost:
            results.append({"note_id": u.note_id, "status": "error", "error": f"Would remove audio {lost} from the note. "
                            "Keep each [sound:...] tag in some field (read them with get_notes(raw=True))."})
            continue
        tags = [t for t in u.add_tags if t not in n["tags"]]
        if not new and not tags:
            results.append({"note_id": u.note_id, "status": "unchanged"})
            continue
        entry = {"note_id": u.note_id, "status": "would_update" if dry_run else "updated",
                 "changes": {f: _diff_preview(n["fields"][f]["value"], v) for f, v in new.items()}}
        if tags:
            entry["add_tags"] = tags
        results.append(entry)
        apply.append((u.note_id, new, tags, image))

    if not dry_run:
        for nid, new, tags, image in apply:
            if image:
                invoke("storeMediaFile", filename=image[0], data=base64.b64encode(image[1]).decode())
            if new:
                invoke("updateNoteFields", note={"id": nid, "fields": new})
            invoke("addTags", notes=[nid], tags=" ".join([*tags, EDITED_TAG]))
        notes_written.add(len(apply), {"operation": "update"})
        log.info("updated %d notes", len(apply))
    summary = Counter(r["status"] for r in results)
    out = {"dry_run": dry_run, "summary": dict(summary), "results": results}
    if not dry_run and apply:
        out["note"] = "If a note is open in Anki's browser/editor, reopen it to see the change."
    return out


@mcp.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True, open_world_hint=False))
def delete_notes(
    note_ids: Annotated[list[int], Field(min_length=1, max_length=50, description="Note ids from search_notes / get_notes.")],
    dry_run: Annotated[bool, Field(description="Default True: show what would be deleted. Set False to delete.")] = True,
) -> dict:
    """Permanently delete notes (with all their cards and review history), e.g. duplicates the user asked to remove.

    Only on the user's explicit request, and only the ids they approved. Dry run by default: list the notes (deck, fields)
    to the user, then call again with dry_run=False. Unknown ids are reported, not deleted. Sync afterwards so the phone drops them too.
    With the headless backend (ANKI_BACKEND=ankiweb), a full backup is taken right before the deletion, which syncs to
    AnkiWeb within seconds; say so when reporting.
    """
    found = {n["noteId"]: n for n in invoke("notesInfo", notes=note_ids) if n.get("noteId")}
    decks = _decks_for_notes(list(found.values()))
    results, apply = [], []
    for nid in dict.fromkeys(note_ids):
        n = found.get(nid)
        if n is None:
            results.append({"note_id": nid, "status": "error", "error": "Note not found (already deleted?). Get ids from search_notes."})
        else:
            results.append({"note_id": nid, "status": "would_delete" if dry_run else "deleted", "deck": decks.get(nid, "?"),
                            "fields": _fields(n, PREVIEW_CHARS)})
            apply.append(nid)
    if not dry_run and apply:
        invoke("deleteNotes", notes=apply)
        notes_written.add(len(apply), {"operation": "delete"})
        log.info("deleted %d notes", len(apply))
    out = {"dry_run": dry_run, "summary": dict(Counter(r["status"] for r in results)), "results": results}
    if not dry_run and apply:
        out["note"] = "Deleted for good. Call sync so the other devices drop them too."
    return out


_SYNC_STATUS_RE = re.compile(r"Sync status (\d+) not one of")
# SyncCollectionResponse.ChangesRequired in Anki's sync.proto; AnkiConnect refuses everything but 0 and 1 (normal sync).
_FULL_SYNC_REASONS = {
    2: "the collection changed on both sides in a way that can't be merged, usually a note type or field edit",
    3: "this computer's collection is empty, so it would download everything from AnkiWeb",
    4: "AnkiWeb is empty, so this computer would upload everything",
}


def _collection_file() -> Path:
    if env := os.environ.get("ANKI_MCP_COLLECTION"):
        return Path(env).expanduser()
    if os.environ.get("ANKI_BACKEND") == "ankiweb":
        from anki_mcp.headless import data_dir

        return data_dir() / "collection.anki2"
    return Path.home() / "Library" / "Application Support" / "Anki2" / invoke("getActiveProfile") / "collection.anki2"


def _full_sync_pending() -> bool | None:
    """True when the schema changed since the last sync (col.scm > col.ls), so Anki's next sync must be a one-way full
    sync. AnkiConnect doesn't expose this, so it is read from a copy of the collection file (with its -wal, or the copy
    looks stale). None when it can't be read (another OS, another profile layout)."""
    try:
        src = _collection_file()
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ("", "-wal"):
                if Path(f"{src}{suffix}").exists():
                    shutil.copy2(f"{src}{suffix}", f"{tmp}/c.anki2{suffix}")
            con = sqlite3.connect(f"{tmp}/c.anki2")
            try:
                scm, ls = con.execute("select scm, ls from col").fetchone()
            finally:
                con.close()
        return scm > ls
    except Exception as e:  # optional signal: never let it break a tool
        log.info("full_sync_pending unknown (%s)", str(e)[:100])
        return None


MAX_MOVE = 200


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=False))
def move_cards(
    query: Annotated[str, Field(description="Anki search for the cards to move, e.g. '\"deck:Default\" tag:Spanish::Random'.")],
    target_deck: Annotated[str, Field(description="Exact name of an existing deck (see list_decks; create_deck makes one).")],
    dry_run: Annotated[bool, Field(description="Default True: show what would move. Set False to move.")] = True,
) -> dict:
    """Move the cards that match a search into another deck. Review history and scheduling are kept, and a normal sync
    carries the move to the other devices.

    Dry run by default: it reports how many cards match, which decks they are in now (`from`, so the move can be
    undone), and a sample; show that to the user, then call again with dry_run=False. Always dry-run first, even when
    the user said not to confirm or search_notes already found the cards: it counts cards, not notes. At most 200 cards per call.
    Moves cards, not notes: if the search matches only some cards of a note, the rest stay where they are
    (`notes_left_partly_behind` counts those). Cards already in the target are left alone.
    """
    if not query.strip():
        raise AnkiError("Give an Anki search query (e.g. '\"deck:Default\" tag:foo'); an empty one would match every card.")
    decks = set(invoke("deckNames"))
    if target_deck not in decks:
        near = _similar_decks(target_deck, decks)
        raise AnkiError(f"Deck '{target_deck}' does not exist. Similar: {near or 'none'}. Use list_decks, or create_deck first.")
    card_ids = invoke("findCards", query=query)
    if not card_ids:
        raise AnkiError(f"No cards match {query!r}. Check the query with search_notes first.")
    if len(card_ids) > MAX_MOVE:
        raise AnkiError(f"{len(card_ids)} cards match; the limit is {MAX_MOVE} per call. Narrow the query (add a deck or tag).")
    cards = invoke("cardsInfo", cards=card_ids)
    stay = [c for c in cards if c["deckName"] == target_deck]
    move = [c for c in cards if c not in stay]
    moving = {c["cardId"] for c in move}
    note_info = {n["noteId"]: n for n in invoke("notesInfo", notes=sorted({c["note"] for c in move})) if n.get("noteId")}
    behind = sum(1 for n in note_info.values() if any(cid not in moving for cid in n["cards"]))
    out: dict = {
        "dry_run": dry_run,
        "target_deck": target_deck,
        "matched": len(cards),
        ("would_move" if dry_run else "moved"): len(move),
        "already_in_target": len(stay),
        "from": dict(Counter(c["deckName"] for c in move)),
        "notes_left_partly_behind": behind,
        "sample": [
            {"note_id": c["note"], "deck": c["deckName"],
             "fields": dict(list({k: _plain(f["value"], PREVIEW_CHARS) for k, f in sorted(c["fields"].items(), key=lambda kv: kv[1]["order"])
                                  if "[sound:" not in f["value"]}.items())[:3])}
            for c in {c["note"]: c for c in reversed(move)}.values()][:5],
    }
    if not dry_run and move:
        invoke("changeDeck", cards=sorted(moving), deck=target_deck)
        notes_written.add(len(move), {"operation": "move", "anki.deck": target_deck})
        log.info("moved %d cards to %s from %s", len(move), target_deck, out["from"])
        out["note"] = "Moved. Sync so the other devices get it. To undo, move them back using the `from` decks."
        # Keep the semantic index's deck filter right. Anki doesn't bump the note's modified time on a move, so the
        # incremental indexer would never notice. Best effort: the index is optional and may be down.
        first_card_moved = {nid: target_deck for nid, n in note_info.items() if n["cards"] and n["cards"][0] in moving}
        if first_card_moved:
            try:
                from anki_mcp import rag

                out["index_updated"] = rag.update_decks(first_card_moved)
            except Exception as e:
                log.info("move_cards: semantic index not updated (%s)", str(e).splitlines()[0][:100] if str(e) else "unavailable")
    return out


CONVERT_TRIAL = 20  # more notes than this need an earlier successful conversion of the same type pair
MAX_CONVERT = 200
CONVERTED_TAG = "mcp-converted"


def _history_file() -> Path:
    return Path(os.environ.get("ANKI_MCP_HISTORY") or Path.home() / ".config" / "anki-mcp" / "convert_history.jsonl").expanduser()


def _backup_root() -> Path:
    return Path(os.environ.get("ANKI_MCP_BACKUP_DIR") or Path.home() / ".config" / "anki-mcp" / "backups").expanduser()


def _converted_before(source: str, target: str) -> int:
    """Notes already converted source -> target by this server (from the history file), so a big run needs a trial first."""
    try:
        lines = _history_file().read_text().splitlines()
    except OSError:
        return 0
    total = 0
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("source") == source and rec.get("target") == target:
            total += len(rec.get("converted", []))
    return total


_FULL_SYNC_STEPS = (
    "Changing a note type is a schema change: Anki will require a one-way full sync. Now, on the desktop: Sync, and when "
    "Anki asks which side to keep choose 'Upload to AnkiWeb'. Then sync the phone (it downloads the collection once). "
    "Do not sync the phone before the desktop. This server's `sync` tool refuses full syncs on purpose, so this step is manual."
)


@mcp.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False, open_world_hint=False))
def convert_notes(
    query: Annotated[str, Field(description="Anki search for the notes to convert; they must all share one note type.")],
    target_note_type: Annotated[str, Field(description="Existing note type to convert them to (list_note_types).")],
    field_map: Annotated[dict[str, str], Field(description="{target field: source field}. Target fields left out stay empty. E.g. {'Word': 'Front', 'Meaning': 'Back'}.")],
    dry_run: Annotated[bool, Field(description="Default True: plan only, nothing changes. Set False to convert.")] = True,
    limit: Annotated[int | None, Field(ge=1, le=MAX_CONVERT, description="Convert at most this many notes (a trial batch, e.g. 5).")] = None,
    drop_fields: Annotated[list[str] | None, Field(description="Source fields that are not mapped and whose content the user agreed to lose.")] = None,
    confirm_all_devices_synced: Annotated[bool, Field(description="Only True once the user confirmed that every device (phone too) is fully synced.")] = False,
) -> dict:
    """Change the note type of existing notes, keeping their cards and review history (e.g. Basic -> a vocabulary type).

    HIGH RISK. Anki treats this as a schema change, so afterwards the user must do a one-way full sync from the desktop
    ('Upload to AnkiWeb'), and anything reviewed on another device since its last sync is lost. The protocol:
    1. Dry run (default): shows the plan, fields that would lose data (`would_lose`), the decks that will be backed up and
       a before/after sample. Show it to the user and get their agreement on the mapping.
    2. Convert a small trial first (`limit=5`). More than 20 notes are refused until that note type pair has been
       converted once. Have the user look at the result in Anki.
    3. Ask the user to sync every device, then pass confirm_all_devices_synced=True. The tool first exports every affected
       deck (with scheduling) to the backup folder and refuses to continue if that fails, then converts one note at a
       time and stops at the first error. Everything is logged to a history file.
    4. Follow the `next` steps in the result (the full sync is manual).
    Fields are copied as they are (cloze markup `{{c1::…}}` stays in the text). Tags are kept and 'mcp-converted' is added.
    Unmapped source fields with content must be named
    in drop_fields. Needs card templates whose names match (or a source with a single template); otherwise convert in
    Anki's own Change Note Type dialog.
    """
    note_ids = invoke("findNotes", query=query)
    if not note_ids:
        raise AnkiError(f"No notes match {query!r}. Check the query with search_notes first.")
    if len(note_ids) > MAX_CONVERT and not limit:
        raise AnkiError(f"{len(note_ids)} notes match; the limit is {MAX_CONVERT} per call. Narrow the query or pass limit.")
    notes = invoke("notesInfo", notes=note_ids[: limit or MAX_CONVERT])
    types = Counter(n["modelName"] for n in notes)
    if len(types) > 1:
        raise AnkiError(f"The query matches notes of several note types {dict(types)}. Add note:\"<type>\" to convert one type at a time.")
    source = next(iter(types))
    if source == target_note_type:
        raise AnkiError(f"The notes already have note type '{target_note_type}'.")
    try:
        target_fields = invoke("modelFieldNames", modelName=target_note_type)
    except AnkiError:
        raise AnkiError(f"Note type '{target_note_type}' does not exist. Use list_note_types (or create it in Anki first).") from None
    source_fields = list(notes[0]["fields"])
    bad_keys = sorted(set(field_map) - set(target_fields))
    bad_vals = sorted(set(field_map.values()) - set(source_fields))
    if bad_keys or bad_vals:
        raise AnkiError(f"field_map is {{target field: source field}}. Unknown target fields {bad_keys} (valid: {target_fields}); "
                        f"unknown source fields {bad_vals} (valid: {source_fields}).")
    src_t, tgt_t = list(invoke("modelTemplates", modelName=source)), list(invoke("modelTemplates", modelName=target_note_type))
    if len(src_t) > 1 and not {t.lower() for t in tgt_t} <= {t.lower() for t in src_t}:
        raise AnkiError(f"Card templates don't line up: '{source}' has {src_t}, '{target_note_type}' has {tgt_t}. Anki can only carry "
                        "the cards over when the names match (or the source has one template). Rename a template in Anki "
                        "(Tools > Manage Note Types > Cards), or convert these notes with Anki's Change Note Type dialog.")
    mapped = set(field_map.values())
    would_lose = {f: c for f in source_fields if f not in mapped
                  if (c := sum(1 for n in notes if _plain(n["fields"][f]["value"], None)))}
    plan = []
    for n in notes:
        values = {t: n["fields"][field_map[t]]["value"] if t in field_map else "" for t in target_fields}
        plan.append((n, values, sorted(set(n["tags"]) | {CONVERTED_TAG})))
    decks = sorted({d for d in invoke("getDecks", cards=[c for n in notes for c in n["cards"]])})
    earlier = _converted_before(source, target_note_type)
    needs_trial = len(notes) > CONVERT_TRIAL and not earlier
    out: dict = {
        "dry_run": dry_run,
        "source_note_type": source,
        "target_note_type": target_note_type,
        "notes": len(notes),
        "mapping": {t: field_map.get(t) for t in target_fields},
        "would_lose": would_lose,
        "decks_to_back_up": decks,
        "needs_trial_first": needs_trial,
        "sample": [{"note_id": n["noteId"], "before": {k: _plain(f["value"], 60) for k, f in n["fields"].items()},
                    "after": {k: _plain(v, 60) for k, v in values.items()}} for n, values, _ in plan[:3]],
    }
    if dry_run:
        out["next"] = ("Show the user this plan. Then convert a trial with limit=5 and dry_run=False, confirm_all_devices_synced=True "
                       "(after they have synced every device).")
        return out
    if needs_trial:
        raise AnkiError(f"{len(notes)} notes is more than the {CONVERT_TRIAL}-note trial limit and no '{source}' -> '{target_note_type}' "
                        "conversion has been done yet. Convert a few first (limit=5), have the user check them in Anki, then run the rest.")
    if lost := sorted(set(would_lose) - set(drop_fields or [])):
        raise AnkiError(f"Source fields {lost} are not mapped and have content that would be lost. Map them in field_map, or list "
                        "them in drop_fields if the user agreed to lose them.")
    if not confirm_all_devices_synced:
        raise AnkiError("Refusing to convert until the user confirms every device is fully synced: this change forces a one-way full "
                        "sync, and unsynced reviews from the phone would be lost. Ask them to sync the phone and the desktop, wait "
                        "for it to finish, then call again with confirm_all_devices_synced=True.")
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    stamp, folder = base, _backup_root() / base
    for n_try in range(2, 100):  # two runs in the same second must not share (or overwrite) a backup
        if not folder.exists():
            break
        stamp = f"{base}-{n_try}"
        folder = _backup_root() / stamp
    folder.mkdir(parents=True)
    backups = [export_deck(deck=d, path=str(folder / (re.sub(r"[^\w.-]+", "_", d) + ".apkg")), include_scheduling=True)["path"] for d in decks]
    converted: list[int] = []
    failed: list[dict] = []
    for n, values, tags in plan:
        try:
            invoke("updateNoteModel", note={"id": n["noteId"], "modelName": target_note_type, "fields": values, "tags": tags})
            converted.append(n["noteId"])
        except AnkiError as e:
            failed.append({"note_id": n["noteId"], "error": str(e)})
            break  # a failure usually repeats for the rest; stop with what is done
    history = _history_file()
    history.parent.mkdir(parents=True, exist_ok=True)
    with history.open("a") as fh:
        fh.write(json.dumps({"time": stamp, "source": source, "target": target_note_type, "field_map": field_map,
                             "converted": converted, "failed": failed, "backups": backups}) + "\n")
    notes_written.add(len(converted), {"operation": "convert"})
    log.info("converted %d notes %s -> %s (%d failed)", len(converted), source, target_note_type, len(failed))
    out.update({"converted": len(converted), "failed": failed, "backups": backups, "history": str(history)})
    out["next"] = _FULL_SYNC_STEPS if converted else "Nothing was converted."
    out["full_sync_pending"] = _full_sync_pending()
    if failed:
        out["next"] = f"Stopped at the first error ({failed[0]['error']}). {len(converted)} notes were converted. " + out["next"]
    return out


class CardTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, description="Card name, e.g. 'Recognition'.")]
    front: Annotated[str, Field(description="Front HTML with {{Field}} placeholders; {{type:Field}} makes a type-in-the-answer box.")]
    back: Annotated[str, Field(description="Back HTML. Start with {{FrontSide}} then <hr id=answer> to show the front above the answer.")]


_FIELD_REF_RE = re.compile(r"\{\{\s*[#^/]?\s*(?:\w+:)*\s*([^{}:]+?)\s*\}\}")
_SPECIAL_REFS = {"FrontSide", "Tags", "Type", "Deck", "Subdeck", "Card", "CardFlag"}


def _template_refs(html_text: str) -> set[str]:
    return {m.strip() for m in _FIELD_REF_RE.findall(html_text)}


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=False, open_world_hint=False))
def create_note_type(
    name: Annotated[str | None, Field(description="Name of the new note type, e.g. 'English Vocab'.")] = None,
    fields: Annotated[list[str] | None, Field(description="Field names in order. The first is the one Anki uses for its duplicate check.")] = None,
    templates: Annotated[list[CardTemplate] | None, Field(description="One entry per card type the note produces.")] = None,
    css: Annotated[str | None, Field(description="Styling shared by every card of this type.")] = None,
    definition_file: Annotated[str | None, Field(description="Absolute path to a JSON file with name, fields, templates, css and optional font_files (paths relative to the file); see examples/note_types/. Other arguments override it.")] = None,
    font_files: Annotated[list[str] | None, Field(description="Absolute paths to font files (.woff2, .woff, .ttf, .otf) the CSS uses. Each is stored in Anki's media as '_<filename>' (it syncs to the phone like audio); reference it in the CSS as @font-face { src: url('_<filename>') }.")] = None,
    dry_run: Annotated[bool, Field(description="Default True: validate and show the plan. Set False to create.")] = True,
    confirm_all_devices_synced: Annotated[bool, Field(description="Only True once the user confirmed that every device is fully synced.")] = False,
) -> dict:
    """Create a new note type (fields, card templates, styling), the thing that decides what a deck's cards contain and how they look.

    Needed before a deck can have anything beyond Basic/Cloze: e.g. a vocabulary type with recognition and recall cards.
    Dry run by default: checks every {{placeholder}} against the fields and shows the plan. Show the user the plan (or a
    preview) first. Adding a note type is a schema change, so Anki will most likely require a one-way full sync
    afterwards: the real run needs the user's confirmation that every device is synced, then the `next` steps are manual.
    It never edits existing note types, and never touches notes. Use convert_notes to move notes into the new type.
    With the headless backend (ANKI_BACKEND=ankiweb) it can't create one: the dry run says so (`backend_unsupported`)
    and the real run refuses; restyle an unused note type with the same fields instead, or use desktop Anki.
    """
    spec: dict = {}
    if definition_file:
        path = Path(definition_file).expanduser()
        try:
            spec = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise AnkiError(f"Cannot read note type definition {str(path)!r}: {e}. Give an absolute path to a JSON file with name, fields, templates, css.") from e
    name = name or spec.get("name")
    fields = fields if fields is not None else spec.get("fields")
    css = css if css is not None else spec.get("css", "")
    tpls = [t.model_dump() for t in templates] if templates else [CardTemplate(**t).model_dump() for t in spec.get("templates", [])]
    fonts = [Path(f).expanduser() for f in font_files] if font_files is not None else [path.parent / f for f in spec.get("font_files", [])]
    for f in fonts:
        if f.suffix.lower() not in {".woff2", ".woff", ".ttf", ".otf"} or not f.is_file():
            raise AnkiError(f"Font file {str(f)!r} is missing or not a .woff2/.woff/.ttf/.otf file. Give absolute paths to font files.")
    font_names = {f: f.name if f.name.startswith("_") else "_" + f.name for f in fonts}
    if not name or not fields or not tpls:
        raise AnkiError("A note type needs a name, fields and at least one card template: pass them, or definition_file.")
    if any(not f.strip() or any(c in f for c in ':{}"') for f in fields) or len(set(fields)) != len(fields):
        raise AnkiError(f"Field names must be unique, non-empty and without : {{ }} or quotes. Got {fields}.")
    if len({t["name"] for t in tpls}) != len(tpls):
        raise AnkiError("Card template names must be unique.")
    existing = invoke("modelNames")
    if name in existing:
        raise AnkiError(f"Note type '{name}' already exists. Pick another name (similar existing: {_similar_decks(name, set(existing)) or 'none'}); to change an existing type's look, use restyle_note_type.")
    allowed = set(fields) | _SPECIAL_REFS
    plan = []
    for t in tpls:
        if not (_template_refs(t["front"]) & set(fields)):
            raise AnkiError(f"Template '{t['name']}': the front uses none of the fields {fields}, so every card would be blank.")
        for side in ("front", "back"):
            if unknown := sorted(_template_refs(t[side]) - allowed):
                raise AnkiError(f"Template '{t['name']}' {side} uses unknown placeholders {unknown}. Fields: {fields} (also {sorted(_SPECIAL_REFS)}).")
        plan.append({"name": t["name"], "front_uses": sorted(_template_refs(t["front"]) & set(fields)), "back_uses": sorted(_template_refs(t["back"]) & set(fields))})
    out: dict = {"dry_run": dry_run, "name": name, "fields": fields, "templates": plan, "css_chars": len(css)}
    if font_names:
        out["fonts"] = sorted(font_names.values())
        if missing := [n for n in out["fonts"] if n not in css]:
            out["warning"] = f"The CSS never mentions {missing}; reference each as url('{missing[0]}') in an @font-face rule."
    if os.environ.get("ANKI_BACKEND") == "ankiweb":
        msg = ("This server runs the headless AnkiWeb backend, which can't create note types (that forces a one-way full sync). "
               "Either restyle an existing note type that has the same fields and no notes (list_note_types shows fields and note "
               "counts; restyle_note_type changes only its look, with a normal sync), or create this one through desktop Anki. Tell "
               "the user which, before going on.")
        if not dry_run:
            raise AnkiError(msg)
        out["backend_unsupported"] = msg
        out["next"] = "Not creatable here: " + msg
        return out
    if dry_run:
        out["next"] = ("Show the user this plan. Adding a note type most likely forces a one-way full sync, so ask them to sync every device "
                       "first, then call again with dry_run=False and confirm_all_devices_synced=True.")
        return out
    if not confirm_all_devices_synced:
        raise AnkiError("Refusing to create the note type until the user confirms every device is fully synced: adding it most likely forces a "
                        "one-way full sync. Ask them to sync the phone and the desktop, wait for it to finish, then call again with "
                        "confirm_all_devices_synced=True.")
    for f, n in font_names.items():
        invoke("storeMediaFile", filename=n, data=base64.b64encode(f.read_bytes()).decode())
    invoke("createModel", modelName=name, inOrderFields=fields,
           cardTemplates=[{"Name": t["name"], "Front": t["front"], "Back": t["back"]} for t in tpls], css=css, isCloze=False)
    log.info("created note type %s (%d fields, %d templates)", name, len(fields), len(tpls))
    out.update({"created": name, "next": "Created. " + _FULL_SYNC_STEPS.replace("Changing a note type is", "Adding a note type is probably"),
                "full_sync_pending": _full_sync_pending()})
    return out


class LookEdit(_AgentInput):
    card: str | None = Field(default=None, description="Card template name, e.g. 'Card 1' or 'Recall'. Omit to edit the CSS.")
    side: Literal["front", "back"] | None = Field(default=None, description="Template side; required with card.")
    new: str = Field(description="Replacement text. Without `old`, the whole CSS (or template side) becomes this.")
    old: str | None = Field(default=None, description="Exact current text to replace; it must occur exactly once. Omit to replace everything.")


LOOK_DIFF_CHARS = 1500


def _apply_edit(text: str, e: LookEdit, label: str) -> str:
    if e.old is None:
        return e.new
    if (n := text.count(e.old)) != 1:
        raise AnkiError(f"{label}: `old` occurs {n} times, it must occur exactly once. Copy it from list_note_types(name, "
                        "full=True), with enough surrounding text to be unique.")
    return text.replace(e.old, e.new)


def _diff(old: str, new: str) -> str:
    return "\n".join(list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1))[2:])[:LOOK_DIFF_CHARS]


@mcp.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True, open_world_hint=False))
def restyle_note_type(
    note_type: Annotated[str, Field(description="Exact name of an existing note type (list_note_types).")],
    edits: Annotated[list[LookEdit], Field(min_length=1, max_length=20)],
    dry_run: Annotated[bool, Field(description="Default True: check the edits and show the diff. Set False to write.")] = True,
) -> dict:
    """Change how an EXISTING note type's cards look: its CSS and the HTML of its card templates (front/back).

    Read the current text first with list_note_types(name, full=True). Each edit replaces its exact `old` text (it must
    occur once) or, without `old`, the whole CSS or template side. Every edit is checked before anything is written:
    new {{placeholders}} must be fields of the type, and a front that showed a field must still show one.
    Not a schema change: normal sync, notes and review history untouched. It can't add, remove or rename cards or
    fields. The look belongs to the note type, so it changes every deck using it: `decks` lists them, tell the user.
    Dry run by default: show the user the diff, then call again with dry_run=False. The old CSS and templates are
    saved to `backup` first; to undo, restyle again with the backup's text.
    """
    names = invoke("modelNames")
    if note_type not in names:
        raise AnkiError(f"Note type '{note_type}' does not exist. Similar: {difflib.get_close_matches(note_type, names, n=5, cutoff=0.5) or 'none'}. Use list_note_types.")
    fields = set(invoke("modelFieldNames", modelName=note_type))
    old_css = invoke("modelStyling", modelName=note_type)["css"]
    old_t = invoke("modelTemplates", modelName=note_type)
    css, tpl = old_css, copy.deepcopy(old_t)
    for i, e in enumerate(edits):
        if e.card is None:
            if e.side:
                raise AnkiError(f"Edit {i}: side='{e.side}' needs a card name too (cards: {list(tpl)}); omit both to edit the CSS.")
            css = _apply_edit(css, e, f"Edit {i} (CSS)")
        elif e.card not in tpl:
            raise AnkiError(f"Edit {i}: '{note_type}' has no card '{e.card}'. Cards: {list(tpl)}. Adding or renaming cards isn't supported.")
        elif not e.side:
            raise AnkiError(f"Edit {i}: set side='front' or 'back' for card '{e.card}'.")
        else:
            key = e.side.capitalize()
            tpl[e.card][key] = _apply_edit(tpl[e.card][key], e, f"Edit {i} ({e.card} {e.side})")
    allowed = fields | _SPECIAL_REFS
    for card, sides in tpl.items():
        for key, text in sides.items():  # only new problems: an existing template may already reference a stale field
            if unknown := sorted(_template_refs(text) - allowed - _template_refs(old_t[card][key])):
                raise AnkiError(f"Card '{card}' {key.lower()} would use unknown placeholders {unknown}. Fields: {sorted(fields)} (also {sorted(_SPECIAL_REFS)}).")
        if _template_refs(old_t[card]["Front"]) & fields and not _template_refs(sides["Front"]) & fields:
            raise AnkiError(f"Card '{card}' front would show none of the fields, so every such card would be blank.")
    changed = [card for card in tpl if tpl[card] != old_t[card]]
    diff = {f"{card} {key.lower()}": _diff(old_t[card][key], tpl[card][key]) for card in changed for key in ("Front", "Back")
            if tpl[card][key] != old_t[card][key]}
    if css != old_css:
        diff["css"] = _diff(old_css, css)
    if not diff:
        raise AnkiError("These edits change nothing. Check `old`/`new` against list_note_types(name, full=True).")
    escaped = re.sub(r'([\\"*_])', r"\\\1", note_type)
    cards = invoke("findCards", query=f'"note:{escaped}"')
    decks = {d: len(c) for d, c in invoke("getDecks", cards=cards).items()} if cards else {}
    out: dict = {"dry_run": dry_run, "note_type": note_type, "diff": diff, "decks": dict(sorted(decks.items(), key=lambda kv: -kv[1]))}
    if dry_run:
        out["next"] = "Show the user the diff and the decks it affects, then call again with dry_run=False."
        return out
    _backup_root().mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.-]+", "_", note_type)
    backup = _backup_root() / f"{safe}-look-{datetime.now():%Y%m%d-%H%M%S-%f}.json"
    backup.write_text(json.dumps({"note_type": note_type, "css": old_css, "templates": old_t}, ensure_ascii=False, indent=1))
    if changed:
        invoke("updateModelTemplates", model={"name": note_type, "templates": {c: tpl[c] for c in changed}})
    if css != old_css:
        invoke("updateModelStyling", model={"name": note_type, "css": css})
    log.info("restyled note type %s (%s)", note_type, ", ".join(diff))
    out.update({"backup": str(backup), "full_sync_pending": _full_sync_pending(),
                "note": "Restyled. A normal sync carries it to the phone. Reopen a card or preview in Anki to see it."})
    return out


SUSPENDED_TAG = "mcp-suspended"


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=False))
def suspend_cards(
    query: Annotated[str, Field(description="Anki search for the cards, e.g. '\"deck:Art\" is:new' (only cards never studied) or '\"deck:Art\"' (everything).")],
    suspend: Annotated[bool, Field(description="True: suspend (hide from study). False: unsuspend, but only cards this tool suspended (tag mcp-suspended).")] = True,
    dry_run: Annotated[bool, Field(description="Default True: report what would change. Set False to apply.")] = True,
    limit: Annotated[int | None, Field(ge=1, description="Change at most this many cards (e.g. unsuspend 50 at a time to avoid a backlog).")] = None,
) -> dict:
    """Suspend or unsuspend the cards matching a search. A suspended card never appears for study (new or review) until unsuspended.

    Scheduling is untouched: unsuspending puts each card back in the queue it was in, with its due date unchanged, so
    review cards that came due meanwhile are overdue at once (use `limit` to wake them gradually). Normal sync, no full sync.
    To hide only what the user hasn't started, add `is:new` to the query and keep reviews going. Dry run first.
    Suspended notes get the tag 'mcp-suspended' so the undo restores only what this tool suspended.
    """
    if not query.strip():
        raise AnkiError("Give an Anki search query, e.g. '\"deck:Art\" is:new'; an empty one would match every card.")
    found = invoke("findCards", query=query)
    if not found:
        raise AnkiError(f"No cards match {query!r}. Check the query with search_notes first.")
    if suspend:
        already = set(invoke("findCards", query="is:suspended"))
        todo = [c for c in found if c not in already]
    else:
        mine = set(invoke("findCards", query=f"tag:{SUSPENDED_TAG} is:suspended"))
        todo = [c for c in found if c in mine]
    skipped = len(found) - len(todo)
    if limit:
        todo = todo[:limit]
    by_deck = {d: len(cs) for d, cs in invoke("getDecks", cards=todo).items()} if todo else {}
    out: dict = {
        "dry_run": dry_run,
        "action": "suspend" if suspend else "unsuspend",
        "matched": len(found),
        ("would_change" if dry_run else "changed"): len(todo),
        "skipped": skipped,
        "skipped_because": "already suspended" if suspend else "not suspended by this tool (no mcp-suspended tag)",
        "by_deck": dict(sorted(by_deck.items(), key=lambda kv: -kv[1])[:20]),
    }
    if dry_run or not todo:
        return out
    invoke("suspend" if suspend else "unsuspend", cards=todo)
    if todo:
        notes = invoke("cardsToNotes", cards=todo)
        (invoke("addTags", notes=notes, tags=SUSPENDED_TAG) if suspend else invoke("removeTags", notes=notes, tags=SUSPENDED_TAG))
    notes_written.add(len(todo), {"operation": "suspend" if suspend else "unsuspend"})
    log.info("%s %d cards: %s", "suspended" if suspend else "unsuspended", len(todo), out["by_deck"])
    out["note"] = ("Suspended. Sync so the phone hides them too. To undo: suspend_cards with suspend=False and the same query."
                   if suspend else "Unsuspended. Sync so the phone shows them again.")
    return out


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=True))
def sync() -> dict:
    """Sync the desktop collection with AnkiWeb, like pressing Sync in Anki.

    Call it before looking for notes the user added on another device (phone, iPad): the desktop doesn't see them
    until it syncs. Call it again after writing, so the other devices get the changes. Media (audio files) transfers
    in the background and can take a minute after this returns; the user should then sync their phone.

    This only *requests* the sync; it returns as soon as Anki accepts it, not when it finishes. If AnkiWeb needs a full
    sync (which overwrites one side), current AnkiConnect builds don't fail: desktop Anki pops up an Upload/Download
    dialog and waits, and every later AnkiConnect call is stuck behind it. Only the user can choose a side, so if they
    report that dialog, tell them to press Cancel and to choose nothing until they've checked both devices. Older builds
    raise an error with the reason instead. When the collection's schema changed since the last sync (a note type was
    created or converted), it refuses before asking, because that sync can only be a full one.

    With the headless backend (no desktop app) it syncs the server's own copy directly and waits for it; a full sync
    is never started there either, and the error says so.
    """
    if _full_sync_pending():
        raise AnkiError("Not synced: the note types changed since the last sync, so AnkiWeb needs a one-way full sync and a "
                        "normal one can't happen. Nothing was sent. " + _FULL_SYNC_STEPS.split(": ", 1)[1])
    try:
        invoke("sync", timeout=120)
    except AnkiError as e:
        msg = str(e)
        if "auth not configured" in msg:
            raise AnkiError("Desktop Anki is not logged in to AnkiWeb. Ask the user to click Sync in desktop Anki and log in once.") from e
        if m := _SYNC_STATUS_RE.search(msg):
            reason = _FULL_SYNC_REASONS.get(int(m.group(1)), f"sync status {m.group(1)}")
            raise AnkiError(
                f"Not synced: AnkiWeb needs a full sync ({reason}). A full sync overwrites one side, so it was not started "
                "and nothing changed. The user must click Sync in desktop Anki and choose which side to keep. Until then, "
                "writes here stay on this computer and won't reach the phone, so tell the user before making any."
            ) from e
        raise
    log.info("sync requested")
    if os.environ.get("ANKI_BACKEND") == "ankiweb":
        return {"synced": True, "note": "Synced with AnkiWeb (headless backend). Audio uploads in the background for up to a "
                "minute; then the user should sync their phone."}
    return {"synced": True, "note": "Sync requested: Anki accepted it, but this does not confirm it finished. If Anki shows an "
            "Upload/Download dialog, the user must press Cancel and choose nothing (see the tool description). Media transfers in "
            "the background; wait about a minute, then sync the phone."}


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=False))
def create_deck(
    deck: Annotated[str, Field(description="Full deck name, subdecks separated by '::', e.g. 'Languages::Pimsleur Spanish 2'.")],
    dry_run: Annotated[bool, Field(description="Check the name and report what would be created; create nothing.")] = False,
) -> dict:
    """Create an empty deck (and any missing parent decks), so add_notes can use it.

    Only when the user asked for a new deck: check list_decks first, since a similar name usually means the deck
    already exists under a slightly different name. An existing deck is left as is (created=False).

    A new deck is a design job. Before writing any cards, ask the user, as multiple-choice questions with 2-4 options
    each and skipping whatever their request already answers:
    1. Purpose: what the deck is for (an exam, interview prep, a trip or event, curiosity). It sets how much a card holds.
    2. Scope: what it covers and which kinds of facts, in the subject's own terms (for history: period, dates or culture).
    3. Size: roughly how many cards.
    4. Card content: what the front asks and what the back holds (e.g. a short answer, a context line, a source link),
       one direction or both, typing, images, audio.
    5. Look: the style and mood of the cards (paper, index card, hand-drawn, minimal, terminal, postcard...). Show 2-3
       mockups of the sample card at phone width, light and night mode, and let the user pick.
    Then create the note type (create_note_type, or restyle_note_type on an unused type with the same fields when
    create_note_type isn't available), the deck, and a profile with the answers (set_deck_profile), and add the cards.
    Language decks follow the language conventions instead (direction, audio, typing, examples): ask about the look only.
    6. Pictures: the user wants them on every new deck where they fit, so don't ask. A map, flag, place, artwork,
       artefact or document goes in through add_notes' or update_notes' `image` with a `url` to the image file itself
       (e.g. a Wikimedia Commons `thumburl` from its API, query string dropped). Technical cards whose answer is a
       structure or flow get a drawn inline SVG diagram in the answer field instead. No photos of real people.
    """
    name = deck.strip()
    parts = name.split("::")
    if not name or any(not p.strip() for p in parts) or any(p != p.strip() for p in parts) or '"' in name:
        raise AnkiError(f"Invalid deck name {deck!r}: use non-empty names without surrounding spaces or quotes, joined by '::'.")
    decks = set(invoke("deckNames"))
    if name in decks:
        return {"deck": name, "created": False, "exists": True}
    parents = ["::".join(parts[:i]) for i in range(1, len(parts))]
    result = {"deck": name, "created": not dry_run, "dry_run": dry_run, "new_parents": [p for p in parents if p not in decks]}
    # Compare last segments only: the full-name matcher flags every parent and sibling ('Languages', '...::English').
    leaf = parts[-1].lower()
    leaves = {d.split("::")[-1].lower(): d for d in decks}
    close = difflib.get_close_matches(leaf, leaves, n=5, cutoff=0.6) + [l for l in leaves if leaf in l or l in leaf]
    if similar := sorted({leaves[l] for l in close}):
        result["similar_existing"] = similar
    if not dry_run:
        invoke("createDeck", deck=name)
        log.info("created deck %s", name)
    return result


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=False))
def deck_options(
    deck: Annotated[str, Field(description="Exact deck name from list_decks.")],
    new_per_day: Annotated[int | None, Field(ge=0, le=9999, description="New cards per day. Omit to leave it.")] = None,
    reviews_per_day: Annotated[int | None, Field(ge=0, le=9999, description="Maximum reviews per day. Omit to leave it.")] = None,
    dry_run: Annotated[bool, Field(description="Default True: show what would change. Set False to save.")] = True,
    change_shared_preset: Annotated[bool, Field(description="True only after the user agreed to change every deck in `preset_shared_with` too.")] = False,
) -> dict:
    """Read or change a deck's daily limits (new cards per day, reviews per day). Without new values it only reads.

    The limits live in an options preset, which several decks can share: `preset_shared_with` lists the others, and
    changing a shared preset changes them all, so that needs change_shared_preset=True after the user agreed (or they
    give the deck its own preset in Anki's deck options first). Normal sync, no full sync.
    Caveat: Anki's deck options screen also has per-deck 'This deck' and 'Today only' limits, which AnkiConnect can't
    read or set, and they win over the preset. If the user sees a different limit, that's why: they clear it in Anki.
    """
    decks = invoke("deckNames")
    if deck not in decks:
        raise AnkiError(f"Deck '{deck}' does not exist. Similar: {_similar_decks(deck, set(decks)) or 'none'}. Use list_decks.")
    cfg = invoke("getDeckConfig", deck=deck)
    if not cfg or cfg.get("dyn"):
        raise AnkiError(f"'{deck}' is a filtered deck: it has no options preset. Change the limits of the decks it pulls from.")
    others = [d for d in decks if d != deck]  # one `multi` call: one getDeckConfig per deck took ~9 s for 48 decks
    configs = invoke("multi", actions=[{"action": "getDeckConfig", "params": {"deck": d}} for d in others])
    shared = sorted(d for d, c in zip(others, configs) if isinstance(c, dict) and not c.get("dyn") and c.get("id") == cfg["id"])
    out: dict = {"deck": deck, "preset": cfg["name"], "new_per_day": cfg["new"]["perDay"], "reviews_per_day": cfg["rev"]["perDay"],
                 "preset_shared_with": shared[:20], "shared_count": len(shared)}
    wanted = {k: v for k, v in (("new_per_day", new_per_day), ("reviews_per_day", reviews_per_day)) if v is not None and v != out[k]}
    if not wanted:
        return out
    out["dry_run"] = dry_run
    changes = {k: {"old": out[k], "new": v} for k, v in wanted.items()}
    if dry_run:
        out["would_change"] = changes
        out["next"] = (f"Preset '{cfg['name']}' is shared with {len(shared)} other decks: ask the user whether to change them all "
                       "(change_shared_preset=True) or give this deck its own preset in Anki first." if shared
                       else "Show the user the change, then call again with dry_run=False.")
        return out
    if shared and not change_shared_preset:
        raise AnkiError(f"Preset '{cfg['name']}' is also used by {len(shared)} other decks ({', '.join(shared[:5])}), which would change "
                        "too. Ask the user: pass change_shared_preset=True if they agree, or they give this deck its own preset in "
                        "Anki's deck options first.")
    if "new_per_day" in wanted:
        cfg["new"]["perDay"] = wanted["new_per_day"]
    if "reviews_per_day" in wanted:
        cfg["rev"]["perDay"] = wanted["reviews_per_day"]
    if not invoke("saveDeckConfig", config=cfg):
        raise AnkiError("Anki did not save the deck options. Ask the user to check the Anki window (an open options screen can block it).")
    log.info("deck options for %s (preset %s): %s", deck, cfg["name"], changes)
    out.update(wanted)
    out.update({"dry_run": False, "changed": changes, "full_sync_pending": _full_sync_pending(),
                "note": "Saved. Sync so the phone uses the new limits."})
    return out


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=False))
def export_deck(
    deck: Annotated[str, Field(description="Exact deck name from list_decks. Its subdecks are included.")],
    path: Annotated[str | None, Field(description="Absolute path ending in .apkg ('~' allowed). If the user hasn't said where, ask them before exporting. Default: <$ANKI_MCP_EXPORT_DIR, else ~/Desktop>/<last part of the deck name>.apkg.")] = None,
    include_scheduling: Annotated[bool, Field(description="True: keep the user's review history and due dates (a backup). False: every card is new (to share).")] = False,
    overwrite: Annotated[bool, Field(description="Replace an existing file at path.")] = False,
) -> dict:
    """Export a deck as an .apkg file (notes, card templates and audio/images), e.g. to share it or back it up.

    The file is written on this computer; the collection doesn't change. The importer gets the full deck name,
    parents included ('Languages::Pimsleur Russian 1' arrives under 'Languages'); they can rename it in Anki.
    Ask the user where to save it unless they already said; the result's path tells them where it went.
    """
    decks = set(invoke("deckNames"))
    if deck not in decks:
        raise AnkiError(f"Deck '{deck}' does not exist. Similar: {_similar_decks(deck, decks) or 'none'}. Use list_decks.")
    default_dir = Path(os.environ.get("ANKI_MCP_EXPORT_DIR") or Path.home() / "Desktop").expanduser()
    target = Path(path).expanduser() if path else default_dir / f"{deck.split('::')[-1]}.apkg"
    if not target.is_absolute() or target.suffix != ".apkg":
        raise AnkiError(f"Path {path!r} must be absolute and end in .apkg, e.g. '~/Desktop/{deck.split('::')[-1]}.apkg'.")
    if not target.parent.is_dir():
        raise AnkiError(f"Folder {str(target.parent)!r} does not exist. Pick an existing folder, e.g. ~/Desktop.")
    if target.exists() and not overwrite:
        raise AnkiError(f"{str(target)!r} already exists. Pass overwrite=True to replace it, or choose another path.")
    if not invoke("exportPackage", timeout=300, deck=deck, path=str(target), includeSched=include_scheduling):
        raise AnkiError(f"Anki did not export '{deck}'. Ask the user to check the Anki window for an error.")
    try:
        with zipfile.ZipFile(target) as z:  # media files are stored as entries named 0, 1, 2, ...
            media = sum(name.isdigit() for name in z.namelist())
    except (OSError, zipfile.BadZipFile) as e:
        raise AnkiError(f"Anki reported success but {str(target)!r} is not a readable .apkg ({e}). Ask the user to export from Anki: File > Export.") from e
    log.info("exported deck %s to %s", deck, target)
    return {
        "deck": deck,
        "path": str(target),
        "notes": len(invoke("findNotes", query=_deck_term(deck))),
        "media_files": media,
        "bytes": target.stat().st_size,
        "include_scheduling": include_scheduling,
    }


@mcp.tool(annotations=READ_ONLY)
def get_deck_profile(
    deck: Annotated[str | None, Field(description="Exact deck name. Omit to list every saved profile.")] = None,
) -> dict:
    """Read the user's saved conventions for a deck: note type, audio field + voice, how to fill each field, tags,
    free-form rules. Call this BEFORE adding notes to a deck, and follow it. A profile is the user's decision;
    describe_deck's inference only fills gaps it doesn't cover.

    No profile yet: call describe_deck, propose a profile to the user, and save it with set_deck_profile once they confirm.
    """
    saved = profiles.load()
    if deck is None:
        return {"file": str(profiles.path()), "profiles": {d: p.model_dump(exclude_defaults=True) for d, p in saved.items()}}
    if deck in saved:
        return {"deck": deck, "profile": saved[deck].model_dump(exclude_defaults=True)}
    return {
        "deck": deck,
        "profile": None,
        "saved_decks": sorted(saved),
        "hint": "No profile saved. Run describe_deck, propose a profile to the user, then set_deck_profile after they confirm.",
    }


@mcp.tool(annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=False))
def set_deck_profile(
    deck: Annotated[str, Field(description="Exact deck name from list_decks.")],
    profile: DeckProfile,
    replace: Annotated[bool, Field(description="True: overwrite the whole profile. False (default): only the keys you pass change.")] = False,
) -> dict:
    """Save conventions for a deck so every future session (and agent) follows them. Only call after the user has
    confirmed the values. Checked against Anki: the deck and note type must exist, audio/field names must belong to
    the note type, and the voice must be usable. Writes a local JSON file, never the Anki collection.
    """
    decks = set(invoke("deckNames"))
    if deck not in decks:
        raise AnkiError(f"Deck '{deck}' does not exist. Similar: {_similar_decks(deck, decks) or 'none'}. Use list_decks.")
    saved = profiles.load()
    old = saved.get(deck)
    merged = profile if replace or old is None else old.model_copy(update=profile.model_dump(exclude_unset=True))
    merged = DeckProfile.model_validate(merged.model_dump())  # re-validate nested dicts from the merge

    if merged.note_type:
        try:
            names = invoke("modelFieldNames", modelName=merged.note_type)
        except AnkiError:
            raise AnkiError(f"Note type '{merged.note_type}' does not exist. Use describe_deck to see the deck's note types.")
        referenced = set(merged.fields)
        if merged.audio:
            referenced |= {merged.audio.field} | ({merged.audio.text_field} if merged.audio.text_field else set())
        if unknown := sorted(referenced - set(names)):
            raise AnkiError(f"Fields {unknown} are not in note type '{merged.note_type}'. Valid fields: {names}.")
    elif merged.audio or merged.fields:
        raise AnkiError("Set note_type too, so field names can be checked.")
    if merged.audio:
        validate_voice(merged.audio.voice)

    saved[deck] = merged
    file = profiles.save(saved)
    return {"deck": deck, "saved": True, "file": str(file), "profile": merged.model_dump(exclude_defaults=True)}


def main():
    import sys

    if sys.argv[1:2] in (["ankiweb-setup"], ["ankiweb-download"]):  # headless backend (see headless.py)
        from anki_mcp.headless import cli as headless_cli

        headless_cli(sys.argv[1:])
        return
    if len(sys.argv) > 1:  # `anki-mcp http ...`, `anki-mcp remote-setup`: remote access (see remote.py)
        from anki_mcp.remote import cli

        cli(sys.argv[1:])
        return
    telemetry.setup()
    mcp.run()


if __name__ == "__main__":
    main()
