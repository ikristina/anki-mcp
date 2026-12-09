---
name: pictures
description: Add real pictures (maps, flags, places, artworks, documents) from the web to Anki cards. Use for non-technical decks, when asked for images on cards, and whenever a new deck is created.
allowed-tools: mcp__anki__list_decks, mcp__anki__search_notes, mcp__anki__get_notes, mcp__anki__get_deck_profile, mcp__anki__update_notes, mcp__anki__add_notes, WebSearch, WebFetch, Bash, Read, AskUserQuestion
---

# Pictures on cards

What to look at: `$ARGUMENTS` (note ids, a deck name, or an Anki search such as `deck:History added:7`). Called from
`new-deck` or `flashcards`, the cards are the ones being written, not yet in Anki: skip step 1 and triage those.

The user wants pictures on every new deck where they fit, so don't ask whether to add them. Decks are personal, so
licensing doesn't matter: pick the clearest picture. Technical cards whose answer is a structure, flow or shape get a
drawn diagram from the `diagrams` skill instead.

## Where a picture goes

`image` on `add_notes` / `update_notes` with a `url`: the server downloads the file into Anki's media (PNG, JPEG, GIF
or WebP, up to 10 MB), so it shows offline on the phone and works on both servers. It goes in the note type's `Image`
field if there is one, otherwise in the answer field (it lands after the existing content, below the source line).
When the card asks to name what is shown ("which flag is this?"), the picture is the question and goes on the front.

## 1. Get the cards

`search_notes` (a deck name becomes `"deck:<name>"`), then `get_notes(raw=True)` in batches of 50. Skip notes whose
answer already has `<img` or `<svg`. Call `get_deck_profile`: its field descriptions name the answer field.

## 2. Triage

A picture earns its place when seeing it beats reading:
- a map: a territory, treaty area, region, route, or where a place is
- a flag, coat of arms or symbol
- a place, building or landscape
- an artwork, artefact or document (manuscript, treaty, poster)
- a plant, animal or object

Dates, numbers, definitions, rulings and abstract ideas stay text. No photos of real people. One picture per card; one
picture can serve two cards (a treaty map on the treaty card and the territory card). Expect 10-25% of a history or
culture deck to get one.

Show one table, best candidates first:

| note id | front (short) | picture idea |
|---|---|---|

Up to about 8 candidates: go ahead with all of them. More: ask which (all, the top N, or a list).

## 3. Find the image file's URL

Wikimedia Commons first: stable URLs, and it has maps and flags of nearly everything.
- Search: `https://commons.wikimedia.org/w/api.php?action=query&generator=search&gsrsearch=<terms>&gsrnamespace=6&gsrlimit=8&prop=imageinfo&iiprop=url&iiurlwidth=900&format=json`
- Known names: `https://commons.wikimedia.org/w/api.php?action=query&titles=File:A.svg|File:B.png&prop=imageinfo&iiprop=url&iiurlwidth=900&format=json`
  (a missing file comes back with `"missing"`)
- Use `thumburl` without its `?utm_...` query. It is a PNG render, also for SVG files, which Anki media can't take.
- Read each result's title: search returns near misses (a "treaty map" of Europe for a Canadian treaty).

How to reach the API: `curl` from the shell in Claude Code. In claude.ai chat the sandbox shell is blocked and
WebFetch's summaries drop image URLs, so open the API URL in a browser tool (the built-in browser or Chrome) and read
the page text. Other sources (government sites, museums) are fine when Commons has nothing; take the image file's own
URL, not the page around it.

Check that it shows what the card needs: in Claude Code, `curl -L -o` it into its own new scratchpad folder and `Read`
it; elsewhere, go by the file title and its Commons description page.

## 4. Show the picks

List card → file title before writing. Inside `new-deck`, the pictures go into its preview too. In Claude Code, an
existing deck gets a preview like `diagrams` step 4 (`<img src=...>` in the answer at 375px, light and night).

## 5. Write

New cards: put `image` on each note in the same `add_notes` call. Existing cards: `update_notes` with `image`
(`{"field": ..., "url": ...}`); a field that already shows that picture is skipped. One call per 50 notes. Report
which cards got which picture, and which candidates found nothing usable.
