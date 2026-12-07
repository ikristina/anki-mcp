# Phase 6.0: can the server work without the Anki desktop app?

Research and hands-on spike done 2026-11-30 (option A, throwaway account). Results: [Spike results](#spike-results-2026-11-30).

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

## Spike results (2026-11-30)

Run with `anki==26.9.4` on Python 3.14 (macOS), against a throwaway AnkiWeb account, from a script outside the repo. The
password was typed into `getpass` in the user's own terminal; only the sync key was saved (file mode 600). The phone
was **not** signed in to the throwaway account: switching a phone's account forces a one-way full sync of its
collection. The checks were done on ankiweb.net instead.

| Step | Result |
|---|---|
| Log in (`sync_login`) | ✅ 16-character sync key; endpoint empty (= default server) |
| First sync, empty collection | ✅ `NO_CHANGES`; AnkiWeb answered with `new_endpoint` `https://sync40.ankiweb.net/`, saved and used from then on |
| Add a Basic note with an mp3 to deck `Spike`, sync | ✅ guard held: `FULL_UPLOAD` (the account had never held a collection), the script stopped |
| Accept that one-way upload explicitly | ✅ collection uploaded, media `Added: 1↑` within the same call (about 2 s), next sync `NO_CHANGES` |
| ankiweb.net: card there, audio plays, review "Good" | ✅ (checked by the user) |
| Sync back | ✅ review arrived: `revlog` 0 → 1 |
| Local schema change (field added to Basic) | ✅ `sync_status` → `FULL_SYNC` before syncing; `sync_collection` → `FULL_SYNC`, not accepted |
| Second device: a second desktop Anki profile signed in to the throwaway account (a stand-in for the phone: same sync protocol) | ✅ the server's card and audio arrived |
| Both sides edit the same note: the desktop changes Front (not synced), then the server changes Back and syncs, then the desktop syncs | ⚠️ the newer edit wins **for the whole note**: the desktop's Front edit was silently lost on both sides, with no conflict prompt or full sync |
| Linux: `python:3.12-slim-bookworm` (Debian 12, glibc 2.36, aarch64) in Docker | ✅ `anki` installs without Qt; create, add, search and `create_backup` (writes a `.colpkg`) all work. x86_64 not run |

No warning, throttling or `server_message` from AnkiWeb in any call.

Gotchas:
- `SyncAuth(endpoint="")` fails with "Invalid sync server specified". Leave the field unset when the login returns an empty endpoint.
- Save `new_endpoint` when a sync returns one. AnkiWeb assigns each account to a shard.
- A brand-new account's first real sync is always `FULL_UPLOAD`. A Phase 6 setup step must do it once, explicitly.
- `required` stays `NO_CHANGES` even when the sync pulled changes (the review arrived on a `NO_CHANGES` sync). It
  means "no full sync needed", not "nothing changed".

What the conflict result means for Phase 6: it is plain Anki behaviour (the phone and desktop already work this way
with each other), so new notes are safe. Tools that **edit** existing notes (`update_notes`, `add_audio`, tidying phone
notes, `convert_notes`) must sync right before and right after each write. Even then, an edit made on the phone
offline and synced later, after the server's write, is lost.

**Re-check (2026-12-07):** `pull` with the key saved on 2026-11-30 still synced (`NO_CHANGES`, all 5 `revlog` entries
there, no `server_message`). The sync key lasts at least 7 days with no re-login.

**Not settled by this spike:**
- whether the sync key survives a password change, and how long it lasts beyond a week;
- whether AnkiWeb keeps tolerating a headless client over weeks;
- the real phone apps (a second desktop profile stood in for them).

**Verdict: technically a go.** The official package syncs collection and media, reports full syncs without
accepting them, and needed no workaround beyond the endpoint handling above. Whether to build Phase 6 now is the
maintainer's call.

