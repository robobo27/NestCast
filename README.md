# NestCast

Standalone Python service that continuously casts your local `desktop.local` site (built for recipe browsing) to a Google Nest Hub, prevents the ~10-minute Cast idle timeout, yields automatically to native Nest Hub apps (including native Spotify playback), and provides a touch-friendly **open/minimize Spotify control overlay** right inside the cast display.

## Features

- **Anti-idle keep-alive (`nestcast/static/keepalive.js`)**: Modeled on `swiergot/ha-catt-fix` + Google CAF (`disableIdleTimeout = true` + periodic dummy media heartbeat + backend `/api/heartbeat` ping) so your recipe page stays visible without screen flicker.
- **Media-aware Cast supervisor (`nestcast/supervisor.py`)**: Uses `pychromecast` + `DashCastController` (`force=True`) to cast only when the Nest Hub is idle, never interrupts active Spotify/YouTube/Assistant sessions, and automatically resumes when idle.
- **Persistent recipe iframe + collapsible Spotify drawer**: Open or minimize Spotify controls at any time without reloading `desktop.local` or losing your recipe scroll position.
- **Quick bookmarks**: One-tap buttons (e.g. **Recipes**, **Home**, **Back**, **Reload**) in the floating touch dock.
- **`.local` LAN IP resolution & optional frame proxy**: Automatically resolves `desktop.local` to the IPv4 address on the Nest Hub's subnet (avoiding WSL/Hyper-V virtual NICs). Includes an optional reverse proxy on port `8766` if `desktop.local` blocks iframe embedding.

---

## Quick Start

1. **Activate the virtual environment** (already created in `.venv`):
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```
2. **Discover your Nest Hub's exact friendly name**:
   ```powershell
   python -m nestcast discover
   ```
3. **Create your config**:
   ```powershell
   Copy-Item config.example.yaml config.yaml
   ```
   Edit `config.yaml`:
   - Set `nest_hub.device_name` to the exact friendly name printed by `discover`.
   - Set `target.base_url` (e.g. `http://desktop.local` or `http://desktop.local:3000`) and `target.bookmarks` (e.g. `Recipes: /recipes`).
   - Add your `spotify.client_id` (see below).
4. **Open Windows Firewall for your Nest Hub** (run in an elevated PowerShell if the Nest Hub cannot reach port `8765`):
   ```powershell
   New-NetFirewallRule -DisplayName "NestCast HTTP" -Direction Inbound -Protocol TCP -LocalPort 8765 -Profile Private -Action Allow
   ```
   *(If you enable `target.use_proxy: true`, also allow port `8766`.)*
5. **Run NestCast**:
   ```powershell
   python -m nestcast run
   ```
6. **Link Spotify** (one-time setup from your desktop browser):
   Open `http://127.0.0.1:8765/setup` and click **Connect Spotify**.

---

## Running in Docker on WSL2

NestCast ships with [Dockerfile](Dockerfile) and [docker-compose.yml](docker-compose.yml) configured with `network_mode: host` so it runs directly inside your WSL2 distro alongside your other containers:

1. In `config.yaml`, set `nest_hub.known_hosts` to your Nest Hub's LAN IP (required because mDNS multicast does not cross WSL2's NAT bridge) and `server.public_host` to your Windows host's LAN IP.
2. From the repository root inside WSL2, build and start the container:
   ```bash
   docker compose up -d --build
   ```
3. Run [setup-lan-forward.ps1](setup-lan-forward.ps1) in an **Administrator PowerShell** on Windows to forward LAN traffic on ports `8765` and `8766` into WSL2 and open the Private-profile firewall rule.

---

## Spotify Developer App Setup

Spotify blocks `localhost` redirect URIs, so you must use `127.0.0.1`:

1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and create an app.
2. Add this exact **Redirect URI**:
   ```text
   http://127.0.0.1:8765/api/spotify/callback
   ```
3. Copy the **Client ID** into `config.yaml` under `spotify.client_id` (`client_secret` is optional because NestCast uses PKCE OAuth).
4. Restart NestCast and authorize once via `http://127.0.0.1:8765/setup`.

> Note: Controlling playback via the Spotify Web API (`/api/spotify/play`, `pause`, `next`, `volume`, `transfer`) requires a Spotify Premium account and at least one active Spotify Connect device (e.g., Spotify open on your desktop, phone, or Nest speaker).

---

## Troubleshooting

- **Blank white box where `desktop.local` should be**: Your local site likely sends `X-Frame-Options: DENY/SAMEORIGIN` or `CSP frame-ancestors`. Set `target.use_proxy: true` in `config.yaml` and allow TCP port `8766` in Windows Firewall.
- **Nest Hub cannot load `desktop.local`**: Make sure `desktop.local` is listening on `0.0.0.0` (all interfaces) rather than `127.0.0.1` only, and that Windows Firewall permits incoming LAN traffic on `desktop.local`'s port.
- **Testing UI without a Nest Hub**: Run `python -m nestcast run --no-cast` and open `http://127.0.0.1:8765/` in your browser.
