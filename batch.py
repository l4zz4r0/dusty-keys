"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Coda di trascrizione di Dusty Keys: più brani (video di una playlist YouTube o file audio)
trascritti uno dopo l'altro con le stesse impostazioni.

- Gira in un thread del server: chiudere la pagina del browser non la ferma; Ctrl+C sì.
- Ogni brano finito va subito nell'archivio e i suoi file temporanei vengono cancellati
  (su molti sistemi /tmp sta in RAM: una playlist lunga la riempirebbe).
- Un brano che fallisce non ferma gli altri.
- "Ferma" lascia finire il brano in corso e salta i successivi.
- È l'unico modo di trascrivere dal pannello Trascrivi del piano roll: un brano o una playlist
  intera passano tutti da qui. I lavori finiti restano nell'elenco (con i loro risultati) finché
  non vengono tolti; "run" raggruppa quelli di una stessa coda, per l'indicatore 8/20.
"""

from __future__ import annotations

import copy
import shutil
import threading
import time
from pathlib import Path

import archive
import transcriber

_lock = threading.Lock()
_state: dict = {"running": False, "stop": False, "items": [], "started": None, "finished": None,
                "run": 0, "next_id": 1}
KEEP_ITEMS = 300        # lavori ricordati al massimo (i più vecchi finiti escono dall'elenco)
KEEP_AUDIO = 10         # audio usati per la trascrizione conservati per l'ascolto (i più recenti)
UPLOAD_DIR = transcriber.WORK_DIR / "caricati"   # file audio caricati dal pannello Trascrivi
AUDIO_DIR = transcriber.WORK_DIR / "ascolto"     # audio usati (pulito, separato…) dei lavori finiti
_KEEP_DIRS = {"caricati", "ascolto"}


class QueueError(RuntimeError):
    pass


def is_running() -> bool:
    return _state["running"]


def add(items: list[dict], settings: dict) -> dict:
    """Aggiunge brani alla coda con le loro impostazioni (argomenti di transcriber.run_pipeline:
    models, clean, fix_tuning, separate, …). Se la coda è ferma ne parte una nuova, altrimenti i
    brani si accodano a quella in corso.
    items: [{"kind": "youtube"|"file", "src": link o percorso, "title": str, "duration": s|None,
             "meta": {artista/album/traccia} facoltativo, "song": cartella dell'archivio in cui
             salvare (ritrascrizione dall'Archivio) facoltativo}]
    Ritorna {"added": n, "appended": True se accodati a una coda già in corso}."""
    if not items:
        raise QueueError("Choose at least one song.")
    with _lock:
        appended = _state["running"]
        if not appended:
            _state["run"] += 1
        new = []
        for it in items:
            new.append({**it, "settings": dict(settings), "state": "attesa", "phase": "", "frac": 0.0,
                        "msg": "", "seconds": None, "target": it.get("song"), "song": None, "files": 0,
                        "results": [], "audio": None, "id": _state["next_id"], "run": _state["run"],
                        "added": time.time(), "started": None})
            _state["next_id"] += 1
        _state["items"].extend(new)
        _trim()
        if appended:
            _state["stop"] = False
        else:
            _state.update(running=True, stop=False, started=time.time(), finished=None, settings=dict(settings))
    if not appended:
        threading.Thread(target=_worker, daemon=True, name="coda").start()
    return {"added": len(new), "appended": appended}


def start(items: list[dict], settings: dict) -> dict:
    return add(items, settings)


def stop() -> None:
    """Il brano in corso finisce, quelli in attesa vengono saltati."""
    with _lock:
        if _state["running"]:
            _state["stop"] = True
            for it in _state["items"]:
                if it["state"] == "attesa":
                    it.update(state="saltato", msg="queue stopped")


def snapshot() -> dict:
    with _lock:
        return copy.deepcopy(_state)


def current_run(st: dict) -> list[dict]:
    """I lavori della coda in corso o dell'ultima finita (per l'indicatore 8/20)."""
    return [i for i in st["items"] if i.get("run") == st.get("run")]


def _trim() -> None:
    """Tiene l'elenco entro KEEP_ITEMS togliendo i lavori finiti più vecchi (chiamata con _lock)."""
    extra = len(_state["items"]) - KEEP_ITEMS
    if extra > 0:
        # prima i conclusi e i falliti; i saltati (coda fermata, da riprendere) solo se non basta
        old = ([i for i in _state["items"] if i["state"] in ("fatto", "fallito")]
               + [i for i in _state["items"] if i["state"] == "saltato"])[:extra]
        for i in old:
            _forget(i)


def _forget(item: dict) -> None:
    """Toglie un lavoro dall'elenco, con il suo file caricato e l'audio conservato (con _lock)."""
    _state["items"].remove(item)
    for path in (item.get("audio"), item["src"] if item.get("kind") == "file" else None):
        if path and Path(path).parent in (UPLOAD_DIR, AUDIO_DIR):
            Path(path).unlink(missing_ok=True)


def remove(item_id: int) -> None:
    """Toglie dall'elenco un lavoro in attesa o finito (non quello in corso)."""
    with _lock:
        item = next((i for i in _state["items"] if i["id"] == item_id), None)
        if item is None:
            raise QueueError("This job is no longer in the list.")
        if item["state"] == "corso":
            raise QueueError("The song in progress can't be removed: use “Stop queue” and the queue stops once it is done.")
        _forget(item)


def clear_finished() -> int:
    """Toglie dall'elenco i lavori conclusi e quelli non riusciti. I saltati (coda fermata)
    restano: si riprendono con resume_skipped() o si tolgono uno per uno."""
    with _lock:
        done = [i for i in _state["items"] if i["state"] in ("fatto", "fallito")]
        for i in done:
            _forget(i)
    return len(done)


def retry(item_id: int) -> dict:
    """Rimette in coda un lavoro non riuscito o saltato, con le stesse impostazioni."""
    with _lock:
        item = next((i for i in _state["items"] if i["id"] == item_id), None)
        if item is None:
            raise QueueError("This job is no longer in the list.")
        if item["state"] not in ("fallito", "saltato"):
            raise QueueError("Only failed or skipped jobs can be retried.")
        if item.get("kind") == "file" and not Path(item["src"]).exists():
            raise QueueError("The audio file is gone: upload it again.")
        _state["items"].remove(item)
    again = {k: item[k] for k in ("kind", "src", "title", "duration") if k in item}
    for k in ("meta", "name", "song"):
        if item.get(k) is not None:
            again[k] = item[k]
    if item.get("target"):
        again["song"] = item["target"]
    return add([again], item["settings"])


def resume_skipped() -> dict:
    """Rimette in coda tutti i lavori saltati (coda fermata), nell'ordine in cui erano stati
    aggiunti e ciascuno con le sue impostazioni. Se la coda sta ancora finendo un brano, si
    accodano dopo di quello. I file caricati che non esistono più vengono lasciati dove sono."""
    with _lock:
        skipped = [i for i in _state["items"] if i["state"] == "saltato"]
        if not skipped:
            raise QueueError("There are no skipped songs to resume.")
        ok, missing = [], 0
        for item in skipped:
            if item.get("kind") == "file" and not Path(item["src"]).exists():
                missing += 1
                continue
            _state["items"].remove(item)
            ok.append(item)
    for item in ok:   # uno alla volta: il primo avvia la coda se è ferma, gli altri si accodano
        again = {k: item[k] for k in ("kind", "src", "title", "duration") if k in item}
        for k in ("meta", "name", "song"):
            if item.get(k) is not None:
                again[k] = item[k]
        if item.get("target"):
            again["song"] = item["target"]
        add([again], item["settings"])
    return {"resumed": len(ok), "missing": missing}


def _set(item: dict, **kw) -> None:
    with _lock:
        item.update(kw)


def _worker() -> None:
    while True:
        with _lock:   # prossimo brano in attesa; se non ce ne sono la coda finisce (in modo atomico)
            item = next((i for i in _state["items"] if i["state"] == "attesa"), None)
            if item is not None:
                item["started"] = time.time()
            if item is None:
                _state["running"] = False
                _state["finished"] = time.time()
                return
            item["state"] = "corso"
        try:
            _run_one(item, item["settings"])
        except Exception as e:   # non deve mai fermare la coda
            _set(item, state="fallito", msg=str(e)[:300])


def _run_one(item: dict, settings: dict) -> None:
    t0 = time.time()
    _set(item, state="corso", phase="waiting for the engine installation to finish…"
         if transcriber.PIPELINE_LOCK.locked() else "")
    try:
        # un solo lavoro sulla GPU alla volta. Archiviazione e pulizia
        # avvengono qui dentro: liberata la GPU, un'altra trascrizione potrebbe creare le sue
        # cartelle, che non vanno toccate.
        with transcriber.PIPELINE_LOCK:
            before = set(transcriber.WORK_DIR.iterdir())
            try:
                res = transcriber.run_pipeline(
                    audio_file=item["src"] if item["kind"] == "file" else None,
                    youtube_url=item["src"] if item["kind"] == "youtube" else None,
                    progress=lambda frac, desc="": _set(item, phase=desc, **({"frac": float(frac)}
                                                         if isinstance(frac, (int, float)) else {})),
                    **settings)
                if item.get("name"):
                    # titolo e dati scelti nel pannello Trascrivi: valgono così come sono
                    # (un campo vuoto resta vuoto, senza essere riempito dai dati di YouTube)
                    res["name"] = item["name"]
                    res["meta"] = {}
                if item.get("meta"):
                    res["meta_override"] = item["meta"]   # artista/album scelti per la coda
                saved = archive.save_results(res, transcriber.safe_filename, song=item.get("target"))
                audio = _keep_audio(item, res.get("processed_audio"))
            finally:
                # i MIDI sono in archivio: via audio e file intermedi del brano, anche se è
                # fallito. Le cartelle nuove sono solo quelle di questo brano.
                keep = before | {transcriber.WORK_DIR / d for d in _KEEP_DIRS}
                for d in set(transcriber.WORK_DIR.iterdir()) - keep:
                    if d.is_dir():
                        shutil.rmtree(d, ignore_errors=True)
        failed = [r["label"] for r in res["results"] if r.get("error")]
        msg = f"{len(saved['files'])} MIDI in the archive"
        if failed:
            msg += " · failed: " + ", ".join(failed)
        stats = {r["label"]: r.get("stats") or {} for r in res["results"] if not r.get("error")}
        results = [{"label": label, "file": name, "notes": stats.get(label, {}).get("note"),
                    "pedal": stats.get(label, {}).get("pedale"), "merged": stats.get(label, {}).get("unite"),
                    "trimmed": stats.get(label, {}).get("accorciate")}
                   for label, name in saved.get("piano", [])]
        _set(item, state="fatto", phase="", frac=1.0, msg=msg, song=saved["song"], files=len(saved["files"]),
             # una ritrascrizione resta col titolo del brano dell'archivio, non quello del video
             title=item["title"] if item.get("target") else (res.get("name") or item["title"]),
             results=results, audio=audio,
             errors=[{"label": r["label"], "error": str(r["error"])[:200]} for r in res["results"] if r.get("error")])
    except Exception as e:   # TranscriptionError o imprevisti: il brano fallisce, la coda continua
        first = _short_error(str(e))
        _set(item, state="fallito", phase="", msg=first[:300])
        print(f"[Dusty Keys] Queue: “{item['title']}” failed: {first}", flush=True)
    finally:
        _set(item, seconds=time.time() - t0)
        if item.get("kind") == "file" and Path(item["src"]).parent == UPLOAD_DIR and item["state"] == "fatto":
            Path(item["src"]).unlink(missing_ok=True)   # file caricato: trascritto, non serve più


def _short_error(text: str) -> str:
    """Un errore in una riga: la prima e, se annuncia solo cosa si stava facendo («Error during …:»),
    anche l'ultima, dove i programmi esterni scrivono la causa."""
    lines = [l.strip() for l in text.splitlines() if l.strip()] or [text]
    return f"{lines[0]} {lines[-1]}" if lines[0].endswith(":") and len(lines) > 1 else lines[0]


def _keep_audio(item: dict, path) -> str | None:
    """Conserva l'audio usato per la trascrizione (pulito, intonato o separato) per ascoltarlo
    dal pannello; solo gli ultimi KEEP_AUDIO, per non riempire il disco."""
    if not path or not Path(path).exists():
        return None
    try:
        AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        dst = AUDIO_DIR / f"{item['id']}{Path(path).suffix or '.wav'}"
        shutil.copy2(path, dst)
        files = sorted(AUDIO_DIR.iterdir(), key=lambda f: f.stat().st_mtime)
        for old in files[:-KEEP_AUDIO]:
            old.unlink(missing_ok=True)
            with _lock:
                for i in _state["items"]:
                    if i.get("audio") == str(old):
                        i["audio"] = None
        return str(dst)
    except OSError:
        return None
