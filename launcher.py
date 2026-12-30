"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Avvio di Dusty Keys su Linux, macOS e Windows. start.sh e start.bat creano l'ambiente (.venv) e
passano qui i loro argomenti:

    (nessuno)            nel terminale: menu dei motori, poi l'app; Ctrl+C la chiude
    --now                come sopra, ma salta il menu
    --local-only         l'app accetta connessioni solo da questo computer
    --add-to-menu        aggiunge l'icona alle applicazioni (menu, Launchpad o menu Start)
    --remove-from-menu   la toglie
    --background         senza terminale: è quello che fa l'icona

Solo libreria standard: deve funzionare anche prima che le dipendenze siano installate.
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WIN, MAC = os.name == "nt", sys.platform == "darwin"
HOME = Path.home()
PORT = int(os.environ.get("DUSTYKEYS_PORT", "7860"))
RESTART_CODE = 75   # app.py esce con questo codice quando chiede di essere riavviata
MARK = "created by Dusty Keys, start.sh --add-to-menu"   # riconosce i file messi da noi
# su Windows l'icona usa pythonw (senza finestra): i comandi vanno comunque lanciati con python
PYTHON = str(Path(sys.executable).with_name("python.exe")) if WIN else sys.executable

if WIN:
    STATE = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData/Local")) / "Dusty Keys"
elif MAC:
    STATE = HOME / "Library/Application Support/Dusty Keys"
else:
    STATE = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state")) / "dusty-keys"
LOG = STATE / "dusty-keys.log"
QUIET: dict = {}   # senza terminale: come lanciare i comandi perché scrivano nel log (vedi background)


# ---------------------------------------------------------------- preparazione

def pip_install(*args: str) -> bool:
    return subprocess.call([PYTHON, "-m", "pip", "install", "--disable-pip-version-check", *args], **QUIET) == 0


def prepare() -> None:
    """Dipendenze di base (solo se sono cambiate), yt-dlp e Deno."""
    venv = Path(sys.prefix)
    files = (ROOT / "requirements.txt", ROOT / "constraints.txt")
    stamp, wanted = venv / ".req_hash", hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()
    if not stamp.exists() or stamp.read_text().strip() != wanted:
        print("Installing the base dependencies…", flush=True)
        if not pip_install("-r", str(ROOT / "requirements.txt")):
            raise SystemExit("Installation failed: see the errors above.")
        stamp.write_text(wanted)

    # yt-dlp: YouTube cambia spesso e una versione vecchia di qualche mese smette di scaricare.
    # Una volta a settimana si aggiorna da solo (se manca la rete riprova al prossimo avvio).
    check = venv / ".ytdlp_check"
    if not check.exists() or time.time() - check.stat().st_mtime > 7 * 86400:
        print("Checking for yt-dlp updates (once a week)…", flush=True)
        if pip_install("-q", "--timeout", "15", "--retries", "1", "-U", "yt-dlp[default]"):
            check.touch()
        else:
            print("yt-dlp update failed (no network?): it will be retried next time you start the app.")

    # Deno: yt-dlp lo usa per sbloccare i download da YouTube
    os.environ["PATH"] = os.pathsep.join([str(Path(PYTHON).parent), os.environ.get("PATH", ""), str(HOME / ".deno/bin")])
    if not shutil.which("deno"):
        how = ("winget install DenoLand.Deno" if WIN else
               next((c for tool, c in (("pacman", "sudo pacman -S deno"), ("brew", "brew install deno"),
                                       ("dnf", "sudo dnf install deno")) if shutil.which(tool)),
                    "curl -fsSL https://deno.land/install.sh | sh"))
        print("\nWarning: Deno is missing. yt-dlp needs it to download from YouTube. To install it:\n"
              f"    {how}\n"
              "then restart Dusty Keys. The app works without Deno, but YouTube downloads may fail.\n", flush=True)


def app_env() -> dict:
    # UTF-8 ovunque: su Windows il log userebbe la codifica locale, che non ha simboli come ✔
    return dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")


