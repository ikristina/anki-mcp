# Changelog

Notable changes to anki-mcp, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). There are no releases yet (the package version is still 0.1.0), so entries are grouped by date.

## Unreleased

### Added
- **`pictures` skill** (`/pictures <deck, ids or search>`): triages non-technical cards whose answer is a map, flag, place, artwork, artefact or document, finds the image on Wikimedia Commons through its API (`thumburl`, a PNG render even for SVG files) and attaches it with `image.url`. No photos of real people. In claude.ai, where the sandbox can't reach Commons, it reads the API through a browser tool. First used on the Indigenous Peoples of Canada deck: five maps and the Métis flag.
- **Pictures on every new deck, without asking.** `new-deck` runs `pictures` (or `diagrams`, for technical cards) on the cards it adds, and so do the server instructions and `create_deck`'s description (step 6), which are what reaches claude.ai.
- `scripts/package_skills.sh`: zips each skill into `dist/skills/<name>.skill` for upload under claude.ai's Customize > Skills, dropping `allowed-tools` (its `mcp__anki__*` names don't match claude.ai's connector name) and refusing descriptions over 200 characters.

### Changed
- Every skill description is now 200 characters or less, claude.ai's limit for uploaded skills.
- **`diagrams` skill** (`/diagrams <deck, ids or search>`): lists the cards whose answer is a structure, flow or shape, draws Excalidraw-style inline SVG for the ones you pick (recipe in its `svg.md`), previews them at 375px in light and night mode, then appends them to the answer field with `update_notes`. The SVG uses `currentColor` and the deck's font, so it follows night mode; it needs no new field, no schema change and no media upload, so it works on `anki-remote` too. Web pictures go through `image.url`. `flashcards` draws one when writing such cards, and `new-deck` asks about diagrams for technical decks. First used on the Observability deck: 16 diagrams, plus Virgil's `@font-face` in `Ex-Yanki - Basic`'s CSS.

### Fixed
- **New decks start with questions over claude.ai too.** The `new-deck` interview lived only in a Claude Code skill, and skills don't reach claude.ai connectors, so a request for a deck went straight to cards. The server instructions and `create_deck`'s description now carry the steps: ask about purpose, scope, size, card content and look (with options), show 2-3 mockups at phone width, then create the note type, deck and profile.
- `create_note_type` with the headless backend (`ANKI_BACKEND=ankiweb`) no longer passes its dry run and then fails: the dry run returns `backend_unsupported` with the way out (restyle an unused note type with the same fields, or use desktop Anki), and the real run refuses with the same message.

### Removed
- **Yanki (Obsidian) support.** The user stopped syncing cards from Obsidian and renamed the `Yanki - Basic` note type, so those decks are ordinary Anki decks now. `list_decks` and `describe_deck` no longer report `source`; `add_notes`, `update_notes`, `delete_notes`, `move_cards`, `convert_notes`, `add_audio` and `restyle_note_type` no longer treat `Yanki - …` notes specially; `suspend_cards` drops `yanki_cards`. The `flashcards` skill adds every card to Anki. The eval Obsidian stub and its four cases are gone (one new case, `tech-go`, adds a Go card through `add_notes`).

### Changed
- `update_notes`' dry-run diff shows the part of a field that changed. Values over 300 characters lose their common prefix and suffix (40 characters of context kept on each side, cuts marked `…`), so notes that start with long identical HTML (such as old Yanki imports) no longer show matching old and new previews.
- **Semantic index on the headless server.** With `COMPOSE_PROFILES=rag` and `ANKI_MCP_REDIS_URL=redis://redis:6379` in `.env`, Compose starts a Redis container and `anki-mcp http` indexes its own collection copy in the background every 15 minutes, so `find_similar_notes` and `add_notes`'s similar-meaning warning work with the Mac off. The image now includes the `rag` extra; without those two settings nothing changes. Guide: [docs/home-server.md](docs/home-server.md#7-semantic-search-optional).
- `restyle_note_type` accepts CSS-only edits on Yanki note types (`Yanki - Basic`, …), so Obsidian-synced cards can get a new look; their templates stay refused. Yanki's sync keeps the CSS (only its `yanki style` command resets it).
- `update_notes` lets a `[sound:]` tag move to another field of the same note (e.g. from `Back` into a new `Audio` field); removing it from the note is still refused.

