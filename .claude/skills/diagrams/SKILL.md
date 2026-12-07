---
name: diagrams
description: Add diagrams to technical flashcards: hand-drawn (Excalidraw-style) inline SVG, or a picture from the web. Use when the user asks for diagrams or pictures on cards, asks which cards in a deck would benefit from one, or when `flashcards` or `new-deck` is writing technical cards whose answer is a structure, flow or shape. Invocable as /diagrams <deck, note ids or Anki search>.
allowed-tools: mcp__anki__list_decks, mcp__anki__search_notes, mcp__anki__get_notes, mcp__anki__get_deck_profile, mcp__anki__update_notes, mcp__anki__add_notes, Read, Write, AskUserQuestion
---

# Diagrams on cards

What to look at: `$ARGUMENTS` (note ids, a deck name, or an Anki search such as `deck:Go added:7`). Called from
`flashcards` or `new-deck`, the cards are the ones being written, not yet in Anki: skip step 1 and triage those.

## Where a diagram goes

Inline `<svg>` appended to the **answer field** (`Back`, or the field the deck profile says holds the answer),
inside `<div class="diagram">`. No new field, no note type change, no full sync, no media file. It reaches the
phone through normal sync, and it works on both servers (`anki` and `anki-remote`), because it is field text.
Exceptions:
- The note type already has an `Image` or `Diagram` field: use that.
- The card asks to name what is drawn ("which pattern is this?"): the diagram is the question, so it goes on the front.

## 1. Get the cards

`search_notes` (a deck name becomes `"deck:<name>"`), then `get_notes(raw=True)` in batches of 50. Skip notes whose
answer already has `<svg` or `<img`. Call `get_deck_profile` for the deck: its field descriptions name the answer field.

## 2. Triage

A diagram earns its place when the answer is a **shape**:
- components and arrows: architecture, request path, data flow, replication
- a sequence over time: handshake, protocol, retry with backoff, two-phase commit
- states and transitions: lifecycle, circuit breaker, TCP states
- a data structure: tree, heap, hash table buckets, B-tree page, linked list, ring buffer
- a layout or comparison in space: memory layout, consistent-hash ring, sharding, before/after

A definition, a number, a single fact or a word stays text. Expect most cards in a deck to stay text.

Show one table, best candidates first:

| note id | front (short) | diagram idea | kind (drawn / web) |
|---|---|---|---|

`drawn` is the default. `web` fits when the real thing beats a sketch: a photo, a screenshot of a UI, a well-known
figure from official docs. Ask the user which ids to do (all, the top N, or a list).

Done when the user has picked the notes.

## 3. Draw

- **drawn**: write the SVG by the recipe in [svg.md](svg.md).
- **web**: find the image with `WebSearch`/`WebFetch` and take the image file's own https URL (e.g.
  `upload.wikimedia.org/...`), not the page around it. To check that it shows what the card needs, download it with
  `curl -L -o` into its own new folder in the scratchpad and `Read` it. Attach it with `update_notes`' `image`
  (`{"field": ..., "url": ...}`); the server downloads it into Anki's media, on both servers.

## 4. Preview

Write one HTML file in the scratchpad: for each note, its answer field with the new diagram, at 375px wide, in light
(`<div class="card">`) and night (`<div class="card nightMode">`, dark background, light text). Include the note
type's CSS (from `list_note_types` or the deck's design file in `examples/note_types/`) so fonts and colours match.
In the night copy, add `-n` to every `id` and `url(#…)`: with duplicate ids the night arrows take the light markers.
Render it with headless Chrome (`--headless=new --screenshot=<png> --window-size=780,<h> file://<html>`) and `Read`
the PNG; fix overlaps and cut-off labels before showing it. Give the user the file's full absolute path.

Done when the user says the diagrams are right. Each change request means a new preview.

## 5. Write

`update_notes` with the answer field's full new value (the old raw value + the diagram), dry run first, then
`dry_run=False`. One call per 50 notes. New cards from `flashcards`/`new-deck` carry the diagram in the field
they are added with. Report which notes got a diagram.
