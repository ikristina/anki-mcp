# Phase 6.0: can the server work without the Anki desktop app?

Research done 2026-11-30, before the hands-on spike. Sources are linked; the spike itself hasn't been run.

## The decision

Today every tool goes through the Anki desktop app (AnkiConnect), so **the Mac must be awake**. Phase 6 would let the
server keep its own copy of the collection and sync it with AnkiWeb directly, so it works with the Mac asleep, or
from a Linux server.

The catch: **AnkiWeb's terms say only the official apps may sync** ([terms](https://ankiweb.net/account/terms), last
updated 2018-10-17):

> "You may access AnkiWeb directly through your browser, and through the synchronization functionality incorporated
> into the approved clients (Anki, AnkiMobile, AnkiDroid, and AnkiUniversal). Because other clients can cause
> problems, AnkiWeb does not currently allow access from browser extensions or other third-party clients. Instead,
> please use AnkiConnect… we reserve the right to suspend or remove your access to the service at our sole discretion."

Choose one:

| | What happens | Risk |
|---|---|---|
| **A. Go** | Spend about a day on the spike below with a **throwaway** AnkiWeb account. If it works, build Phase 6 on the official `anki` package. | Grey area under the terms: the package runs Anki's own sync code, but a headless server isn't one of the named apps. Your real account could be suspended once the server syncs it. |
| **B. No-go** | Stop Phase 6. The phone story stays Phase 4 (remote connector) plus Phase 5 (offline queue): it works while the Mac is awake. | None. |
| **C. Self-hosted sync** | Run Anki's own sync server (`python -m anki.syncserver`, in the same package) and point the desktop, the phone apps and anki-mcp at it instead of AnkiWeb. | Not against AnkiWeb's terms, since AnkiWeb is no longer used. But you run and back up a sync server, and every device has to be switched over to it. |

## What was found

**Use the official `anki` package, not fastanki.**

| | official `anki` ([PyPI](https://pypi.org/project/anki/), 26.9.4) | [fastanki](https://github.com/AnswerDotAI/fastanki) |
|---|---|---|
| What it is | Anki's core library: the code desktop Anki and AnkiConnect run | a from-scratch pure-Python rewrite of the file format and sync protocol; alpha, one main maintainer, 35 stars |
| Full sync | reports `FULL_SYNC` and never accepts it by itself | its `sync()` helper downloads automatically on a full sync, losing local changes |
| Media sync | `col.sync_media(auth)` | `col.sync_media(srv)` (since 0.0.4) |
| Search syntax, note types, export | yes | no |
| Linux | `manylinux_2_35` wheels (Ubuntu 22.04+, Debian 12+), no Qt | pure Python |
| Terms | grey area (see above) | clearly a third-party client |

Official package API (from `anki/collection.py` in the wheel; desktop Anki uses the same flow in
[qt/aqt/sync.py](https://github.com/ankitects/anki/blob/main/qt/aqt/sync.py)):

- `col.sync_login(user, pw, endpoint)` → `SyncAuth` (the sync key, `hkey`)
- `col.sync_status(auth)` → no changes / normal sync / full sync, without syncing
- `col.sync_collection(auth, sync_media=True)` → what's required next; never a full sync on its own
- full sync only when chosen: `close_for_full_sync()`, `full_upload_or_download(...)`, `reopen(after_full_sync=True)`
- media: `col.media.add_file()`, `col.sync_media(auth)`, then poll `col.media_sync_status()`

No published AnkiWeb rate limits were found.

## The spike (if A)

In a fresh venv outside the repo, with a throwaway account that the phone has synced once:

1. Install `anki==26.9.4`. Open an empty collection and log in with `col.sync_login`.
2. `col.sync_collection(auth, True)`: expect a full download. Do it with `close_for_full_sync` → `full_upload_or_download(upload=False)` → `reopen`.
3. Add one Basic note with an mp3 (`col.media.add_file`) to a deck `Spike`.
4. Sync again: expect a normal sync. Wait for the media sync to finish.
5. **You, on the phone:** sync, open `Spike`, check the card is there and the audio plays. Review it, sync.
6. Sync from the script and check that the review arrived.
7. **You, on the phone:** add a field to Basic and sync. `col.sync_status` must say full sync, and the script must stop.

Only the spike can show: whether AnkiWeb accepts a headless client (or warns or blocks it), whether media uploads
within the same sync call, how long the sync key lasts, and whether the phone sees a conflict afterwards.
