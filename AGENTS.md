# AGENTS.md

Instructions for coding agents working on this repo. (Claude Code reads this via `CLAUDE.md`.)

## What this is

An MCP server (Python, stdio) that exposes a local Anki collection to agents through the AnkiConnect add-on (`http://127.0.0.1:8765`). Plus Claude Code skills in `.claude/skills/` that use it.

## Commands

```bash
uv sync                               # install deps
uv run pytest -q                      # unit tests with a fake AnkiConnect; no Anki or network needed (CI runs these)
uv run python scripts/smoke.py        # end-to-end check over stdio; exits non-zero on failure. Needs Anki running
uv run anki-mcp                       # run the server (stdio); normally launched by the agent host, not by hand
uv run python evals/run.py --case es-batch --models haiku   # agent evals via `claude -p` against FakeAnki
```

Run `pytest` after every change to `src/`, and the smoke test too when Anki is available. New tools need unit tests; extend `tests/conftest.py`'s `FakeAnki` when the server starts using a new AnkiConnect action or search term (it raises on unknown ones).

## Layout

- `src/anki_mcp/server.py`: the MCP tools (`list_decks`, `describe_deck`, `list_note_types`, `search_notes`, `find_similar_notes`, `get_notes`, `get_weak_cards`, `add_notes`, `add_audio`, `update_notes`, `delete_notes`, `move_cards`, `convert_notes`, `create_note_type`, `restyle_note_type`, `deck_options`, `suspend_cards`, `create_deck`, `export_deck`, `sync`, `get_deck_profile`, `set_deck_profile`)
- `src/anki_mcp/client.py`: AnkiConnect HTTP client and `AnkiError`
- `src/anki_mcp/profiles.py`: deck profiles, a JSON file at `~/.config/anki-mcp/profiles.json` (`ANKI_MCP_PROFILES` overrides it; tests point it at a tmp dir)
- `examples/profiles.json`: a sample of the maintainer's real profiles (not kept in sync)
- `examples/note_types/`: note type designs for `create_note_type(definition_file=…)`: `english-vocab.json` (paper style, two cards), `sd-estimation.json` (hand-drawn, uses `examples/fonts/Virgil.woff2`, OFL licence beside it), `spanish-pimsleur.json` (warm notebook), `spanish-postcard.json` (airmail postcard), `georgian.json` (calligraphy, typed transliteration + Meaning); `aws-console.json` (CSS + templates per note type for `restyle_note_type`: AWS-console bar and panels) and `yanki-terminal.css` (CSS only), for the ex-Yanki types
- `src/anki_mcp/telemetry.py`: OpenTelemetry spans, metrics and logs (API-only, no-op until `setup()` finds an OTLP endpoint; SDK/exporter in the `otel` extra)
- `src/anki_mcp/rag.py`: optional semantic index (Redis 8 vectors + fastembed, `rag` extra, `anki-mcp-index` entry point). Heavy imports are lazy; only this module's functions may fail when Redis is down, never the existing tools
- `src/anki_mcp/remote.py`: `anki-mcp http` / `remote-setup` / `remote-revoke`: Streamable HTTP + a single-user OAuth authorization server (passphrase login page) for claude.ai connectors. State in `~/.config/anki-mcp/remote.json` (`ANKI_MCP_REMOTE_STATE`). Guide: `docs/remote-access.md`
- `src/anki_mcp/headless.py`: Phase 6 backend, `ANKI_BACKEND=ankiweb`: answers AnkiConnect actions from its own collection copy (`ANKI_MCP_HEADLESS_DIR`) on the official `anki` package (`headless` extra), synced with AnkiWeb; `anki-mcp ankiweb-setup` logs in, `ankiweb-download` recovers from a full-sync stop. Supported actions are in its `_ACTIONS` (writes in `WRITES`); never accepts a full sync
- `src/anki_mcp/tts.py`: free TTS engines selected by voice string: `es-MX` (Google/gTTS), `espeak:la`, `macos:Alice`, `piper:<voice>` (local Piper `.onnx` voices)
- `tests/`: unit tests; `conftest.py` has `FakeAnki`, an in-memory AnkiConnect
- `scripts/smoke.py`: stdio client that asserts on real tool results against the real collection
- `scripts/rag_eval.py`: read-only embedding-model comparison (recall@5, MRR) on query sets derived from the real collection; output in gitignored `evals/retrieval/`
- `scripts/otel_traffic.py`: random read-only/dry-run tool traffic with OTLP export on, to fill Grafana (see docs/observability.md)
- `evals/`: agent evals. `run.py` runs `claude -p` per case in an isolated temp dir and scores the tool calls (`cases.py`); `fake_server.py` (the server on `FakeAnki`) is the only MCP server it loads. `--rescore` re-applies changed checks to stored runs. Results: `docs/evals.md`
- `.claude/skills/`: `flashcards` (any topic, straight to Anki), `check-cards` (fact-checks technical cards in a forked context with web sources, reports only), `language-cards` (vocab + audio), `diagrams` (finds cards that need a diagram, draws hand-drawn inline SVG into the answer field, recipe in its `svg.md`), `pictures` (real pictures from the web, mostly Wikimedia Commons via `image.url`, for non-technical cards; on by default for new decks) and `new-deck` (interview about topic, content and look, phone preview, then create; style recipes in its `styles.md`)
- `docs/capabilities.md`: what the user can ask for, what isn't possible yet, design vocabulary. **Update it in the same change as any new or changed tool.**
- `LEARNINGS.md`: design notes and gotchas. **Append to it** whenever you learn something non-obvious.
- `CHANGELOG.md`: user-visible changes, newest first. **Add an entry under `## Unreleased`** in the same change as any new tool, behavior change or fix.
- `docs/remote-from-phone.md`: using the server from a phone via Claude Code Remote Control (Mac setup + daily flow)
- `docs/building-a-tts-voice.md`: making a TTS voice for a language with no good free one (the Latin Piper voice + a general recipe)
- `docs/observability.md`: OpenTelemetry how-to (viewing anki-mcp's telemetry; adding OTel to any MCP server)
- `ROADMAP.md`: planned headless / AnkiWeb-sync work
- `Dockerfile`, `compose.yaml`, `deploy/serve.json`: the headless backend behind `anki-mcp http` on Linux, with a Tailscale Funnel container sharing its network. Guide: `docs/hosting.md`; on an old laptop with Ubuntu, plus moving off a cloud VM and the optional semantic index (`COMPOSE_PROFILES=rag`): `docs/home-server.md`
- `docs/phase-6-spike.md`: Phase 6.0 research (official `anki` package vs fastanki, AnkiWeb terms, the spike plan)

## Rules

- **MCP Python SDK is 2.x**: `from mcp.server.mcpserver import MCPServer`, not v1's `FastMCP`. Check the installed package source before copying examples from the web.
- Errors meant for the model must raise `AnkiError` (a `ToolError` subclass). Any other exception reaches the model only as a generic "Error executing tool", and the message is lost.
- Error messages say what went wrong **and** what to do next (e.g. list similar deck names).
- Keep results compact: paginate, strip HTML, truncate previews. The real collection has ~14k notes.
- Never print to stdout in the server (stdout carries the protocol). Log to stderr.
- **Never write to the user's real collection in tests.** Use `dry_run=True`. `delete_notes` exists (dry run by default), but call it only when the user asks to delete, and only for ids they approved; it is deliberately left out of the skills' `allowed-tools`.
- **`convert_notes` forces a one-way full sync.** Never call it with `dry_run=False` unless the user asked for a conversion, agreed to the plan and said every device is synced. The tool enforces the backup, trial batch and confirmation; don't try to get around them. Like `delete_notes`, it stays out of the skills' `allowed-tools`. `create_note_type` is the same kind of change (a schema change, most likely a full sync): dry run, show the plan, confirm that devices are synced, then create.
- **Remote access must stay authenticated.** `anki-mcp http` refuses to start without a passphrase and only binds 127.0.0.1; don't add a no-auth mode or bind 0.0.0.0. Tokens are stored hashed.
- **No tool deletes decks, and none may be added** (the maintainer's decision, 2026-12-01). A deleted deck takes its cards and review history with it, and with the headless backend it reaches AnkiWeb and the phone within seconds. `tests/test_server.py` fails if a deck-deletion call appears in `src/`.
- TTS wrappers must fail loudly on unsupported voices. Google's `la` and unknown macOS voices silently produce wrong audio, so they are rejected explicitly.
- Deck-specific conventions (deck names, voices, field rules) belong in deck profiles, not in skills or server code.
- Tool descriptions and `Field` descriptions are the model's only documentation. Update them with any behavior change.
