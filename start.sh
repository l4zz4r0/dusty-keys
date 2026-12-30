#!/usr/bin/env bash
# Dusty Keys · Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).
# Avvia Dusty Keys. Al primo avvio crea l'ambiente; ogni volta mostra i motori installati
# e permette di installarne altri.   ./start.sh --now  salta il menu.
# L'app resta attiva finché questo terminale è aperto: Ctrl+C la chiude.
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  PY=""
  for c in python3.12 python3.11 python3.13 python3; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
  [ -z "$PY" ] && { echo "Python 3 not found: install it (e.g. sudo apt install python3 python3-venv)."; exit 1; }
  echo "Creating the environment with $PY ($($PY --version))"
  "$PY" -m venv .venv || exit 1
  .venv/bin/python -m pip install --upgrade pip
fi

# reinstalla le dipendenze di base solo se requirements.txt è cambiato
HASH=$(cksum requirements.txt | cut -d' ' -f1)
if [ "$(cat .venv/.req_hash 2>/dev/null)" != "$HASH" ]; then
  echo "Installing the base dependencies…"
  .venv/bin/python -m pip install -r requirements.txt || { echo "Installation failed: see the errors above."; exit 1; }
  echo "$HASH" > .venv/.req_hash
fi

# yt-dlp: YouTube cambia spesso e una versione vecchia di qualche mese smette di scaricare.
# Una volta a settimana si aggiorna da solo (se manca la rete riprova al prossimo avvio).
if [ -z "$(find .venv/.ytdlp_check -mtime -7 2>/dev/null)" ]; then
  echo "Checking for yt-dlp updates (once a week)…"
  if .venv/bin/python -m pip install -q --timeout 15 --retries 1 -U "yt-dlp[default]"; then
    touch .venv/.ytdlp_check
  else
    echo "yt-dlp update failed (no network?): it will be retried next time you start the app."
  fi
fi

# Deno: yt-dlp lo usa per sbloccare i download da YouTube. Senza, alcuni video non si
# scaricano o si scaricano più lentamente. Si installa con i permessi di amministratore.
if ! command -v deno >/dev/null 2>&1 && [ ! -x "$HOME/.deno/bin/deno" ]; then
  echo ""
  echo "Warning: Deno is missing. yt-dlp needs it to download from YouTube. To install it:"
  if command -v pacman >/dev/null 2>&1; then echo "    sudo pacman -S deno"
  elif command -v brew >/dev/null 2>&1; then echo "    brew install deno"
  elif command -v dnf >/dev/null 2>&1; then echo "    sudo dnf install deno"
  else echo "    curl -fsSL https://deno.land/install.sh | sh"
  fi
  echo "then restart Dusty Keys. The app works without Deno, but YouTube downloads may fail."
  echo ""
fi
[ -x "$HOME/.deno/bin/deno" ] && export PATH="$HOME/.deno/bin:$PATH"

export PATH="$PWD/.venv/bin:$PATH"
if [ "$1" != "--now" ]; then
  .venv/bin/python engines.py menu || exit 0
fi

echo "Press Ctrl+C to close the app."
.venv/bin/python app.py
echo "Dusty Keys closed."
