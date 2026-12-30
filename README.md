<img src="assets/logo.svg" width="72" alt="">

# Dusty Keys

**Paste a YouTube link or drop in your own audio files, get the piano part.** Dusty Keys takes a video, a whole playlist or the recordings on your computer, removes the singer, fixes the pitch of old records and transcribes the piano to MIDI, ready to play in an interactive piano roll.

It was made for the jazz, blues and boogie-woogie piano records of the 1920s and '30s, but it works with any piano recording. It runs on your own computer, and you can use it from an iPad, a phone or any other device at home.

![Piano roll and Archive](assets/screenshot.png)

Version **0.35.0** · © 2026 l4zz4r0 · [AGPL v3 or later](LICENSE) · changes in [CHANGELOG.md](CHANGELOG.md)

## What it does

- **YouTube videos and playlists.** Paste a link and Dusty Keys does the rest. A playlist becomes an album: pick the songs you want, and artist, album and track numbers are filled in for you. Songs you have already transcribed are marked.
- **Audio files.** Drop in one or more mp3, wav, flac, m4a… files; titles come from their tags.
- **Made for 78s.** It measures and corrects the pitch of records cut or transferred at the wrong speed, including records that start slow, and can clean up clicks, crackle and hiss.
- **Vocal removal.** With RoFormer or Demucs, so that the voice doesn't end up as piano notes.
- **Several transcription engines.** Aria-AMT, ByteDance and Transkun; run more than one to compare them on the same audio.
- **Piano roll.** Falling notes, real piano samples, speed, transpose, pedal and note editing.
- **Archive.** Every transcription is saved by artist and album, with search, favorites, notes and .zip downloads.

## Install and start

You need Python 3.11 or newer (3.12 recommended; 3.11 or 3.12 on Intel Macs) and `git`. An NVIDIA graphics card is strongly recommended: Aria-AMT, the best engine for old records, only runs on one.

| | What to expect |
|---|---|
| **Linux with an NVIDIA card** | The recommended setup, with every engine. |
| **Windows** | Tested without a graphics card, with ByteDance and Demucs. Engines on an NVIDIA card are not tested yet. |
| **Mac** | ByteDance, Transkun and Demucs; no Aria-AMT. Tested on an Intel Mac, where one minute of music with vocal removal took about three and a half minutes. Macs with Apple chips should work, but are not tested yet. |