def run_app(*args: str) -> int:
    """Esegue l'app e la rilancia se chiede il riavvio (dopo l'installazione di un motore)."""
    while True:
        code = subprocess.call([PYTHON, str(ROOT / "app.py"), *args], cwd=ROOT, env=app_env(), **QUIET)
        if code != RESTART_CODE:
            return code
        if "--no-browser" not in args:   # la pagina è già aperta e si ricarica da sola
            args = (*args, "--no-browser")


# ---------------------------------------------------------------- la pagina

def probe() -> str:
    """Chi risponde sulla porta: 'ours' (Dusty Keys), 'free' (nessuno) o 'other' (un altro programma)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # mai attraverso un proxy
    try:
        with opener.open(f"http://127.0.0.1:{PORT}/api/avvio", timeout=3) as r:
            return "ours" if "id" in json.load(r) else "other"
    except urllib.error.URLError as e:
        return "free" if isinstance(e.reason, ConnectionRefusedError) else "other"
    except Exception:
        return "other"


def _window_command(url: str) -> list[str] | None:
    """Comando che apre l'indirizzo in una finestra sua, senza schede, col browser predefinito. None
    se non è un browser che lo permette (Chrome, Chromium, Brave, Edge, Vivaldi)."""
    app = "--app=" + url
    known = ("chrome", "chromium", "brave", "edge", "vivaldi")
    if WIN:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations"
                                                      r"\UrlAssociations\https\UserChoice") as k:
            prog = winreg.QueryValueEx(k, "ProgId")[0]
        if not any(n in prog.lower() for n in known):
            return None
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command") as k:
            line = winreg.QueryValueEx(k, "")[0]
        exe = line.split('"')[1] if line.startswith('"') else line.split(" ")[0]
        return [exe, app]
    if MAC:
        prefs = HOME / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
        handlers = plistlib.loads(prefs.read_bytes()).get("LSHandlers", [])
        bundle = next((h.get("LSHandlerRoleAll", "") for h in handlers if h.get("LSHandlerURLScheme") == "https"), "")
        return ["open", "-n", "-b", bundle, "--args", app] if any(n in bundle.lower() for n in known) else None
    entry = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True, text=True).stdout.strip()
    if not any(n in entry.lower() for n in known):
        return None
    dirs = [data_home(), *map(Path, os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")),
            data_home() / "flatpak/exports/share", Path("/var/lib/flatpak/exports/share")]
    desktop = next(d / "applications" / entry for d in dirs if (d / "applications" / entry).exists())
    line = next(l[5:] for l in desktop.read_text(encoding="utf-8").splitlines() if l.startswith("Exec="))
    return [w for w in shlex.split(line) if not w.startswith(("%", "@@"))] + [app]


def open_page() -> None:
    url = f"http://127.0.0.1:{PORT}/player"
    try:
        cmd = _window_command(url)
    except Exception:   # browser non riconosciuto: va benissimo una scheda
        cmd = None
    if not cmd:
        if WIN:
            os.startfile(url)
            return
        cmd = ["open" if MAC else "xdg-open", url]
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **({} if WIN else {"start_new_session": True}))


# ---------------------------------------------------------------- avvio senza terminale

def notify(text: str, error: bool = False) -> None:
    print(text, flush=True)
    try:
        if WIN:
            if error:   # gli avvisi brevi non servono: l'app si apre in pochi secondi
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, text, "Dusty Keys", 0x10)
        elif MAC:
            script = ("on run a\ndisplay alert \"Dusty Keys\" message (item 1 of a)\nend run" if error else
                      "on run a\ndisplay notification (item 1 of a) with title \"Dusty Keys\"\nend run")
            subprocess.run(["osascript", "-e", script, text], capture_output=True)
        else:
            subprocess.run(["notify-send", "-a", "Dusty Keys", "-i", str(ROOT / "assets/icon-192.png"),
                            "Dusty Keys", text], capture_output=True)
    except OSError:
        pass


def lock():
    """Blocco che dura quanto questo processo: un secondo clic mentre l'app sta partendo non ne avvia
    un'altra. None se è già preso."""
    f = open(STATE / "lock", "a+")
    try:
        if WIN:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def background(*args: str) -> int:
    who = probe()
    if who == "ours":
        open_page()
        return 0
    if who == "other":
        notify(f"Port {PORT} is used by another program: close it, then try again.", error=True)
        return 1
    STATE.mkdir(parents=True, exist_ok=True)
    held = lock()
    if held is None:
        notify("Dusty Keys is already starting…")
        return 0
    sys.stdout = sys.stderr = log = open(LOG, "w", encoding="utf-8", buffering=1)
    QUIET.update(stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    if WIN:   # una console c'è ma non si vede, e la ereditano ffmpeg, pip e i motori: altrimenti
        QUIET["creationflags"] = subprocess.CREATE_NO_WINDOW   # ognuno aprirebbe la sua finestra nera
    notify("Starting…")

    def open_when_ready():
        for _ in range(60):
            time.sleep(0.5)
            if probe() == "ours":
                return open_page()
    try:
        prepare()
        threading.Thread(target=open_when_ready, daemon=True).start()
        code = run_app("--no-browser", *args)
    except SystemExit as e:
        print(e)
        code = 1
    if code:
        notify(f"Dusty Keys stopped because of an error. Details are in {LOG}", error=True)
    return code


# ---------------------------------------------------------------- icona fra le applicazioni

def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", HOME / ".local/share"))


def _linux_files() -> tuple[Path, Path, Path]:
    return (HOME / ".local/bin/dusty-keys", data_home() / "applications/dusty-keys.desktop",
            data_home() / "icons/hicolor/512x512/apps/dusty-keys.png")


def _ours(path: Path) -> bool:
    return path.exists() and MARK in path.read_text(encoding="utf-8", errors="replace")


def _add_linux() -> str:
    command, entry, icon = _linux_files()
    if command.exists() and not _ours(command):
        raise SystemExit(f"{command} already exists and is not from Dusty Keys: nothing changed.")
    for f in (command, entry, icon):
        f.parent.mkdir(parents=True, exist_ok=True)
    command.write_text(f"#!/usr/bin/env bash\n# {MARK}\nexec bash {shlex.quote(str(ROOT / 'start.sh'))} --background\n",
                       encoding="utf-8")
    command.chmod(0o755)
    shutil.copyfile(ROOT / "assets/icon-512.png", icon)
    # Icon col percorso completo: per nome, KDE non la trova finché non aggiorna la sua cache.
    # StartupWMClass è il nome che Chrome dà alla finestra: serve alla barra delle applicazioni.
    entry.write_text(f"""[Desktop Entry]
# {MARK}
Type=Application
Name=Dusty Keys
Comment=Piano transcription from YouTube and audio files
Exec="{command}"
Icon={icon}
StartupWMClass=chrome-127.0.0.1__player-Default
Terminal=false
Categories=AudioVideo;Audio;Music;
Keywords=piano;midi;transcription;youtube;
""", encoding="utf-8")
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", "-q", str(entry.parent)], capture_output=True)
    return f"Done: Dusty Keys is in your applications menu, and the command is {command}"


def _remove_linux() -> None:
    command, entry, icon = _linux_files()
    for f in (command, entry):
        if _ours(f):
            f.unlink()
    icon.unlink(missing_ok=True)


MAC_APP = HOME / "Applications/Dusty Keys.app"
MAC_ID = "io.github.l4zz4r0.dusty-keys"


def _mac_ours() -> bool:
    try:
        return plistlib.loads((MAC_APP / "Contents/Info.plist").read_bytes()).get("CFBundleIdentifier") == MAC_ID
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False


def _add_mac() -> str:
    if MAC_APP.exists() and not _mac_ours():
        raise SystemExit(f"{MAC_APP} already exists and is not from Dusty Keys: nothing changed.")
    _remove_mac()
    program, resources = MAC_APP / "Contents/MacOS/dusty-keys", MAC_APP / "Contents/Resources"
    program.parent.mkdir(parents=True)
    resources.mkdir()
    # l'app lancia l'avvio ed esce subito: se restasse aperta, macOS la direbbe "bloccata" e un
    # secondo clic non riaprirebbe la pagina
    program.write_text(f"#!/bin/bash\nnohup /bin/bash {shlex.quote(str(ROOT / 'start.sh'))} --background >/dev/null 2>&1 &\n",
                       encoding="utf-8")
    program.chmod(0o755)
    shutil.copyfile(ROOT / "assets/icon.icns", resources / "icon.icns")
    why = "Dusty Keys is installed in this folder."
    (MAC_APP / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": MAC_ID, "CFBundleName": "Dusty Keys", "CFBundleDisplayName": "Dusty Keys",
        "CFBundleExecutable": program.name, "CFBundleIconFile": "icon", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1", "LSMinimumSystemVersion": "11.0",
        "LSUIElement": True,   # niente icona che rimbalza nel Dock mentre parte
        "LSArchitecturePriority": ["arm64", "x86_64"],   # senza, sui Mac M1 e successivi può chiedere Rosetta
        "NSDownloadsFolderUsageDescription": why, "NSDocumentsFolderUsageDescription": why,
        "NSDesktopFolderUsageDescription": why}))
    return f"Done: Dusty Keys is in {MAC_APP.parent}: find it in Spotlight or Launchpad, and drag it to the Dock if you like."


