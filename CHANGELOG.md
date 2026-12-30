# Changelog

All notable changes to Dusty Keys, newest first.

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
