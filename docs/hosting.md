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

**Free option: a Google Cloud e2-micro VM** (step-by-step in [the appendix](#appendix-a-free-google-cloud-e2-micro-vm)).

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

The node is called `anki`. Check the exact address with `docker compose exec tailscale tailscale funnel status`; if
the name was taken it gets a suffix (`anki-1`), and `ANKI_MCP_PUBLIC_URL` in `.env` must match it.

`docker compose logs tailscale` then shows `proxy error: dial tcp 127.0.0.1:8848: connection refused` until the
server runs, and soon `TLS handshake error … unsupported versions` / `no cipher suite` lines: internet scanners that
found the name in the public certificate log. Harmless; without the passphrase they get nothing. The `anki-mcp` container keeps restarting until steps 4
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
deck uses `piper:la_LA-vox-medium`). First get the files onto the server: `~/.config/anki-mcp/profiles.json` and the
`.onnx` + `.onnx.json` pair from `~/.local/share/piper-voices` on the Mac (`scp`, or the SSH window's upload button on
Google Cloud). Then, in the `anki-mcp` folder, with the files in your home folder on the server:

```bash
docker compose cp ~/profiles.json anki-mcp:/data/.config/anki-mcp/profiles.json
mkdir -p ~/piper-voices && mv ~/*.onnx ~/*.onnx.json ~/piper-voices/
docker compose cp ~/piper-voices anki-mcp:/data/.local/share/piper-voices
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
| AnkiWeb login stopped working (e.g. after a password change) | `docker compose run --rm anki-mcp anki-mcp ankiweb-setup && docker compose restart anki-mcp`: logs in again and saves the new sync key; the collection copy stays (it only downloads into an empty copy) |
| Switch to another AnkiWeb account | First, in desktop Anki: sync, then File → Create Backup, and sync the phone too, so AnkiWeb is up to date. Then `docker compose stop anki-mcp`, `docker compose run --rm anki-mcp sh -c 'rm -rf ~/.local/share/anki-mcp ~/.config/anki-mcp/ankiweb.json'`, `docker compose run --rm anki-mcp anki-mcp ankiweb-setup`, `docker compose start anki-mcp`. The `rm` matters: setup only downloads into an empty copy. Check: `list_decks` through the connector shows the same decks and card counts as desktop Anki |
| Connector asks to sign in again (unused for 90 days) | claude.ai → Settings → Connectors → **Connect**, type the passphrase |
| Sign every client out | `docker compose run --rm anki-mcp anki-mcp remote-revoke` |
| Back up | Anki's own backups are in `/data/.local/share/anki-mcp/backups`; AnkiWeb and your devices hold the collection too. To copy everything off the server: `docker compose cp anki-mcp:/data ./anki-data-backup` |
| Stop | `docker compose down` (the volumes stay) |

Everything the server keeps is in the `anki-data` volume, mounted at `/data`: the collection copy and backups
(`.local/share/anki-mcp`), the AnkiWeb sync key and the passphrase hash and tokens (`.config/anki-mcp`, mode 600), the
profiles and the Piper voices. Treat the volume like a password: the sync key gives full access to your AnkiWeb account.

## Appendix: a free Google Cloud e2-micro VM

Google's free tier includes one e2-micro VM with no end date
(https://docs.cloud.google.com/free/docs/free-cloud-features). New accounts get it through the free trial. **Switch to
a paid billing account before the trial's 90 days end**, or the VM is stopped and deleted; within the free limits it
still costs nothing.

1. Sign up for the free trial, then Billing → Budgets & alerts: a $1 budget with an email alert.
2. Compute Engine → Create instance:
   - Machine type **e2-micro**; region **us-west1**, **us-central1** or **us-east1** (other regions are charged)
   - OS and storage: Debian 12, **Standard persistent disk**, **20 GB** (the default "Balanced" is not free; up to 30 GB is)
   - Data protection: no backups (snapshots are charged)
   - Networking: leave every firewall box unchecked (Tailscale only connects outwards), keep the default interface
     and external IP
   - Observability: turn off "Install Ops Agent" (about 100 MB of the 1 GB RAM, and its logs can be billed)
   - Advanced: optionally tick "Enable deletion protection"

   The console's monthly estimate (about US$6) doesn't subtract the free tier; billing does. Check Billing → Reports
   the next day: the e2-micro should show a matching free-tier credit.
3. Click **SSH** on the VM's row, and add swap (1 GB of RAM is too little for the image build):
   ```bash
   sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ```
4. Install git and Docker:
   ```bash
   sudo apt-get update && sudo apt-get install -y git && curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker $USER
   ```
5. Close the SSH window and open it again, then check `docker compose version && free -h` (Compose v2 or later, 2.0Gi swap).
6. Continue with [step 2](#2-tailscale) above. A short way to write `.env` (replace both placeholders):
   ```bash
   printf 'TS_AUTHKEY=%s\nANKI_MCP_PUBLIC_URL=https://anki.%s\n' 'tskey-auth-…' 'tail1a2b.ts.net' > .env && chmod 600 .env
   ```
   The image build takes about 5–10 minutes on this VM.
