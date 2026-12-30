#!/usr/bin/env bash
# Dusty Keys · Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).
# Avvia Dusty Keys. Al primo avvio crea l'ambiente.
#   ./start.sh                     nel terminale: menu dei motori, poi l'app; Ctrl+C la chiude
#   ./start.sh --now               come sopra, ma salta il menu
#   ./start.sh --add-to-menu       aggiunge l'icona al menu delle applicazioni e il comando dusty-keys
#   ./start.sh --remove-from-menu  li toglie
#   ./start.sh --background        senza terminale (è quello che fa l'icona)
cd "$(dirname "$0")" || exit 1

PORT="${DUSTYKEYS_PORT:-7860}"
BIN="$HOME/.local/bin/dusty-keys"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
DESKTOP="$DATA/applications/dusty-keys.desktop"
ICON="$DATA/icons/hicolor/512x512/apps/dusty-keys.png"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/dusty-keys"
LOG="$STATE/dusty-keys.log"
MARK="created by Dusty Keys, start.sh --add-to-menu"

# ---------------------------------------------------------------- ambiente
setup() {
  if [ ! -x .venv/bin/python ]; then
    local py="" c
    for c in python3.12 python3.11 python3.13 python3; do
      if command -v "$c" >/dev/null 2>&1; then py="$c"; break; fi
    done
    [ -z "$py" ] && { echo "Python 3 not found: install it (e.g. sudo apt install python3 python3-venv)."; return 1; }
    echo "Creating the environment with $py ($($py --version))"
    "$py" -m venv .venv || return 1
    .venv/bin/python -m pip install --upgrade pip
  fi

  # reinstalla le dipendenze di base solo se requirements.txt è cambiato
  local hash
  hash=$(cksum requirements.txt | cut -d' ' -f1)
  if [ "$(cat .venv/.req_hash 2>/dev/null)" != "$hash" ]; then
    echo "Installing the base dependencies…"
    .venv/bin/python -m pip install -r requirements.txt || { echo "Installation failed: see the errors above."; return 1; }
    echo "$hash" > .venv/.req_hash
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
}

# ---------------------------------------------------------------- icona nel menu (Linux)
# Nella voce del menu l'icona è indicata col percorso completo: per nome, KDE non la trova finché
# non aggiorna la sua cache (di solito dal prossimo accesso).
add_to_menu() {
  if [ "$(uname)" != "Linux" ]; then
    echo "For now the menu icon is only available on Linux."; return 1
  fi
  if [ -e "$BIN" ] && ! grep -qF "$MARK" "$BIN"; then
    echo "$BIN already exists and is not from Dusty Keys: nothing changed."; return 1
  fi
  mkdir -p "$(dirname "$BIN")" "$(dirname "$DESKTOP")" "$(dirname "$ICON")" || return 1
  { echo "#!/usr/bin/env bash"
    echo "# $MARK"
    printf 'exec bash %q --background\n' "$PWD/start.sh"
  } > "$BIN" && chmod +x "$BIN" || return 1
  cp assets/icon-512.png "$ICON"
  cat > "$DESKTOP" <<EOF
[Desktop Entry]
# $MARK
Type=Application
Name=Dusty Keys
Comment=Piano transcription from YouTube and audio files
Exec="$BIN"
Icon=$ICON
StartupWMClass=chrome-127.0.0.1__player-Default
Terminal=false
Categories=AudioVideo;Audio;Music;
Keywords=piano;midi;transcription;youtube;
EOF
  refresh_menu
  echo "Done: Dusty Keys is in your applications menu, and the command is $BIN"
  echo "If you move this folder, run ./start.sh --add-to-menu again."
}

remove_from_menu() {
  local f
  for f in "$BIN" "$DESKTOP"; do
    [ -e "$f" ] && grep -qF "$MARK" "$f" && rm -f "$f"
  done
  rm -f "$ICON"
  refresh_menu
  echo "Done: the menu entry, the icon and the dusty-keys command have been removed."
}

