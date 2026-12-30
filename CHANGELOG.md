# Changelog

All notable changes to Dusty Keys, newest first.

## 0.34.0 · 2026-12-30

- **Start it from an icon (Linux).** `./start.sh --add-to-menu` adds Dusty Keys to the applications menu and creates the `dusty-keys` command in `~/.local/bin`. It starts without a terminal, shows a notification and opens in its own window with Chrome, Chromium, Brave, Edge or Vivaldi, or in a tab with other browsers; if it is already running, it just opens the page. `./start.sh --remove-from-menu` undoes it.
- **Install engines from the page.** Settings → Engines shows which engines are installed, installs or repairs them with live progress, and recommends the right ones for your computer. On a new installation it opens by itself. The terminal menu is still there.
- **Settings** also lists the addresses to open from an iPad or a phone, and has a **Quit** button.
- Installing engines and quitting are only allowed on the computer running Dusty Keys, not from other devices.
- If the port is already in use, the app says so instead of closing silently.

## 0.33.2 · 2026-12-30

- Fixed: on a new installation Transkun failed on every song, because PyTorch 2.16 removed a function it needs. The app now installs PyTorch 2.15.
- When an engine fails, the job list now shows the cause, not just the step that failed.

## 0.33.1 · 2026-12-30

First public release.

- Transcribe piano from YouTube videos and playlists, or from audio files, with a queue that keeps going when you close the browser.
- Three transcription engines: Aria-AMT, ByteDance and Transkun, on their own or side by side.
- Made for 78s: pitch correction, slow-start correction, audio cleanup and vocal removal (RoFormer or Demucs).
- Piano roll with real piano samples, speed, transpose, pedal and note editing.
- Archive by artist and album, with versions, favorites, notes, recording details and .zip downloads.
- Works from iPads, phones and other computers on the same network.
