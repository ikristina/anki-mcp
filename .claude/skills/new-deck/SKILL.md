---
name: new-deck
description: Design and create a new Anki deck or restyle one: interview on topic, content and look, phone-width preview, then note type, deck and profile, plus pictures or diagrams.
allowed-tools: mcp__anki__list_decks, mcp__anki__describe_deck, mcp__anki__list_note_types, mcp__anki__get_notes, mcp__anki__search_notes, mcp__anki__get_deck_profile, mcp__anki__set_deck_profile, mcp__anki__create_deck
---

# New deck: interview, preview, create

The user decides by picking options, so every question goes through AskUserQuestion: 2–4 concrete options each,
the recommended one first. Ask one round per step, up to 4 questions per round. Skip a question the request already
answers.

## 1. The topic

Call `mcp__anki__list_decks` (does the deck or a near-duplicate exist?) and `mcp__anki__list_note_types` (could an
existing type already fit?).

Then ask what would change the cards for **this** subject. Language decks: hand the content side to `language-cards`
conventions (direction, audio, typing, example sentences) and go straight to step 3. For any other subject, ask about
scope, emphasis and purpose, in the subject's own terms. Examples:

| Subject | Questions worth asking |
|---|---|
| History | Which period and region? Dates-heavy or causes and culture? Events, people or both? |
| Geography | Capitals, flags, maps or physical features? Which continents? |
| Science / medicine | Definitions, mechanisms, formulas or diagrams? Exam syllabus or general? |
| Art / music | Recognise works from images or audio? Artist, period, movement? |
| Technical / interview prep | Numbers to estimate with, concepts, or trade-offs? |

Always ask the **goal** (an exam on a date, interview prep, curiosity) and the **depth** (a few dozen key cards or
broad coverage); they set how much each card holds.

Done when you can say in one sentence what a card asks and what its answer contains.

## 2. The content

Propose fields and card types from that sentence, using the vocabulary in `docs/capabilities.md` ("Designing a deck").
Ask only where there's a real choice: one direction or both, typing, an image field, a short "why / context" line on
the back. Pictures and diagrams are on by default (the user wants them on every deck where they fit), so don't ask: technical
cards whose answer is a structure or flow get a drawn diagram (the `diagrams` skill, inline in the answer field), and
other decks get real pictures such as maps, flags, places and artworks (the `pictures` skill, via `image.url`). Put
that rule in the profile in step 5. Plain front/back is a fine answer; then the new note type just has `Front` and `Back`.

Done when fields and card templates are fixed.

## 3. The look

Ask about **mood and style**, not font sizes. Read [styles.md](styles.md) for the style recipes and the questions.

## 4. Preview

Write a preview HTML file in the scratchpad: the CSS, then 2 sample cards rendered with the templates (one typical,
one the longest the deck will have), in light and night mode, each at 375px width (phone) and 700px (desktop). Give
the user its full absolute path to open in a browser. Check for horizontal scroll and for a back taller than about
650px at 375px; if there is either, shrink spacing in a `@media (max-width: 480px)` rule.

Done when the user says the look is right. Each change request means a new preview.

## 5. Create

1. Write the definition JSON (name, fields, templates, css, optional `font_files`) in the scratchpad and call
   `mcp__anki__create_note_type` with `definition_file`, dry run. Show the plan. If it returns `backend_unsupported`
   (headless AnkiWeb backend), restyle an unused note type with the same fields instead (`restyle_note_type`, normal
   sync), and put the HTML for extra parts (labels, source line) inside the fields.
2. Adding a note type forces a one-way full sync: ask the user to sync the phone and desktop first. Once they confirm,
   call it again with `dry_run=False, confirm_all_devices_synced=True`, then pass on its `next` steps.
3. `mcp__anki__create_deck`, then `mcp__anki__set_deck_profile` with the note type, field descriptions, tags and the
   conventions from steps 1–2, so later card adding follows them.
4. Existing notes that should move to the new type go through `convert_notes`, only after the user agreed to that
   plan; it enforces its own backup and trial batch. If the deck holds technical facts, then offer to fact-check its
   notes with the `check-cards` skill, and to look for cards that would benefit from a diagram with the `diagrams` skill.

5. Add the cards, then run the `pictures` triage (non-technical cards) and the `diagrams` triage (technical cards)
   on them, and attach what fits in the same `add_notes` call or right after with `update_notes`.

Done when the note type, deck, profile and cards (with their pictures or diagrams) exist and the user knows which
manual sync steps remain.