If you have more than one computer, install Dusty Keys on the one with the NVIDIA card and [open it from the others](#use-it-from-an-ipad-a-phone-or-another-computer) in the browser.

Get the code with **Code → Download ZIP** and unpack it, or with `git clone`. Then, on Linux and macOS, in a terminal opened in that folder:

```bash
bash start.sh
```

Windows: double-click `start.bat`.

### Start it from an icon

| | In a terminal opened in the folder | Where you find it |
|---|---|---|
| Linux | `bash start.sh --add-to-menu` | Applications menu, and the `dusty-keys` command in `~/.local/bin` |
| macOS | `bash start.sh --add-to-menu` | Spotlight and Launchpad; drag it to the Dock |
| Windows | `.\start.bat --add-to-menu` | Start menu; right-click to pin it |

From then on click the icon: the app starts without a terminal and opens in a window of its own (with Chrome, Chromium, Brave, Edge or Vivaldi as your default browser) or in a browser tab. To close it, use **Settings → Quit Dusty Keys**; closing the browser is not enough, because the queue keeps working. If you move the folder, run the command again. `--remove-from-menu` removes everything it added.

On a Mac, keep the folder out of Downloads, Documents and Desktop, for example in your home folder: macOS protects those and may ask for permission.

### Install the engines

The first time, the **Engines** window opens by itself and recommends the right ones for your computer. You can open it at any time from **Settings → Engines**. It only works on the computer running Dusty Keys.

If you prefer the terminal, `start.sh` shows the same choice as a menu:

```
     #  Engine      Status            Notes
  [ ] 1 ByteDance   · not installed   notes + dynamics + pedal (recommended without a GPU)
  [ ] 2 Transkun    · not installed   solo piano, clean recordings
  [ ] 3 Demucs      · not installed   removes vocals or isolates the piano
  [ ] 4 Aria-AMT    · not installed   most robust on old records · NVIDIA GPU only · ~7.5 GB
  [ ] 5 RoFormer    · not installed   removes vocals better than Demucs (recommended) · ~8 GB
```

Type the numbers to install (for example `4 5`, a good choice for old records with an NVIDIA card) and press Enter; press Enter again to install them and open the app. Allow plenty of disk space: that pair takes about 16 GB. Selecting an installed engine repairs it. Press Enter on its own to go straight to the app, or use `bash start.sh --now` to skip the menu.

For YouTube downloads, also install [Deno](https://deno.com): yt-dlp uses it. If it is missing, the start script tells you the right command for your system. yt-dlp itself is updated automatically once a week, because YouTube changes often.

To update, quit Dusty Keys, then run `git pull` in its folder, or unpack the new version over the old one. Do not delete or replace the folder: your transcriptions are inside it, in `archivio/`.

## Transcribe from YouTube

1. Open **Transcribe** and paste a link.
   - **A video:** check title, artist, track and album, already filled in when YouTube provides them.
   - **A playlist:** untick the songs you don't want. With the album filled in, the songs stay together in the Archive, numbered as in the playlist.
2. Check the **options**. The defaults suit old records: Aria-AMT, pitch correction on and, if RoFormer is installed, vocals removed. For solo piano set **Separation** to **None**, which is the most faithful.
3. Press **Transcribe**. Songs are queued and processed one at a time, even if you close the browser. When one is ready, open it in the piano roll.

A link to a single video opened from a playlist (`watch?v=…&list=…`) counts as a video. Failed songs can be retried, and a stopped queue can be resumed.

Only download content you have the right to use.

## Options

| Option | What it does |
|---|---|
| **Engines** | **Aria-AMT**: the most robust on worn records (NVIDIA only). **ByteDance**: reliable, also detects the pedal. **Transkun**: solo piano with clean audio. |
| **Audio cleanup** | **Light** removes clicks and crackle, **Medium** also reduces hiss, **Strong** is for very damaged audio. The stronger it is, the more soft notes it can erase. |
| **Correct the pitch** | Brings the recording to A = 440 Hz by changing its speed, then puts the MIDI timing back in line with the original. If every note ends up a semitone off, use Transpose. |
| **Join split notes** | A held note split into several quick strikes becomes one note again. Leave it off for tremolos. |
| **Shorten notes that have already faded** | For records with a lot of resonance, where notes stay lit long after they stop sounding. |
| **Separation** | **None**, **Remove vocals** (RoFormer is more accurate than Demucs) or **Isolate the piano**, a last resort. |
| **Advanced options** | Device, a time range (handy to try settings on a few seconds), minimum velocity and note length. |

On acoustic recordings, treat dynamics and pedal as approximate, and check the lowest left-hand notes: they are often barely audible on the record.

## Piano roll

Light blue notes are the left hand (below middle C), gold notes the right hand; the stronger the color, the louder the note.

- **Space** or a tap plays and pauses; drag or scroll to hear the notes crossing the line.
- **Speed** from 25% to 200% (`[` `]`), **transpose** ±24 semitones (`-` `+`). Transposition is remembered for each version and never changes the MIDI file.
- **Settings → Keyboard → Fit to song** shows only the keys the song uses: useful on a phone.
- **Save MIDI** downloads a copy with your speed, transposition and edits.

**Editing** (Settings → **Edit notes**, or `E`):

| Action | How |
|---|---|
| Select | click; Shift+click to add; drag on empty space for a box; Ctrl+A for all |
| Move | drag the note: up/down is time, left/right is pitch |
| Change length | drag the top edge of the note |
| New note | double-click on empty space |
| Delete | `Del` |
| Fine moves | `←` `→` a semitone (Shift: an octave), `↑` `↓` 20 ms (Shift: 100 ms) |
| Dynamics | `,` and `.` |
| Copy, paste | Ctrl+C, Ctrl+V |
| Undo, redo | Ctrl+Z, Ctrl+Shift+Z |

For a song in the Archive, **Save** replaces the MIDI file of that version. To get the original transcription back, transcribe the song again.

## Archive

Songs are grouped by artist and album, or listed from the newest. For each song you can:

- **Retranscribe** it with other engines or options. The YouTube link is remembered, and new versions never overwrite the old ones;
- add a **New source**: another transfer of the same record, from another YouTube link;
- edit its details, including the recording data (label, matrix, place and date);
- mark it as a favorite (♥), mark its preferred version (★) and write a note on each version.

An open album has a **⋯** menu to download it as a .zip file or delete it. Deleting always asks for a second tap and can't be undone.

MIDI files are stored in `archivio/`, one folder per song. To keep them elsewhere: `DUSTYKEYS_ARCHIVE=/path/to/archive bash start.sh`. The audio is not kept.

## Use it from an iPad, a phone or another computer

The addresses to open from other devices on the same network are in **Settings**, for example `http://192.168.1.20:7860`. On an iPad, use Share → **Add to Home Screen** to run it full screen; in Chrome, install the page as an app.

> **Security:** there is no user name or password. Anyone on your network can use the app and delete songs; only installing engines and quitting are reserved to the computer running it. Never expose it to the internet.

- Only this computer: `bash start.sh --local-only`
- Another port: `DUSTYKEYS_PORT=8080 bash start.sh`
- If a firewall is active, open the port, for example `sudo ufw allow 7860/tcp`

Without an internet connection you can still transcribe audio files and use the piano roll and the archive.

## Limits

- The MIDI follows the real timing of the performance and is not quantized to bars: for a readable score, refine it in a program such as MuseScore.
- No engine is perfect on worn records: expect to correct some notes by hand.
- The code comments and some internal names are in Italian.

## License

Copyright © 2026 l4zz4r0. Dusty Keys is free software, released under the [GNU Affero General Public License](LICENSE), version 3 or later: you can use, study, share and modify it. If you distribute a modified version, or let others use it over a network, you must make its source code available under the same license. It comes with no warranty.

Third-party components keep their own licenses:

- the libraries and piano samples included in the player are listed in [player/LICENSES.md](player/LICENSES.md);
- engines and models are not part of this repository: they are downloaded from their authors when you install them. **Their weights can have stricter terms than the code.** In particular, the Aria-AMT weights are hosted with the Aria-MIDI dataset, which is licensed for non-commercial use (CC BY-NC-SA 4.0). Check the terms before any commercial use.

---

*For my wife, who has listened to more scratchy old piano records than anyone should.*
