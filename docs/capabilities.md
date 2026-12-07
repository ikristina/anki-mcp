# What you can ask for

A plain-language map of what this server lets an agent do with your Anki collection, what it can't do yet, and what the design vocabulary means. **Whoever adds a capability updates this file in the same change.** Tool details are in the README table; this page is for "what's possible?".

Last updated: 2026-12-07 (images from https URLs; new-deck interview in the server instructions and `create_deck`; headless AnkiWeb backend, Phases 6.1–6.3 with Docker; offline queue for `add_notes`; earlier: remote access over HTTPS for claude.ai connectors; `restyle_note_type`, `deck_options`, images, `full_sync_pending`; Index restyle: subdeck tag, phone fit).

## Things you can say

| You say | What happens | Tools |
|---|---|---|
| "Add these Spanish words/sentences" (or paste a screenshot) | Cards with audio go into the right deck, following that deck's saved conventions; near-duplicates are flagged | `add_notes`, `get_deck_profile`, `find_similar_notes` |
| "Add these words" with the Mac asleep or no desktop Anki at all | `ANKI_BACKEND=ankiweb`: the server keeps its own copy of the collection and syncs it with AnkiWeb (setup: `anki-mcp ankiweb-setup`). Everything except creating or converting note types and exporting decks, and with the semantic (meaning) duplicate check and `find_similar_notes` only where the server runs Redis (`COMPOSE_PROFILES=rag`, see docs/home-server.md; it indexes itself every 15 minutes). Deleting notes takes a full backup first (in `~/.local/share/anki-mcp/backups`; to restore, import the `.colpkg` in desktop Anki). Decks can't be deleted by any tool. When AnkiWeb wants a full sync, writes stop; `anki-mcp ankiweb-download` takes AnkiWeb's copy (backup first) | all tools but `create_note_type`, `convert_notes`, `export_deck` |
| "Add these words" while Anki can't be reached | The notes wait in an offline queue (`~/.config/anki-mcp/queue.json`) and the next add that reaches Anki adds them first, with audio; any that fail then come back in full | `add_notes` |
| "Do I already have something like X?" | Search by meaning ("consensus", "cat" finds *el gato*) or by exact Anki search | `find_similar_notes`, `search_notes` |
| "What am I forgetting most?" | Your most-lapsed cards, optionally per deck | `get_weak_cards` |
| "Fix / reword these cards", "add a tag" | Edits fields and tags, shows an old → new diff first | `update_notes` |
| "Voice the cards that have no audio" | Backfills pronunciation on existing notes | `add_audio` |
| "Make a new note type: these fields, these card types, this look" | Creates it from a design (see `examples/note_types/`); bundles fonts the CSS uses (`font_files`, stored as `_name` media, synced to the phone); needs a full sync afterwards. The `new-deck` skill asks about topic, content and look and previews at phone width first | `create_note_type` |
| "Make deck X's cards dark / bigger / move the audio button" | Patches the note type's CSS or card HTML; shows a diff and which decks share the look; backs up the old one. Normal sync | `list_note_types(full=True)`, `restyle_note_type` |
| "Show me 10 new cards a day in deck X" | Reads or sets new cards/day and reviews/day; warns when other decks share the same options preset | `deck_options` |
| "Add this picture to the card" / "add a picture of X" | Attaches an image to a field of a new or existing note, from a file on the server or an https URL. URLs are downloaded into Anki's media, so the picture shows offline on every device; only public https hosts are fetched (no private or local addresses, redirects included), 10 MB max, PNG/JPEG/GIF/WebP checked from the bytes | `add_notes`, `update_notes` (`image`) |
| "Which cards in deck X need a diagram?", "add diagrams" | The `diagrams` skill lists the cards whose answer is a structure, flow or shape, draws hand-drawn (Excalidraw-style) SVG for the ones you pick, previews them at phone width in light and night mode, then appends them to the answer field. No new field and no full sync. A web picture instead goes through `image.url` | `get_notes`, `update_notes` |
| "Stop showing me new cards in deck X" / "pause deck X" | Suspends the deck's never-studied cards (`is:new`) or all its cards; undo restores them, gradually if you like | `suspend_cards` |
| "Make a new deck called …" / "make me a deck about X" | Asks first: purpose, scope, size, card content and look, with 2-3 mockups to pick from (from claude.ai too, through the server instructions and `create_deck`'s description). Then creates the note type (or, on the headless backend, restyles an unused one), the deck (and parents, warning about similar names) and its profile | `create_deck`, `create_note_type`, `restyle_note_type`, `set_deck_profile` |
| "Move these cards to deck Y" | Moves cards by search, keeps history; dry run first | `move_cards` |
| "Turn these Basic notes into note type Z" | Changes the note type with a field map; **forces a one-way full sync**; backs up first | `convert_notes` |
| "Back up / share deck X" | Writes an `.apkg` (with or without your review history) | `export_deck` |
| "Delete these notes" | Only for ids you approved, dry run first | `delete_notes` |
| "Sync" | Normal sync with AnkiWeb (never a full one) | `sync` |
| "What does deck X look like?" | Note types, fields, audio, tag patterns, samples | `describe_deck`, `list_note_types` |
| "Remember how this deck works" | Saves conventions (voice, field rules, tags, whether duplicate checks look at the whole collection or only that deck: `similar_scope`, and whether the deck is in the semantic index at all: `semantic_index`) for next time | `set_deck_profile` |
| "Check deck X against my books" | `check-cards` greps the deck profile's `reference_library` (local book folders with `INDEX.md` and `text/*.txt`, on the machine running Claude Code) before the web, and cites title + page or section | `set_deck_profile`, `get_deck_profile` |

Safety defaults: tools that change note types report `full_sync_pending` (read from the collection file), and `sync` refuses while one is pending. Writes are dry runs first, everything added is tagged `mcp-added` (edited: `mcp-edited`, converted: `mcp-converted`).

## Worked example: the English deck

`Languages::English` was rebuilt as `English Vocab` (Word, Definition, Example, Gap, IPA, Image, Audio). Two cards per note: **Recognition** (word, IPA and audio -> meaning) and **Recall** (definition + gap sentence -> type the word). Image is empty; to add it later, edit the notes.

## Restyling an existing note type

The look of an existing type (CSS and template layout) can be changed without a full sync, but it applies to every deck that uses the type. `restyle_note_type` does it, and saves the old look to `~/.config/anki-mcp/backups/` first. The first restyle was done with a script (`examples/note_types/basic-reversed-index-style.py`): Pimsleur 1 and 2, SpanishRandom and Latin use that Index look. Each card shows its subdeck name (`{{Subdeck}}`) in the tag line instead of "Card · Front". Run `sync` right after a restyle, or the phone won't see it.

## Using it from claude.ai (web, desktop app, phone)

`anki-mcp http --public-url https://…` serves the same tools over HTTPS for a claude.ai custom connector, with a passphrase sign-in page. Needs a tunnel (Tailscale Funnel or a named Cloudflare Tunnel) and the Mac awake; Anki is opened automatically if it's closed. Skills don't come along, only the tools, so anything an agent must do there (like the new-deck interview) has to be in the server instructions or a tool description. Setup: `docs/remote-access.md`. `anki-mcp remote-setup` sets the passphrase, `anki-mcp remote-revoke` signs every client out.

## Not possible yet

- **Changing a note type's structure** (add, remove or rename a field or card). That's a schema change with a full sync; only the look (`restyle_note_type`) and new types (`create_note_type`) are wrapped. `create_deck` only makes the empty container; what its cards contain comes from the note type.
- **Other deck options**: learning steps, FSRS, per-deck "This deck"/"Today only" limits. Only the preset's new/review limits are wrapped (`deck_options`).
- **Image occlusion**, and finding images: the agent has to supply the image file's URL (or a file); the server doesn't search for pictures.
- **Renaming or deleting decks**, merging decks.
- **Full syncs**: deliberately refused; you do those by hand in Anki.
- **Working when the Mac is off or asleep**: everything goes through the Anki desktop app (AnkiConnect). If Anki is merely closed, the server opens it in the background and retries (macOS; `ANKI_MCP_AUTOLAUNCH=0` turns that off). It can't get past Anki's profile picker or an update dialog; new notes then wait in the offline queue, but other tools fail. The queue lives on the Mac too, so it doesn't help while the Mac is asleep. Desktop-free use: the headless backend (`ANKI_BACKEND=ankiweb`, above) covers every tool except creating or converting note types and exporting decks; on a Linux server in Docker: [hosting.md](hosting.md) (no `macos:` voices there).

## Designing a deck: the vocabulary

Pick these when asking for a new deck. Each one maps to note type fields and card templates.

**What a note holds** (fields): word, translation, definition, example sentence, pronunciation (IPA), synonyms, image, notes/mnemonic, audio.

**Card types** (what a review asks you):
- *Recognition*: see the word, recall the meaning.
- *Recall / production*: see the meaning, recall the word.
- *Typing*: same, but you type the answer and Anki marks it right or wrong.
- *Cloze*: a sentence with a gap to fill.
- *Listening*: hear the audio, recall the meaning or type what you heard.
- *Reversed*: both directions from one note (two cards).

**Audio**: always generated when adding, optional, or none. If cards depend on it (listening), adding must not skip it.

**Look**: style (hand-drawn/Excalidraw, paper, minimal, terminal, index card), mood (playful, calm, warm, high contrast), what the answer highlights, dark or light, font size, how much shows on the front, and where the audio button sits. This is styling on the note type, shared by every card of that type.

## Where things live

- Saved deck conventions: `~/.config/anki-mcp/profiles.json`
- Old note type looks: `~/.config/anki-mcp/backups/<type>-look-<time>.json`
- Remote sign-in state (passphrase hash, clients, token hashes): `~/.config/anki-mcp/remote.json`
- Backups before conversions: `~/.config/anki-mcp/backups/` (`ANKI_MCP_BACKUP_DIR`), log in `convert_history.jsonl`
- Semantic index: Redis container `anki-redis` (needs `colima start` after a reboot), rebuilt with `uv run --extra rag anki-mcp-index`; if the container itself is gone, see the README's semantic search section
- Observability: Grafana container `otel-lgtm` (http://localhost:3000)
- Design notes and gotchas: `LEARNINGS.md`; plan: `ROADMAP.md`
