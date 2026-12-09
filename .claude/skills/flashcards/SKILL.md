---
name: flashcards
description: Create flashcards in Anki. Use when the user asks to make, add or save flashcards or Anki cards, or to turn notes, a solution or a conversation into cards.
---

# Flashcards

Foreign-language vocabulary/expressions → follow the `language-cards` skill instead (it handles audio).

## 1. Pick the deck

Call `mcp__anki__list_decks` and use the deck the user named, or the closest existing one. No suitable deck? Ask the
user which existing deck, don't invent one.

## 2. Add the cards

- One `add_notes` call for the whole batch; run with `dry_run: true` first when deck or fields are uncertain.
- Default note type `Basic` (`Front`/`Back`). For other note types, check fields via `search_notes` on the deck.
- A picture helps (a map, a flag, a place, an artwork): follow the `pictures` skill and put it in the note's `image`
  (`{"field": ..., "url": <image file URL>}`, or `"path"` for a local file).
- Technical cards whose answer is a structure, flow or shape (architecture, protocol, states, a data structure) get a
  hand-drawn diagram: follow the `diagrams` skill's triage and recipe, and add it in the same `add_notes` call.

## 3. Card quality

Based on Woźniak's "Twenty rules of formulating knowledge":
- Understand first, then memorize: don't card something the user can't yet explain, and card the basics before details.
- One fact or decision per card (minimum information); the question must be answerable without seeing the source.
- No lists or sets on one card ("name the 5 …"): one card per item, or a cloze per item in a sentence that gives them an order.
- Cloze deletion turns a sentence or definition into a card quickly; keep each gap short.
- Similar items get mixed up (interference): add the context that tells them apart (the "when/why not" next to the "what").
- Word it as short as it can be while still unambiguous; tie it to the user's own context or example where one exists.
- Redundancy is fine: asking the same fact from two directions is useful.
- Facts that change or are disputed get a source and date (`(Redis 8, 2025)`).
- Show the user the cards you created and which deck they went to.

## 4. Offer a fact check

If any added card makes a technical claim (a number, a default, a complexity, a version, "X does Y"), end by asking
whether to fact-check them with the `check-cards` skill, and give their note ids. It runs in a fresh context with web
sources, because the session that wrote a card tends to confirm its own mistakes. If the user says yes, invoke
`check-cards` with the note ids. Show its report, and apply its corrections with `update_notes` only after the user agrees.
Don't offer it for cards that only restate the user's own notes or decisions.
