# Running the server on an old laptop at home (Ubuntu)

The steps for an old Intel MacBook (or any laptop) with Ubuntu installed, plus a move off a cloud VM that already runs
the server. The Docker setup is the same as in [hosting.md](hosting.md); this page covers what's different for a
laptop: keeping it awake with the lid shut, Wi-Fi, and the move.

Time: about an hour, mostly waiting for the image build and the collection download.

## 1. Prepare the laptop

1. Update Ubuntu, and turn on automatic security updates:
   ```bash
   sudo apt update && sudo apt full-upgrade -y && sudo apt install -y unattended-upgrades git curl
   ```
2. Check the basics: `uname -m` should print `x86_64` (Intel Macs). Then `free -h`: with 4 GB of RAM or more, no swap is
   needed.
3. **Stay awake with the lid shut.** Edit `/etc/systemd/logind.conf`, set these three lines (remove the `#`), then
   restart logind:
   ```
   HandleLidSwitch=ignore
   HandleLidSwitchExternalPower=ignore
   HandleLidSwitchDocked=ignore
   ```
   ```bash
   sudo systemctl restart systemd-logind
   sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
   ```
   Check it: close the lid for a minute, then `ping` the laptop from another machine.
4. **Network.** An Ethernet adapter is the most reliable option. On Wi-Fi, old MacBooks often need the Broadcom
   driver: if Wi-Fi doesn't show up, connect by cable once and run
   `sudo apt install -y bcmwl-kernel-source && sudo reboot`. Then turn off Wi-Fi power saving so it doesn't drop:
   ```bash
   printf '[connection]\nwifi.powersave = 2\n' | sudo tee /etc/NetworkManager/conf.d/wifi-powersave.conf
   sudo systemctl restart NetworkManager
   ```
5. **Keep it plugged in**, on a hard surface with the vents free. A swollen battery is a fire risk: if the case
   bulges, take the battery out and run the laptop on the charger alone.
6. **Remote login (optional).** To manage the laptop from your main computer: `sudo apt install -y openssh-server`, then
   `ssh <user>@<laptop-ip>` on the home network.

## 2. Install Docker

```bash
curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker $USER
```

Reboot (`sudo reboot`; logging out of the desktop often isn't enough, though reconnecting over SSH is), then check
that `groups` lists `docker` and `docker ps` works without `sudo`. Without this, Docker commands fail with "permission
denied while trying to connect to the docker API". Docker starts on boot, and both containers use
`restart: unless-stopped`, so the server comes back by itself after a power cut.

## 3. Move from the cloud VM (skip on a first install)

The connector URL is `https://anki.<tailnet>.ts.net`, where `anki` is the Tailscale machine name. To keep the URL, and
with it the connector, free the name before the laptop takes it:

1. Sync everything first: desktop Anki, then the phone. AnkiWeb now holds the latest collection.
2. On the cloud VM, in the `anki-mcp` folder: `docker compose down`. The data stays in the volume, in case you need to
   go back.
3. Tailscale admin console → Machines → the `anki` machine → **Remove**.
4. Settings → Keys → **Generate auth key** (one-off) for the laptop.

## 4. Start the server

Same as [hosting.md, steps 3–5](hosting.md#3-configure):

```bash
git clone https://github.com/ikristina/anki-mcp && cd anki-mcp
printf 'TS_AUTHKEY=%s\nANKI_MCP_PUBLIC_URL=https://anki.%s\n' 'tskey-auth-…' '<tailnet>.ts.net' > .env && chmod 600 .env
docker compose up -d --build
docker compose exec tailscale tailscale funnel status   # should show https://anki.<tailnet>.ts.net
```

If the name shows up as `anki-1`, the old machine wasn't removed: remove it, then
`docker compose down && docker volume rm anki-mcp_tailscale` and start again.

Then, in a real terminal (an SSH session works):

```bash
docker compose run --rm anki-mcp anki-mcp ankiweb-setup   # AnkiWeb login; downloads the collection and media
docker compose run --rm anki-mcp anki-mcp remote-setup    # new connector passphrase; save it
docker compose restart anki-mcp
curl https://anki.<tailnet>.ts.net/health                 # ok
```

Copy the deck profiles and Piper voices in, as in [hosting.md, step 5](hosting.md#5-deck-profiles-and-piper-voices).
The profiles come from your Mac's `~/.config/anki-mcp/profiles.json`.

**Instead of a fresh setup**, you can copy the whole volume from the VM, which carries over the login, passphrase,
tokens, profiles and voices: on the VM run `docker compose cp anki-mcp:/data ./anki-data && tar czf anki-data.tgz anki-data`,
copy the file to the laptop, then start the laptop's stack once (`docker compose up -d`), stop `anki-mcp`, and run
`docker compose cp ./anki-data/. anki-mcp:/data` before starting it again. The archive holds the AnkiWeb sync key, so
delete it from both machines afterwards.

## 5. Reconnect and check

1. claude.ai → Settings → Connectors → your Anki connector → **Connect**, and type the new passphrase. The URL is
   unchanged. If you copied the volume, the connector should just keep working.
2. Ask for `list_decks`: the deck and card counts should match desktop Anki.
3. Add a test card through the connector and check that it reaches the phone after a sync.

## 6. Retire the cloud VM

Once the laptop has run for about a week:

1. On the VM: `docker compose down -v` (deletes the collection copy and the sync key).
2. Google Cloud console: delete the VM (turn off deletion protection first if it's on), then close the billing account
   or project so no charges appear later.

## 7. Semantic search (optional)

With 4 GB of RAM or more, the server can keep its own semantic index: `find_similar_notes` and the similar-meaning
warning in `add_notes` then work with the Mac off. It adds a Redis container and uses about 1 GB of RAM.

```bash
cd ~/anki-mcp && git pull
printf 'COMPOSE_PROFILES=rag\nANKI_MCP_REDIS_URL=redis://redis:6379\n' >> .env
docker compose up -d --build
docker compose logs -f anki-mcp | grep -i index   # wait for "indexed {...}", then Ctrl-C
```

The first run downloads the embedding model (about 200 MB) and embeds every note, about 5 to 15 minutes on an old
laptop. After that the server re-indexes new and changed notes every 15 minutes, so a card added a minute ago may not
show up in `find_similar_notes` yet. To check: ask the connector for `find_similar_notes` with a word you know is in a
deck. To turn it off, remove the two lines from `.env` and run `docker compose up -d --remove-orphans`.

## Day to day

Same table as [hosting.md → Day to day](hosting.md#day-to-day). In addition:

| | |
|---|---|
| Laptop rebooted | Nothing to do; Docker restarts both containers. Check with `curl https://anki.<tailnet>.ts.net/health` |
| Ubuntu release upgrade | `sudo do-release-upgrade`, then `docker compose up -d --build` |
| Disk space | `df -h /` and `docker system df`; `docker image prune` removes old images after updates |
