# Remote access: claude.ai web, desktop and mobile apps

claude.ai **custom connectors** (Settings → Connectors) only talk to remote MCP servers over HTTPS, and they sign in with OAuth. `anki-mcp http` serves the same tools over Streamable HTTP, with a built-in single-user sign-in: the first time you connect, a page asks for your passphrase.

It still runs on your Mac and still goes through AnkiConnect, so **the Mac must be awake** (to run it on a Linux server without desktop Anki instead, see [hosting.md](hosting.md)). If Anki is closed, the server opens it in the background and retries (unless Anki stops at its profile picker or an update dialog). To keep a plugged-in Mac awake: System Settings → Battery → Options → "Prevent automatic sleeping on power adapter when the display is off". A tunnel gives it a public HTTPS address, because the connector calls come from Anthropic's servers, not from your browser.

```
claude.ai ──HTTPS──▶ tunnel (Tailscale Funnel / Cloudflare) ──▶ 127.0.0.1:8848 anki-mcp http ──▶ AnkiConnect :8765 ──▶ Anki
```

## Background: what Tailscale and Funnel are

Tailscale is a private network made of your own devices: Mac, phone, laptop. Once each one has the Tailscale app and you're signed in, they can reach each other directly and securely from anywhere: home Wi-Fi, a café, mobile data. Nobody outside that network can see them. Your private network is called a "tailnet".

There is no Tailscale password. You sign in with an account you already have (Google, Microsoft, GitHub, Apple), and the first sign-in creates your tailnet. The free Personal plan includes Funnel.

**Normal Tailscale: just your devices**

```
                 ┌───────────────────────────┐
                 │  Tailscale coordination   │   only swaps encryption keys
                 │  server (login, keys)     │   and addresses; your data
                 └─────▲──────────────▲──────┘   does not pass through it
                       │ keys         │ keys
                       │              │
   ┌───────────────────┴──┐       ┌───┴───────────────────┐
   │ Mac (home Wi-Fi)     │◀═════▶│ Phone (mobile data)   │
   │ 100.101.1.2          │ direct│ 100.101.1.3           │
   │ mac.tail1a2b.ts.net  │ encr- │                       │
   └──────────────────────┘ ypted └───────────────────────┘
          your tailnet: invisible to the rest of the internet
```

- Each device gets a fixed private address and a name, and keeps them when it changes networks.
- The connection is encrypted with WireGuard, a standard VPN protocol.
- Devices connect directly when they can. When that's not possible, the traffic goes through a Tailscale relay but stays encrypted.

**Funnel: opening one door to the internet**

claude.ai isn't one of your devices. It runs on Anthropic's servers, so it can't join your tailnet. Funnel opens a single port on the Mac to the public internet, using a real HTTPS address:

```
 You, on phone or web
        │
        ▼
 ┌──────────────┐  HTTPS   ┌──────────────────┐  encrypted  ┌───────────────────────────────┐
 │  claude.ai   │─────────▶│ Tailscale Funnel │────────────▶│ Your Mac                      │
 │ (Anthropic's │  https://│ edge server      │   tunnel    │  anki-mcp http (port 8848)    │
 │  servers)    │  mac.tail│ (public address) │             │   │ passphrase sign-in check  │
 └──────────────┘  1a2b.ts.└──────────────────┘             │   ▼                           │
                   net/mcp                                  │  AnkiConnect :8765 ─▶ Anki    │
                                                            └───────────────────────────────┘
```

- Funnel opens only port 8848, the one you choose. Nothing else on the Mac is exposed.
- Tailscale supplies the HTTPS certificate, and the Mac keeps a connection open to Tailscale, so router or firewall settings don't need to change.
- Funnel only passes traffic through. The anki-mcp passphrase sign-in is what keeps strangers out.
- The `.ts.net` address becomes publicly discoverable once HTTPS is on, because the certificates are published in public logs. That's fine, since the passphrase protects it.
- `tailscale funnel reset` closes it again.

Without a tunnel, you'd have to set up port forwarding on your router, which changes its public address, and handle HTTPS certificates yourself.

## 1. Create a passphrase

```bash
uv run anki-mcp remote-setup          # prints a generated passphrase once; save it in your password manager
uv run anki-mcp remote-setup --set    # or type your own (12+ characters)
```

Running it again replaces the passphrase and signs every client out.

## 2. Give the Mac a public HTTPS address

The server only listens on `127.0.0.1`; the tunnel forwards to it.

**Tailscale Funnel** (stable `https://<machine>.<tailnet>.ts.net` address, free):

