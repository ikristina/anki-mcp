# Hosting anki-mcp on a Linux server (no Mac, no desktop Anki)

The Docker image runs the [headless backend](phase-6-spike.md) (`ANKI_BACKEND=ankiweb`) behind `anki-mcp http`, so
claude.ai connectors (web, desktop, mobile) work while the Mac is off. The server keeps its own copy of the collection
and syncs it with AnkiWeb; the phone and desktop Anki keep syncing with AnkiWeb as before.

```
claude.ai ──HTTPS──▶ Tailscale Funnel ──▶ [tailscale container] 127.0.0.1:8848 [anki-mcp container] ──▶ AnkiWeb
```

**Read first:** AnkiWeb's terms name only the official apps, so syncing your real account from a server is a grey
area ([docs/phase-6-spike.md](phase-6-spike.md#the-decision)). Edits are last-writer-wins per note: a note edited on
the phone offline and synced after the server's edit loses the phone's change.

## What works

Every tool except `create_note_type`, `convert_notes` and `export_deck` (they need desktop Anki). Audio: Google
(`es-MX`, `fr`, …), `edge:*`, `espeak:*` and `piper:*` voices. `macos:*` voices don't exist on Linux.

## 1. A machine

Any 64-bit Linux box with Docker and Compose: a small VPS, a home server, a Raspberry Pi 4/5 on a 64-bit OS. The
image is Debian 12 based and was tested on arm64; x86_64 should work the same (`anki` ships wheels for both) but hasn't
been run.

Platforms that route traffic to your app through their own proxy (Fly.io, Railway, Render) would need the server to
listen on a public interface. It refuses to (it only binds `127.0.0.1`), so use a machine where the Tailscale
container can run next to it.

## 2. Tailscale

The server only listens on `127.0.0.1` inside its container. It shares the network of a Tailscale container, whose
Funnel gives it a public `https://anki.<tailnet>.ts.net` address ([background](remote-access.md#background-what-tailscale-and-funnel-are)).

1. Tailscale admin console: HTTPS certificates and Funnel enabled (already done if the Mac uses Funnel).
2. Settings → Keys → **Generate auth key** (one-off, not reusable). It's only used for the first start; the node's
   identity is then kept in the `tailscale` volume.

## 3. Configure

```bash
git clone https://github.com/ikristina/anki-mcp && cd anki-mcp
cat > .env <<'EOF'
TS_AUTHKEY=tskey-auth-...
ANKI_MCP_PUBLIC_URL=https://anki.<tailnet>.ts.net
EOF
chmod 600 .env
docker compose up -d --build
```

The node is called `anki`. Check `docker compose logs tailscale` for the exact address; if the name was taken it gets
a suffix (`anki-1`), and `ANKI_MCP_PUBLIC_URL` must match it. The `anki-mcp` container keeps restarting until steps 4
and 5 are done; that's expected.

## 4. Log in to AnkiWeb and set a passphrase (once)

Both commands ask for input, so run them in a real terminal (an SSH session is fine):

```bash
docker compose run --rm anki-mcp anki-mcp ankiweb-setup   # AnkiWeb email + password; only the sync key is stored
docker compose run --rm anki-mcp anki-mcp remote-setup    # prints the connector passphrase once; save it
docker compose restart anki-mcp
curl https://anki.<tailnet>.ts.net/health
```

`ankiweb-setup` downloads the whole collection and its media, which takes a while for a big collection.

## 5. Deck profiles and Piper voices

The server has its own copy of the deck profiles. Copy yours in, plus any Piper voice the profiles use (the Latin
deck uses `piper:la_LA-vox-medium`):

```bash
docker compose cp ~/.config/anki-mcp/profiles.json anki-mcp:/data/.config/anki-mcp/profiles.json
docker compose cp ~/.local/share/piper-voices anki-mcp:/data/.local/share/piper-voices
```

From then on, `set_deck_profile` calls made through the server change only the server's copy.

## 6. Add the connector

As in [remote-access.md, step 4](remote-access.md#4-add-the-connector), with the URL
`https://anki.<tailnet>.ts.net/mcp`. If a connector already points at the Mac, replace its URL instead of adding a
second one with the same tools.

## Day to day

| | |
|---|---|
| Update | `git pull && docker compose up -d --build` |
| Logs | `docker compose logs -f anki-mcp` |
| "AnkiWeb wants a full sync" | Writes stop. Resolve it in desktop Anki or the phone first (pick the side to keep), then `docker compose run --rm anki-mcp anki-mcp ankiweb-download` replaces the server's copy with AnkiWeb's (after a backup). |
| Sign every client out | `docker compose run --rm anki-mcp anki-mcp remote-revoke` |
| Back up | Anki's own backups are in `/data/.local/share/anki-mcp/backups`; AnkiWeb and your devices hold the collection too. To copy everything off the server: `docker compose cp anki-mcp:/data ./anki-data-backup` |
| Stop | `docker compose down` (the volumes stay) |

Everything the server keeps is in the `anki-data` volume, mounted at `/data`: the collection copy and backups
(`.local/share/anki-mcp`), the AnkiWeb sync key and the passphrase hash and tokens (`.config/anki-mcp`, mode 600), the
profiles and the Piper voices. Treat the volume like a password: the sync key gives full access to your AnkiWeb account.