def _remove_mac() -> None:
    if _mac_ours():
        shutil.rmtree(MAC_APP)


# i percorsi arrivano a PowerShell come variabili d'ambiente: nessun problema con spazi e apostrofi
_WIN_LINK = "$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'Dusty Keys.lnk'; "


def _powershell(script: str) -> None:
    env = dict(os.environ, DK_PYTHONW=str(Path(PYTHON).with_name("pythonw.exe")), DK_ROOT=str(ROOT))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "$ErrorActionPreference = 'Stop'; " + _WIN_LINK + script], env=env, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("Windows could not change the Start menu:\n" + r.stderr.strip())


def _add_windows() -> str:
    _powershell("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link); "
                "$s.TargetPath = $env:DK_PYTHONW; "
                "$s.Arguments = [char]34 + (Join-Path $env:DK_ROOT 'launcher.py') + [char]34 + ' --background'; "
                "$s.WorkingDirectory = $env:DK_ROOT; "
                "$s.IconLocation = (Join-Path $env:DK_ROOT 'assets\\icon.ico'); "
                "$s.Description = 'Piano transcription from YouTube and audio files'; $s.Save()")
    return "Done: Dusty Keys is in the Start menu. Right-click it there to pin it to Start or to the taskbar."


def _remove_windows() -> None:
    _powershell("if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }")


