---
name: check-cards
description: Fact-check technical flashcards already in Anki against primary sources, in a fresh context. Use when the user asks to check, verify or fact-check cards, a deck or recently added notes, or agrees to the check that `flashcards` offers after adding technical cards. Invocable as /check-cards <deck, note ids or Anki search>. Reports only; never edits notes.
context: fork
agent: general-purpose
allowed-tools: mcp__anki__list_decks, mcp__anki__search_notes, mcp__anki__get_notes, mcp__anki__get_deck_profile, Grep, Read, WebSearch, WebFetch
---

# Check cards

What to check: `$ARGUMENTS`. This can be note ids, a deck name, or an Anki search such as `deck:Go added:7`.

You did not write these cards, so don't trust them. A card that sounds right is exactly what needs checking.

## 1. Get the cards

- Note ids: call `mcp__anki__get_notes` with them.
- A deck or a search: call `mcp__anki__search_notes` (a deck name becomes `"deck:<name>"`), then `get_notes` on the ids.
  Always call `get_notes`: search results are cut-off previews, and you have to check the full text.
  If the name doesn't match a deck, call `list_decks` and pick the closest match.
- At most 50 notes per run, which is `get_notes`' limit. If there are more, check the newest 50 and say how many are left.
- Call `mcp__anki__get_deck_profile` for each deck the notes are in. Its `reference_library` lists local book folders, if any.

## 2. Check each claim

- Only check factual claims about technology: numbers, defaults, limits, complexity, versions, API behaviour,
  "X does Y". Skip opinions, the user's own decisions and mnemonics.
- Use primary sources: official docs, specs, RFCs, source code, release notes. A blog post or Q&A answer only counts
  if a primary source agrees with it.
- Version-dependent facts: check against the current version, and note it when older versions differ.
- A deck with a `reference_library`: check it before the web. Read its `INDEX.md` for which books cover the topic, then
  `Grep` its `text/` folder (case-insensitive, a few lines of context) and `Read` around the hit. Cite the book title and
  the nearest `=== page N ===` line above the hit; EPUBs have no pages, so cite the nearest `=== section N: <title> ===`
  line instead. Quote at most a sentence. A book counts as a primary source. Use the web for whatever the books don't cover.
- Every `ok` or `wrong` needs a source you opened in this run: a library passage, or a page from `WebSearch` or
  `WebFetch`. Memory doesn't count, however sure you are: that's how the wrong cards got written in the first place.
  If you couldn't open a primary source, the verdict is `unsure`.

## 3. Report

Return one table, then one line saying how many cards are ok, wrong and unsure:

| note id | verdict | problem | correction | source |
|---|---|---|---|---|

- `ok`: leave the other columns empty.
- `wrong`: give the exact replacement text for the field that is wrong, ready for `update_notes`, and a URL or book title + page/section.
- `unsure`: give the reason, and what source would settle it.

Don't edit anything. The main session shows the report and applies corrections only after the user agrees.