refresh_menu() {
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" 2>/dev/null
  return 0
}

# ---------------------------------------------------------------- avvio senza terminale
notify() { command -v notify-send >/dev/null 2>&1 && notify-send -a "Dusty Keys" -i "$PWD/assets/icon-192.png" "Dusty Keys" "$1"; echo "$1"; }

# Apre Dusty Keys in una finestra sua, senza schede né barra degli indirizzi, se il browser
# predefinito lo permette (Chrome, Chromium, Brave, Edge, Vivaldi); altrimenti in una scheda.
open_page() {
  local url="http://127.0.0.1:$PORT/player" id dir line cmd=()
  id=$(xdg-settings get default-web-browser 2>/dev/null)
  case "${id,,}" in
    *chrome*|*chromium*|*brave*|*edge*|*vivaldi*)
      for dir in "$DATA" $(echo "${XDG_DATA_DIRS:-/usr/local/share:/usr/share}" | tr ':' ' ') \
                 "$DATA/flatpak/exports/share" /var/lib/flatpak/exports/share; do
        [ -f "$dir/applications/$id" ] || continue
        line=$(grep -m1 '^Exec=' "$dir/applications/$id" | sed -E 's/^Exec=//; s/ (%[a-zA-Z]|@@[a-z]?)//g; s/"//g')
        read -ra cmd <<< "$line"
        break
      done ;;
  esac
  # 9>&-: il browser resta aperto dopo l'app e non deve tenersi il blocco dell'avvio
  if [ ${#cmd[@]} -gt 0 ] && command -v "${cmd[0]}" >/dev/null 2>&1; then
    setsid "${cmd[@]}" --app="$url" >/dev/null 2>&1 9>&- &
  else
    setsid xdg-open "$url" >/dev/null 2>&1 9>&- &
  fi
}

# chi risponde sulla porta: 0 Dusty Keys, 1 nessuno, 2 un altro programma
probe() {
  local py=.venv/bin/python
  [ -x "$py" ] || py=python3
  "$py" - "$PORT" <<'EOF'
import json, sys, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # mai attraverso un proxy
try:
    with opener.open(f"http://127.0.0.1:{sys.argv[1]}/api/avvio", timeout=3) as r:
        sys.exit(0 if "id" in json.load(r) else 2)
except urllib.error.URLError as e:
    sys.exit(1 if isinstance(e.reason, ConnectionRefusedError) else 2)
except Exception:
    sys.exit(2)
EOF
}

background() {
  probe
  case $? in
    0) open_page; return ;;
    2) notify "Port $PORT is used by another program: close it, then try again."; return 1 ;;
  esac
  mkdir -p "$STATE" || return 1
  # un secondo clic mentre l'app sta partendo non ne avvia un'altra: il blocco dura quanto l'app
  exec 9> "$STATE/lock"
  if command -v flock >/dev/null 2>&1 && ! flock -n 9; then
    notify "Dusty Keys is already starting…"; return
  fi
  exec > "$LOG" 2>&1
  if [ -x .venv/bin/python ]; then notify "Starting…"
  else notify "First start: preparing the app, it can take a minute. Your browser will open when it is ready."
  fi
  setup || { notify "Dusty Keys could not start. Details are in $LOG"; return 1; }
  ( for _ in $(seq 60); do sleep 0.5; probe && { open_page; break; }; done ) 9>&- &   # la pagina si apre quando è pronta
  .venv/bin/python app.py --no-browser || { notify "Dusty Keys stopped because of an error. Details are in $LOG"; return 1; }
}

case "$1" in
  --add-to-menu) add_to_menu; exit ;;
  --remove-from-menu) remove_from_menu; exit ;;
  --background) background; exit ;;
esac

setup || exit 1
if [ "$1" != "--now" ]; then
  .venv/bin/python engines.py menu || exit 0
fi
echo "Press Ctrl+C to close the app."
.venv/bin/python app.py
echo "Dusty Keys closed."