### Added
- **Images from a URL.** `image` on `add_notes` and `update_notes` takes `url` as well as `path`: the server downloads the picture and stores it in Anki's media, so it works from claude.ai (where the agent has no file on the server) and shows offline on the phone. Only https to public addresses, checked again on every redirect, so the server can't be pointed at the home network; at most 10 MB; the type (PNG, JPEG, GIF, WebP) comes from the bytes, not the Content-Type header.
- Deck profile key `reference_library`: absolute paths of local book folders (an `INDEX.md` plus `text/*.txt` with `=== page N ===` or `=== section N: <title> ===` markers). `check-cards` reads the deck's profile and, if set, greps those books before the web, citing title and page or section; a library passage counts as an opened source. The paths are on the machine running Claude Code, so the server stores them without checking.
- **`check-cards` skill.** Fact-checks technical cards already in Anki against primary sources (official docs, specs, source code). It runs in a forked context, so it never sees the session that wrote the cards, and it only reports: one verdict per note, plus correction text and a source. `flashcards` offers it after adding technical cards, and `new-deck` offers it after moving notes into a technical deck. The `flashcards` skill's pointer to a `verified-flashcards` skill that never existed is gone.
- Eval case `check-go` for `check-cards`: four Go cards, two of them false, checked with web tools allowed. `evals/run.py` takes `"web": True` per case, and its isolation check now expects `new-deck` and `check-cards`. `check-cards` now requires `get_notes` and an opened source for every `ok`/`wrong` verdict, after the first eval run answered from memory.
- **`new-deck` skill**: designs a new deck by asking about the subject (for history: period, dates or culture; for any deck: goal and depth), the card content and the look (style and mood, e.g. hand-drawn Excalidraw), previews the cards at phone width, then creates the note type, deck and profile.
- Example designs in `examples/note_types/`: `spanish-pimsleur.json`, `spanish-postcard.json`, `georgian.json`, `aws-console.json` (restyle for four existing types), and `yanki-terminal.css` (CSS for the Yanki types).
- `create_note_type` takes `font_files` (or `font_files` in the definition file): fonts are stored in Anki's media as `_<name>` and sync to the phone. Bundled: the Virgil hand-drawn font (OFL) and the `SD Estimation` design in `examples/note_types/sd-estimation.json`.
- **Headless backend, Phase 6.3: Docker.** A `Dockerfile` and `compose.yaml` run the headless backend behind `anki-mcp http` on any Linux box with Docker, reached through a Tailscale Funnel container that shares its network (the server still binds only `127.0.0.1`). The image has eSpeak, ffmpeg and Piper. Guide: [docs/hosting.md](docs/hosting.md).
- Audio for `espeak:` and `piper:` voices works on Linux: without macOS's `afconvert`, it is compressed to m4a with `ffmpeg`.
- **Headless backend, Phase 6.2: editing.** With `ANKI_BACKEND=ankiweb`, `update_notes`, `add_audio`, `delete_notes`, `move_cards`, `suspend_cards`, `deck_options` and `restyle_note_type` now work too. The sync after writes waits 3 s for the burst to end (one sync per batch, plus one at exit). Before `delete_notes` it always takes a fresh full backup (other writes use Anki's 30-minute backup interval). No tool can delete a deck, on either backend; a test enforces it. `anki-mcp ankiweb-download` replaces the server's copy with AnkiWeb's after a full-sync stop, with a backup first. Creating or converting note types and `export_deck` still need desktop Anki.
- **Headless backend (Phase 6.1), without the Anki desktop app**: with `ANKI_BACKEND=ankiweb`, the server keeps its own copy of the collection (`~/.local/share/anki-mcp`, `ANKI_MCP_HEADLESS_DIR` overrides it) and syncs it with AnkiWeb through the official `anki` package (`headless` extra). `anki-mcp ankiweb-setup` logs in once (only the sync key is stored, mode 600, in `~/.config/anki-mcp/ankiweb.json`) and downloads the collection. Reads, `add_notes` (with audio), `create_deck` and `sync` work; edits, moves, note types and deck options still need desktop Anki. It syncs before reads (every 5 minutes at most) and before and after each write, makes Anki's own backup before writes, and never accepts a full sync: writes stop until the user resolves it in an official app. AnkiWeb's terms only name the official apps, see [docs/phase-6-spike.md](docs/phase-6-spike.md).
- **Offline queue for `add_notes`**: when Anki can't be reached, the notes are saved to `~/.config/anki-mcp/queue.json` (`ANKI_MCP_QUEUE` overrides it) with status `queued` instead of failing. The next `add_notes` call that reaches Anki adds them first (with audio) and reports them under `queue`; a queued note that fails then comes back in full. Dry runs are never queued.
- Evals: six cases for the offline queue, `move_cards`, `create_note_type`, `restyle_note_type` and `deck_options` (results in [docs/evals.md](docs/evals.md)).
- **Anki opens itself**: when AnkiConnect can't be reached on macOS, the server runs `open -g -a Anki` (in the background), waits up to 60 s for AnkiConnect and retries the call. Turn it off with `ANKI_MCP_AUTOLAUNCH=0`; `ANKI_MCP_ANKI_APP` names a different app. It never relaunches more than once in 2 minutes.
- **Remote access for claude.ai** (web, desktop and mobile apps): `anki-mcp http --public-url https://…` serves the same tools over Streamable HTTP. A built-in single-user OAuth sign-in comes with it: dynamic client registration, PKCE, a passphrase login page, 1-hour access tokens and 90-day rotating refresh tokens, stored only as hashes. `anki-mcp remote-setup` sets the passphrase, and `anki-mcp remote-revoke` signs every client out. Reached through Tailscale Funnel or a named Cloudflare Tunnel. Guide: [docs/remote-access.md](docs/remote-access.md).
- `CHANGELOG.md`.

### Fixed
- Headless backend: `add_notes` no longer reports a skipped semantic check and suggests installing the `rag` extra (the index mirrors desktop Anki, not the server's copy); its result now says the notes sync to AnkiWeb by themselves within seconds. Before, Claude told the user nothing had synced.
- Saving a deck profile no longer turns a symlinked `profiles.json` (e.g. one shared by two computers through Google Drive) into a plain file: the save follows the link.
- A dry run of `add_notes` with Anki unreachable now says that `dry_run=False` queues the notes. Before, a skill that always dry-runs first never reached the queue.
- `move_cards` says to dry-run first even when the user waived confirmation (evals: 4 of 6 runs skipped it).
- Anki wasn't opened automatically during the first 2 minutes after the computer started: the "opened moments ago" guard compared against boot time instead of "never opened".
- The login page's Content-Security-Policy blocked the redirect back to claude.ai after the passphrase was accepted, so the retry showed "sign-in link expired". `form-action` now allows the client's callback origin.

## 2026-11-25

### Changed
- Index card style: each card shows its subdeck name, and it fits on phones (no sideways scrolling, card no longer sits too low). The back repeats the front, so nothing jumps when the answer is revealed.

## 2026-11-23

### Added
- `find_similar_notes`: search the collection by meaning, using an optional semantic index (Redis vectors and fastembed, `anki-mcp-index`).
- `add_notes` warns about near-duplicates, both the same word (apart from article, case or accents) and similar meaning. Deck profiles can limit the check to the deck itself with `similar_scope: "deck"`.
- `move_cards` and `convert_notes`: change a note's type with a field mapping. Every conversion takes a backup, runs a trial batch and asks for confirmation first.
- `create_note_type` (from a definition file, such as `examples/note_types/english-vocab.json`) and `suspend_cards`.
- Index style script for restyling an existing note type (`examples/note_types/basic-reversed-index-style.py`).
- `docs/capabilities.md`: what you can ask for and what isn't possible yet.

### Changed
- `sync` reports honestly that it only *requests* a sync, and explains the full-sync dialog.

## 2026-11-16

### Added
- `delete_notes`: delete notes by explicit id. Dry run by default, and it refuses Yanki notes.

## 2026-10-22

### Added
- TTS: `edge:<voice>` engine (Microsoft neural voices through edge-tts), and `random:<voice>,<voice>`, which picks one voice per note.

## 2026-10-07

### Added
- `export_deck`: write a deck, with its subdecks and media, to an `.apkg`.

## 2026-10-06

### Added
- `create_deck`: create an empty deck and its parents, and warn about similar existing names.

## 2026-10-01 – 2026-10-02

### Added
- `add_audio`: `replace=True` and per-note `texts`, to re-voice a deck.
- `scripts/example_audio.py`: tap-to-play audio for example sentences.

## 2026-09-30

### Added
- TTS: `piper:<voice>` engine (local neural voices), used for Latin.
- Agent evals: a `claude -p` suite against FakeAnki and an Obsidian stub ([docs/evals.md](docs/evals.md)).
- Guide to building a TTS voice ([docs/building-a-tts-voice.md](docs/building-a-tts-voice.md)).

### Changed
- `add_notes` takes an omitted note type and tags from the deck profile, and rejects unknown keys with a message saying how to fix them.
- A parent deck made only of Yanki subdecks counts as `yanki`.
- The `flashcards` skill writes Yanki cards through `obsidian_create_note`.

## 2026-09-27 – 2026-09-29

### Added
- First release of the MCP server over AnkiConnect: `list_decks`, `search_notes`, `get_notes`, `get_weak_cards`, `add_notes` with generated audio.
- `describe_deck`, with fuzzy deck-name suggestions.
- `add_audio`, with `cloze_only` for voicing only the cloze word.
- `list_note_types`, plus `update_notes` and `get_notes(raw=True)` for tidying notes added on the phone.
- Deck profiles: saved per-deck conventions (`get_deck_profile` / `set_deck_profile`).
- `sync` tool and the phone / Remote Control guide.
- OpenTelemetry traces, metrics and logs.
- Unit tests with a fake AnkiConnect, and CI. MIT license, AGENTS.md.
