"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Installazione dei motori dalla pagina (⚙ → Engines), al posto del menu del terminale.

Ogni motore si installa in un processo a parte ("engines.py install <motore>"), lo stesso codice del
menu: qui se ne legge l'uscita per mostrare a che punto è. Un'installazione e una trascrizione non
vanno mai insieme (PIPELINE_LOCK): la prima può cambiare le librerie che la seconda sta usando.
"""

from __future__ import annotations

import copy
import importlib
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque

import batch
import engines
import transcriber

_lock = threading.Lock()
_state: dict = {"running": False, "queue": [], "current": None, "step": "", "detail": "", "percent": None,
                "started": None, "results": {}, "restart": False}
_log: deque[str] = deque(maxlen=400)
_proc: subprocess.Popen | None = None
_cancelled = False
_PERCENT = re.compile(r"^\s*(\d+)/(\d+) MB$")
# motori installati nell'ambiente dell'app: se PyTorch è già in uso la versione nuova vale dal riavvio
_MAIN_ENV = ("bytedance", "transkun", "demucs")


class InstallError(RuntimeError):
    pass


def is_running() -> bool:
    return _state["running"]


def snapshot() -> dict:
    with _lock:
        return {**copy.deepcopy(_state), "log": list(_log),
                "elapsed": time.time() - _state["started"] if _state["running"] else None}


def start(names: list[str], on_done=lambda: None) -> None:
    """Installa (o ripara) i motori indicati, uno dopo l'altro; se ne sta già installando altri si
    accodano. on_done viene chiamata dopo ogni motore, per aggiornare quelli disponibili."""
    global _cancelled
    names = [n for n in engines.ORDER if n in names]
    if not names:
        raise InstallError("Choose at least one engine.")
    if batch.is_running():
        raise InstallError("Songs are being transcribed: wait for the queue to finish, then install.")
    with _lock:
        if _state["running"] and _cancelled:
            raise InstallError("The previous installation is still stopping: try again in a moment.")
        for n in names:
            if n != _state["current"] and n not in _state["queue"]:
                _state["queue"].append(n)
                _state["results"].pop(n, None)
        if _state["running"]:
            return
        _cancelled = False
        _log.clear()
        _state.update(running=True, started=time.time(), step="", detail="", percent=None)
    threading.Thread(target=_worker, args=(on_done,), daemon=True, name="installazione").start()


def cancel() -> None:
    """Ferma il motore in corso e svuota la coda. Quello interrotto resta incompleto: si ripara
    rilanciando l'installazione."""
    global _cancelled
    with _lock:
        _cancelled = True
        _state["queue"].clear()
        proc = _proc
    if proc:
        transcriber._kill_group(proc)


def _worker(on_done) -> None:
    with transcriber.PIPELINE_LOCK:
        while True:
            with _lock:
                if _cancelled or not _state["queue"]:
                    _state.update(running=False, current=None, step="", detail="", percent=None)
                    return
                name = _state["queue"].pop(0)
                _state.update(current=name, step="Starting…", detail="", percent=None, started=time.time())
            torch_in_use = name in _MAIN_ENV and "torch" in sys.modules
            try:
                error = _install(name)
            except Exception as e:   # non deve mai lasciare la pagina ferma su "installing"
                error = str(e)
            importlib.invalidate_caches()   # i pacchetti appena installati si vedono senza riavviare
            with _lock:
                _state["results"][name] = "cancelled" if _cancelled else error
                if not error and torch_in_use:
                    _state["restart"] = True
            on_done()


def _install(name: str) -> str | None:
    """Installa un motore. Ritorna None se è riuscito, altrimenti l'errore."""
    global _proc
    error = None
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PIP_DISABLE_PIP_VERSION_CHECK="1")
    with transcriber.tracked_process([sys.executable, str(engines.ROOT / "engines.py"), "install", name],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding="utf-8", errors="replace", env=env) as proc:
        with _lock:
            _proc = proc
            stop = _cancelled   # annullata proprio mentre partiva
        if stop:
            transcriber._kill_group(proc)
        for line in proc.stdout:   # anche gli "a capo" delle percentuali (\r) separano le righe
            line = line.rstrip()
            if not line.strip():
                continue
            m = _PERCENT.match(line)
            with _lock:
                if m:
                    _state["percent"] = round(100 * int(m[1]) / max(1, int(m[2])))
                    continue
                _log.append(line)
                if line.startswith("==> "):
                    _state.update(step=line[4:], detail="", percent=None)
                else:
                    _state["detail"] = line.strip()[:200]
            if line.startswith(" ✗ "):
                error = re.sub(r"^ ✗ \S+\s+", "", line)
        code = proc.wait()
        with _lock:
            _proc = None
    return error or (None if code == 0 else f"installation stopped (code {code})")
