<img src="assets/nursery-view.png" width="104" align="right" alt="">

# Nursery View

Always-on-top, frameless macOS viewer for Philips Avent Baby Monitor+ cameras (such as the SCD971 and SCD973), built around [AventProxy](https://github.com/thekoma/aventproxy).

## Install

```bash
brew install --cask v3rm0n/tap/nursery-view
```

## Controls

Once signed in with your Philips Avent Baby Monitor+ account, the window switches to a frameless, edge-to-edge floating video view:

- **Zoom (`100%` – `800%`)**:
  - Trackpad pinch-to-zoom (anchored at cursor)
  - Mouse scroll wheel or `⌘` + scroll
  - Double-click to toggle `200%` / `100%`
  - `+` / `-` / `0` (or `⌘+` / `⌘-` / `⌘0`)
  - Right-click → **Set Zoom Level**
- **Pan** (when zoomed in):
  - Click-and-drag
  - Two-finger trackpad scroll
  - Arrow keys
- **Temperature** — Right-click the video or open **View → Temperature** to hide the reading, change units, or choose a corner. The camera reading refreshes every 30 seconds. A dash means no reading is available.
- **Move window**: Click-and-drag at `100%` zoom, or `⌘` + drag / `⌥` + drag at any zoom level.
- **Resize window**: Drag any edge or corner (hold `Shift` on a corner to lock 16:9, or right-click → **Fit Window to 16:9**).
- **Menu**: Right-click anywhere on the video (or use the macOS menu bar) for **Reconnect**, **Always on Top**, **Camera**, **Sign Out…**, and **Quit**.

## Build from source

Requires macOS (Apple Silicon) and [uv](https://docs.astral.sh/uv/):

```bash
./build.sh
```

The packaged app is created at `dist/Nursery View.app`.

## Credits & Licenses

- Licensed under the [MIT License](LICENSE).
- Uses [AventProxy](https://github.com/thekoma/aventproxy) (MIT) and `avent-webrtc-bridge` (MIT).
