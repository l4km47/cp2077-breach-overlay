# Cyberpunk 2077 Breach Protocol Overlay

A real-time, click-through Windows overlay that automatically detects when you open a Cyberpunk 2077 Breach Protocol screen and draws the optimal click path (`1 → 2 → 3 → ...`) directly on top of the Code Matrix.

## Quick Start

1. In Cyberpunk 2077, go to **Settings → Video → Window Mode** and select **Windowed Borderless** (required for any Windows overlay to render on top of DirectX 12).
2. Double-click `run_overlay.bat` (or run `python overlay.py` in a terminal).
3. Open any Breach Protocol terminal in-game — the numbered path and arrows appear automatically and disappear when you exit Breach Protocol.

## Hotkeys

- **`F6`** — Auto-Solve NOW (automatically moves mouse and clicks the solved sequence)
- **`F7`** — Toggle Hands-Free Auto-Solve (`AUTO:ON` clicks automatically as soon as Breach Protocol opens)
- **`F8`** — Force rescan the current screen
- **`F9`** — Hide / Show overlay
- **`F10`** — Quit overlay

## Optional CLI Flags

- `python overlay.py --buffer 6` — Override buffer size manually (normally auto-detected from 4 to 8 slots)
- `python overlay.py --monitor 2` — Target a secondary monitor
- `python overlay.py --test path/to/screenshot.jpg` — Run offline on a screenshot and export an annotated `_solved.png` preview