1. Install Tailscale (`brew install --cask tailscale`), sign in, and enable HTTPS certificates and Funnel for the tailnet in the admin console (DNS → HTTPS Certificates; Access controls → Funnel).
2. `tailscale funnel --bg 8848`
3. `tailscale funnel status` shows the public URL.

Tailscale **Serve** (without Funnel) is only reachable inside your tailnet, so claude.ai can't use it.

**Cloudflare Tunnel** works too, but use a *named* tunnel on a domain you own (`cloudflared tunnel create anki`, route `anki.yourdomain` to `http://localhost:8848`). A quick tunnel (`cloudflared tunnel --url …`) gets a new random URL every run, which breaks the sign-in: the URL is the OAuth issuer.

## 3. Start the server

```bash
uv run anki-mcp http --public-url https://<machine>.<tailnet>.ts.net
```

`--public-url` (or `ANKI_MCP_PUBLIC_URL`) must be exactly the address the tunnel exposes, with no path; the MCP endpoint is `<public-url>/mcp`. `--port` (or `ANKI_MCP_PORT`) defaults to 8848. Check it with `curl <public-url>/health`.

To keep it running across logins, wrap that command in a launchd agent, using absolute paths (launchd doesn't read your shell's PATH). Save as `~/Library/LaunchAgents/com.anki-mcp.remote.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.anki-mcp.remote</string>
  <key>ProgramArguments</key><array>
    <string>/Users/you/.local/bin/uv</string><string>--directory</string><string>/Users/you/anki-mcp</string>
    <string>run</string><string>anki-mcp</string><string>http</string>
    <string>--public-url</string><string>https://machine.tailnet.ts.net</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <!-- so piper, espeak-ng and ffmpeg are found -->
    <key>PATH</key><string>/Users/you/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>/Users/you/Library/Logs/anki-mcp-remote.log</string>
  <key>StandardErrorPath</key><string>/Users/you/Library/Logs/anki-mcp-remote.log</string>
</dict></plist>
```

Add any env vars your stdio setup uses (`ANKI_MCP_EXPORT_DIR`, `OTEL_EXPORTER_OTLP_ENDPOINT`, …) to `EnvironmentVariables`, and `--extra rag`/`--extra otel` after `run` if you use them.

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.anki-mcp.remote.plist   # start now and at every login
launchctl kickstart -k gui/$(id -u)/com.anki-mcp.remote                             # restart (after pulling code changes)
launchctl bootout gui/$(id -u)/com.anki-mcp.remote                                  # stop and unload
```

The server doesn't reload code on its own: after changing `src/`, run the `kickstart -k` line.

## 4. Add the connector

claude.ai → Settings → Connectors → **Add custom connector**: name `Anki`, URL `https://<machine>.<tailnet>.ts.net/mcp`. Leave the OAuth client fields empty (the server supports dynamic client registration). Press **Connect**, type the passphrase on the page that opens, then **Allow**.

The connector then shows up in the web app, Claude Desktop and the mobile apps (same account). Turn it on per chat from the tools menu.

Claude Code can use it too: `claude mcp add --transport http anki-remote https://<…>/mcp`, then `/mcp` to sign in. Locally, the stdio server is simpler.

## Security

- Anyone holding a valid token can read and change your collection (including `delete_notes`, which is still dry-run by default). Keep the passphrase long and private.
- Five wrong passphrases lock sign-in for 15 minutes.
- Access tokens last an hour; refresh tokens 90 days and rotate on every use. Only their SHA-256 hashes are stored, in `~/.config/anki-mcp/remote.json` (mode 0600, `ANKI_MCP_REMOTE_STATE` overrides the path).
- Clients can only register redirect URLs for claude.ai / claude.com and loopback (Claude Code, MCP Inspector). Add others with `ANKI_MCP_REDIRECT_URIS` (comma-separated exact URLs).
- Requests whose `Host` isn't the public URL or localhost are refused (DNS-rebinding protection).
- `uv run anki-mcp remote-revoke` signs out every client and forgets their registrations.
- Content in your notes reaches the model like any tool result. A chat that also reads untrusted web pages could be talked into calling write tools; keep the connector off in chats where you don't need it.

## Differences from Claude Code

- Skills (`language-cards`, `flashcards`) are Claude Code only. In claude.ai the model sees the tool descriptions and the server instructions (which say to read the deck profile first), so deck conventions still apply, but the step-by-step workflow does not. Pasting the skill text into a claude.ai Project's instructions gets you closer.
- Audio is generated on the Mac as before; only voices installed there (Piper, macOS `say`) work.
- `export_deck` writes to the Mac's disk, not to the device you're chatting from.
