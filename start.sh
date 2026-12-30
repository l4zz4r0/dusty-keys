#!/usr/bin/env bash
# Dusty Keys · Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).
# Avvia Dusty Keys su Linux e macOS. Qui si crea solo l'ambiente (.venv): il resto, opzioni
# comprese, è in launcher.py. Deve funzionare con la bash 3.2 di macOS.
cd "$(dirname "$0")" || exit 1

# avviata dall'icona, su macOS mancano i programmi di Homebrew
[ "$(uname)" = "Darwin" ] && export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ ! -x .venv/bin/python ]; then
  # Mac Intel: per Python 3.13 non esiste un PyTorch
  MAX="(4, 0)"
  [ "$(uname -sm)" = "Darwin x86_64" ] && MAX="(3, 13)"
  PY=""
  for c in python3.12 python3.11 python3.13 python3; do
    if "$c" -c "import sys; sys.exit(not (3, 11) <= sys.version_info < $MAX)" >/dev/null 2>&1; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    echo "Dusty Keys needs Python 3.12 (3.11 is fine too). To install it:"
    if [ "$(uname)" = "Darwin" ]; then echo "    brew install python@3.12     (or download it from python.org)"
    else echo "    sudo apt install python3 python3-venv     (or your distribution's command)"
    fi
    exit 1
  fi
  echo "Creating the environment with $PY ($("$PY" --version))"
  "$PY" -m venv .venv || { rm -rf .venv; exit 1; }
  .venv/bin/python -m pip install --upgrade pip
fi

exec .venv/bin/python launcher.py "$@"