def add_to_menu() -> None:
    print(_add_windows() if WIN else _add_mac() if MAC else _add_linux())
    print("If you move this folder, add it to the menu again.")


def remove_from_menu() -> None:
    (_remove_windows if WIN else _remove_mac if MAC else _remove_linux)()
    print("Done: Dusty Keys is no longer in the applications menu.")


# ----------------------------------------------------------------

def main() -> int:
    args = sys.argv[1:]
    unknown = [a for a in args if a not in ("--now", "--local-only", "--add-to-menu", "--remove-from-menu", "--background")]
    if unknown:
        print(f"Unknown option: {unknown[0]}\nOptions: --now, --local-only, --add-to-menu, --remove-from-menu")
        return 2
    extra = [a for a in args if a == "--local-only"]
    if "--remove-from-menu" in args:
        remove_from_menu()
        return 0
    if "--background" in args:
        return background(*extra)
    prepare()
    if "--add-to-menu" in args:
        add_to_menu()
        return 0
    if "--now" not in args and subprocess.call([PYTHON, str(ROOT / "engines.py"), "menu"], env=app_env()):
        return 0
    print("Press Ctrl+C to close the app.", flush=True)
    signal.signal(signal.SIGINT, lambda *_: None)   # Ctrl+C lo gestisce l'app: qui si aspetta che finisca
    code = run_app(*extra)
    print("Dusty Keys closed.")
    return code


if __name__ == "__main__":
    sys.exit(main())
