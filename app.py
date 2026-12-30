"""Dusty Keys: trascrizione di pianoforte da vecchi dischi, con piano roll interattivo.

L'interfaccia è una pagina sola, il piano roll (player/index.html), con due pannelli: Archivio
(player/archivio.html) e Trascrivi (player/trascrivi.html). Qui ci sono il server e le sue API.

Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Ascolta su tutta la rete locale: da iPad, Mac o altri PC basta aprire l'indirizzo mostrato
all'avvio. Opzioni:
    --no-browser    non apre il browser
    --local-only    accetta connessioni solo da questo computer
Variabili d'ambiente: DUSTYKEYS_PORT (porta, predefinita 7860).
"""

import argparse
import asyncio
import logging
import os
import re
import shutil
import signal
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

import archive
import batch
import engines
import installer
import transcriber
from launcher import RESTART_CODE
from audio_prep import CLEAN_LABELS
from transcriber import WORK_DIR, TranscriptionError, safe_filename, stop_running

PORT = int(os.environ.get("DUSTYKEYS_PORT", "7860"))
ASSETS_DIR = Path(__file__).parent / "assets"
PLAYER_DIR = Path(__file__).parent / "player"
PLAYER = PLAYER_DIR / "index.html"


# ---------------------------------------------------------------- motori e opzioni
MODELS = ["aria", "bytedance", "transkun"]   # in ordine alfabetico; il primo installato è quello proposto
MODEL_NAMES = {"bytedance": "ByteDance", "transkun": "Transkun", "aria": "Aria-AMT"}
STATUS = engines.status()   # aggiornato da refresh_engines() quando se ne installa uno
# separazione: (etichetta, valore, motore che serve). Con RoFormer installato, la sua rimozione
# della voce viene prima ed è indicata come consigliata: nella prova su "My Baby (Squeeze Me
# Again)" ha tenuto più pianoforte (89% contro 81% delle note confermate da un'altra app) e
# lasciato circa il 40% di voce in meno di Demucs.
SEP_NEEDS = {"voce": "demucs", "voce_roformer": "roformer", "piano": "demucs"}


def separation_options():
    if STATUS.get("roformer"):
        return [("None", "nessuna", None),
                ("Remove vocals (RoFormer, recommended)", "voce_roformer", "roformer"),
                ("Remove vocals (Demucs)", "voce", "demucs"),
                ("Isolate the piano", "piano", "demucs")]
    return [("None", "nessuna", None), ("Remove vocals", "voce", "demucs"),
            ("Remove vocals (RoFormer)", "voce_roformer", "roformer"),
            ("Isolate the piano", "piano", "demucs")]


CLEAN_CHOICES = [(label, value) for value, label in CLEAN_LABELS.items()]


def refresh_engines():
    STATUS.update(engines.status())


def default_model():
    return next((m for m in MODELS if STATUS[m]), "aria")


def _fmt_secs(sec) -> str:
    if sec is None:
        return ""
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s_ = divmod(rem, 60)
    return f"{h} h {m:02d} min" if h else f"{m}:{s_:02d}"


# ---------------------------------------------------------------- server
app = FastAPI()


# logo, icone e colori comuni cambiano con gli aggiornamenti: il browser deve sempre chiedere
# se sono cambiati (altrimenti, soprattutto Safari, continua a mostrare il logo vecchio)
@app.middleware("http")
async def _no_cache_assets(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/dk-assets/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# Le pagine del player e dell'Archivio cambiano con gli aggiornamenti dell'app: il browser deve
# sempre chiedere al server se sono cambiate (Safari altrimenti tiene a lungo la copia vecchia).
# In più il loro indirizzo contiene la versione, così una copia vecchia non viene mai riusata.
NO_CACHE = {"Cache-Control": "no-cache"}


BOOT_ID = f"{time.time():.0f}-{os.getpid()}"   # cambia a ogni avvio: la pagina principale si ricarica


@app.get("/api/avvio")
def boot_id():
    return JSONResponse({"id": BOOT_ID}, headers=NO_CACHE)


@app.get("/player")
def player():
    return FileResponse(PLAYER, media_type="text/html", headers=NO_CACHE)


# L'app è il piano roll, con Archivio e Trascrivi nei suoi pannelli
@app.get("/")
def home():
    return RedirectResponse("/player", status_code=307)


@app.get("/trascrivi-ui")
def transcribe_page():
    return FileResponse(PLAYER_DIR / "trascrivi.html", media_type="text/html", headers=NO_CACHE)


# Il piano roll (con l'Archivio) si installa come app a tutto schermo: Chrome lo propone dal
# menu ("Installa Dusty Keys"), Safari su iPad con "Aggiungi alla schermata Home".
@app.get("/manifest.webmanifest")
def web_manifest():
    return JSONResponse({
        "name": "Dusty Keys", "short_name": "Dusty Keys",
        "description": "Piano roll and archive of transcriptions from old records",
        "start_url": "/player", "scope": "/", "display": "standalone",
        "background_color": "#15110d", "theme_color": "#15110d", "lang": "en",
        "icons": [{"src": "/dk-assets/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/dk-assets/icon-512.png", "sizes": "512x512", "type": "image/png"},
                  {"src": "/dk-assets/logo.svg", "sizes": "any", "type": "image/svg+xml"}],
    }, media_type="application/manifest+json", headers=NO_CACHE)


# ---------------------------------------------------------------- motori, indirizzi e chiusura (⚙)
def _is_local(request: Request) -> bool:
    """True se la richiesta viene dal computer su cui gira l'app. Si controlla anche il nome usato
    nell'indirizzo (Host): un sito aperto nel browser del PC potrebbe altrimenti farsi passare per
    la pagina di Dusty Keys facendo puntare un suo dominio a 127.0.0.1."""
    client = (request.client.host if request.client else "").removeprefix("::ffff:")
    name = request.url.hostname or ""
    own = {"127.0.0.1", "::1"}
    if client not in own or name not in own | {"localhost"}:
        own |= own_ips()
    return client in own and name in own | {"localhost", socket.gethostname().lower(), f"{host_name().lower()}.local"}


def _local_only(request: Request) -> None:
    """Installare motori e spegnere l'app si può solo dal computer che la fa girare. L'intestazione
    X-Dusty-Keys la può mettere solo la pagina dell'app: gli altri siti verrebbero fermati dal browser."""
    if not _is_local(request) or request.headers.get("x-dusty-keys") != "1":
        raise HTTPException(403, "This can only be done on the computer running Dusty Keys.")


@app.get("/api/system")
def system_info(request: Request):
    """Quello che serve al pannello ⚙ e alla finestra Engines."""
    gpu = engines.gpu_compute_capability() is not None
    recommended = ("aria", "roformer") if gpu else ("bytedance", "demucs")

    def blocked(n):
        if n == "aria" and not gpu:
            return "Not available on Macs" if sys.platform == "darwin" else "Needs an NVIDIA graphics card"
        if n == "aria" and not shutil.which("git"):
            return "Needs git: install it and reload this page"
        if n == "roformer" and engines.INTEL_MAC:
            return "Not available for Intel Macs: use Demucs instead"
        return ""
    return JSONResponse({
        "version": engines.app_version(), "local": _is_local(request),
        "addresses": [] if LOCAL_ONLY else network_addresses(),
        "deno": bool(shutil.which("deno") or (Path.home() / ".deno/bin/deno").exists()),
        "transcribing": batch.is_running(), "ready": any(STATUS[m] for m in MODELS),
        "engines": [{"id": n, "label": engines.INFO[n][0], "what": engines.INFO[n][1], "size": engines.INFO[n][2],
                     "separator": n in engines.SEPARATORS, "state": engines.state(n), "blocked": blocked(n),
                     "recommended": n in recommended} for n in engines.ORDER],
        "install": installer.snapshot()}, headers=NO_CACHE)


@app.get("/api/engines/progress")
def engines_progress():
    return JSONResponse(installer.snapshot(), headers=NO_CACHE)


@app.post("/api/engines/{name}/install")
def engines_install(name: str, request: Request):
    _local_only(request)
    try:
        installer.start([name], refresh_engines)
    except installer.InstallError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/engines/cancel")
def engines_cancel(request: Request):
    _local_only(request)
    installer.cancel()
    return {"ok": True}


@app.post("/api/quit")
def quit_app(request: Request, restart: bool = False):
    """Come Ctrl+C nel terminale; con restart=true l'app riparte subito."""
    global RESTART
    _local_only(request)
    RESTART = restart
    threading.Timer(0.3, SERVER.handle_exit, (signal.SIGINT, None)).start()   # dopo aver risposto
    return {"ok": True}


# ---------------------------------------------------------------- archivio
ARCHIVE_PAGE = PLAYER_DIR / "archivio.html"


def _archive_call(fn, *args):
    try:
        return fn(*args)
    except archive.ArchiveError as e:
        raise HTTPException(404, str(e))


@app.get("/archivio-ui")
def archive_page():
    return FileResponse(ARCHIVE_PAGE, media_type="text/html", headers=NO_CACHE)


@app.get("/api/archivio")
def archive_list():
    return JSONResponse(archive.list_songs())


@app.get("/api/archivio/{song}")
def archive_song(song: str):
    return JSONResponse(_archive_call(archive.get_song, song))


@app.get("/archivio/{song}/{file}")
def archive_file(song: str, file: str):
    path = _archive_call(archive.midi_path, song, file)
    if not path.exists():
        raise HTTPException(404, "File not found.")
    # no-cache: una versione nuova può prendere il nome di una cancellata (…_aria.mid): senza,
    # il browser mostrerebbe la copia vecchia. I MIDI sono piccoli: riscaricarli non pesa.
    return FileResponse(path, media_type="audio/midi", filename=file, headers=NO_CACHE)


# trasposizione ricordata per una versione (?file=nome.mid): il MIDI in archivio non cambia
@app.get("/api/archivio/{song}/transpose")
def archive_get_transpose(song: str, file: str = ""):
    if not file:
        raise HTTPException(400, "The version is missing.")
    return {"transpose": _archive_call(archive.get_transpose, song, file)}


@app.put("/api/archivio/{song}/transpose")
async def archive_set_transpose(song: str, request: Request, file: str = ""):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid data.")
    value = body.get("transpose") if isinstance(body, dict) else None
    file = file or (body.get("file") if isinstance(body, dict) else "") or ""
    if not file:
        raise HTTPException(400, "The version is missing.")
    return {"transpose": _archive_call(archive.set_transpose, song, file, value)}


@app.delete("/api/archivio/{song}/{file}")
def archive_delete_version(song: str, file: str):
    _archive_call(archive.delete_version, song, file)
    return {"ok": True}


@app.patch("/api/archivio/{song}")
async def archive_update_meta(song: str, request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid data.")
    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid data.")
    meta = {k: body[k] for k in archive.EDIT_KEYS + ("favorite",) if k in body}
    return _archive_call(archive.update_meta, song, meta)


@app.get("/api/archivio-album")
def archive_album_zip(album: str, artist: str = "", preferite: int = 0):
    name, data = _archive_call(archive.album_zip, artist, album, bool(preferite))
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/api/opzioni")
def transcription_options():
    """Motori e opzioni per il modulo «Ritrascrivi» dell'Archivio."""
    return {
        "engines": [{"id": m, "label": MODEL_NAMES[m], "ready": bool(STATUS.get(m))}
                    for m in MODELS],   # in ordine alfabetico, come nel tab Trascrivi
        "clean": [{"label": l, "value": v} for l, v in CLEAN_CHOICES],
        "separations": [{"label": l, "value": v, "ready": need is None or bool(STATUS.get(need)),
                         "engine": engines.INFO[need][0] if need else None}
                        for l, v, need in separation_options()],
        "demucs": bool(STATUS.get("demucs")),
        "default_model": default_model(),
        "default_separation": "voce_roformer" if STATUS.get("roformer") else "nessuna",
    }


@app.get("/api/coda")
def queue_targets():
    """Stato dei brani della coda che sono ritrascrizioni di brani dell'archivio."""
    st = batch.snapshot()
    return {"running": st["running"],
            "items": [{"song": i["target"], "state": i["state"], "msg": i["msg"]}
                      for i in st["items"] if i.get("target")]}


@app.get("/api/stato")
def work_status():
    """Lavori in corso per l'indicatore del pulsante "Trascrivi" del piano roll: brani conclusi
    su totale della coda, brano e fase in corso."""
    st = batch.snapshot()
    items = batch.current_run(st)
    cur = next((i for i in items if i["state"] == "corso"), None)
    queue = None
    if items:
        queue = {"running": st["running"], "total": len(items),
                 "done": sum(i["state"] in ("fatto", "fallito", "saltato") for i in items),
                 "failed": sum(i["state"] == "fallito" for i in items),
                 "skipped": sum(i["state"] == "saltato" for i in items),
                 "current": {"title": cur.get("title") or "", "phase": cur.get("phase") or ""} if cur else None,
                 "finished": st.get("finished"), "started": st.get("started")}
    return {"now": time.time(), "queue": queue}


@app.post("/api/archivio/{song}/ritrascrivi")
async def archive_retranscribe(song: str, request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid data.")
    # da quale registrazione: una delle fonti già usate (1, 2…) oppure un link nuovo, per esempio
    # un riversamento migliore dello stesso 78 giri; le nuove versioni si aggiungono a questo brano
    title, sources = _archive_call(archive.song_sources, song)
    new_url = str(body.get("url") or "").strip()
    if new_url:
        if transcriber.is_playlist_url(new_url):
            raise HTTPException(400, "This is a playlist link: a link to a single video is needed.")
        if not _YT_VIDEO.search(new_url):
            raise HTTPException(400, "This doesn't look like a YouTube video link.")
        url = new_url
    else:
        try:
            n = int(body.get("source") or len(sources))
        except (TypeError, ValueError):
            n = len(sources)
        if not sources:
            raise HTTPException(400, "This song comes from an audio file, which is not kept: "
                                     "use “New source” with a YouTube link, or upload the file again from the Transcribe panel.")
        url = sources[max(1, min(len(sources), n)) - 1]
    settings = _settings_from(body)
    try:
        return batch.add([{"kind": "youtube", "src": url, "title": title, "duration": None, "song": song}],
                         settings)
    except batch.QueueError as e:
        raise HTTPException(400, str(e))


_YT_VIDEO = re.compile(r"(youtube\.com/(watch|shorts/|live/)|youtu\.be/|music\.youtube\.com/watch)", re.I)


def _settings_from(body: dict) -> dict:
    """Impostazioni di trascrizione scelte nel pannello Trascrivi o nel modulo Ritrascrivi,
    controllate: argomenti di transcriber.run_pipeline per la coda."""
    models = [m for m in MODELS if m in (body.get("models") or [])]
    if not models:
        raise HTTPException(400, "Choose at least one engine.")
    missing = [m for m in models if not STATUS.get(m)]
    if missing:
        raise HTTPException(400, f"{MODEL_NAMES[missing[0]]} is not installed: {engines.INSTALL_HINT}.")
    sep = transcriber.separation_mode(body.get("separate"))
    need = SEP_NEEDS.get(sep)
    if need and not STATUS.get(need):
        raise HTTPException(400, f"{engines.INFO[need][0]} is not installed.")
    clean = body.get("clean") if body.get("clean") in [v for _, v in CLEAN_CHOICES] else "nessuna"
    device = body.get("device") if body.get("device") in ("auto", "cuda", "mps", "cpu") else "auto"

    def num(key, lo, hi, default=0):
        try:
            return max(lo, min(hi, float(body.get(key) or default)))
        except (TypeError, ValueError):
            return default
    settings = dict(models=models, clean=clean, fix_tuning=bool(body.get("fix_tuning", True)),
                    merge_repeated=bool(body.get("merge_repeated", False)), trim_long=bool(body.get("trim_long", False)),
                    separate=sep, device_pref=device, min_velocity=int(num("min_velocity", 0, 60)),
                    min_duration_ms=int(num("min_duration_ms", 0, 100)))
    if body.get("use_range"):
        start, end = num("start", 0, 36000), num("end", 0, 36000, 60)
        if end <= start:
            raise HTTPException(400, "The end of the range must come after its start.")
        settings.update(start=start, end=end)
    return settings


def settings_text(cfg: dict) -> str:
    """Le impostazioni di un lavoro in una riga, per l'elenco dei lavori."""
    parts = [" + ".join(MODEL_NAMES.get(m, m) for m in cfg.get("models", []))]
    sep = transcriber.separation_mode(cfg.get("separate"))
    if sep != "nessuna":
        parts.append({"voce": "vocals removed (Demucs)", "voce_roformer": "vocals removed (RoFormer)",
                      "piano": "piano isolated"}[sep])
    if cfg.get("clean") and cfg["clean"] != "nessuna":
        parts.append(f"{CLEAN_LABELS[cfg['clean']].lower()} cleanup")
    if not cfg.get("fix_tuning", True):
        parts.append("original pitch")
    if cfg.get("merge_repeated"):
        parts.append("split notes joined")
    if cfg.get("trim_long"):
        parts.append("faded notes shortened")
    if cfg.get("start") is not None:
        parts.append(f"only {_fmt_secs(cfg['start'])}–{_fmt_secs(cfg['end'])}")
    return " · ".join(p for p in parts if p)


# ---------------------------------------------------------------- pannello Trascrivi
def _video_id(url: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else ""


def _archived_videos() -> dict:
    """Video già trascritti: id del video -> titolo del brano nell'archivio."""
    out = {}
    for s in archive.list_songs():
        for v in s["versions"]:
            vid = _video_id(v.get("source") or "")
            if vid:
                out.setdefault(vid, s["title"])
    return out


@app.post("/api/trascrivi/link")
async def transcribe_link(request: Request):
    """Link incollato nel pannello: per un video i dati del brano da controllare, per una
    playlist l'elenco dei brani (con quelli già in archivio) e artista e album probabili."""
    try:
        url = str((await request.json()).get("url") or "").strip()
    except (ValueError, AttributeError):
        raise HTTPException(400, "Invalid data.")
    if transcriber.is_playlist_url(url):
        try:
            title, entries, guess = await asyncio.to_thread(transcriber.list_playlist, url)
        except TranscriptionError as e:
            raise HTTPException(400, str(e))
        if not entries:
            raise HTTPException(400, "The playlist is empty or only contains unavailable videos.")
        done = _archived_videos()
        return {"kind": "playlist", "title": title, "artist": guess["artist"], "album": guess["album"],
                "entries": [{"url": e["url"], "index": e["index"], "duration": e["duration"],
                             "title": transcriber.strip_artist(e["title"], guess["artist"]),
                             "archived": _video_id(e["url"]) in done} for e in entries]}
    if not _YT_VIDEO.search(url):
        raise HTTPException(400, "This doesn't look like a YouTube video or playlist link.")
    info = await asyncio.to_thread(transcriber.youtube_info, url)
    archived = _archived_videos().get(_video_id(url))
    return {"kind": "video", "url": url, "read": bool(info), "title": info.get("title") or "",
            "artist": info.get("artist") or "", "album": info.get("album") or "",
            "track_number": info.get("track_number"), "archived": archived}


@app.post("/api/trascrivi/file")
async def transcribe_upload(file: UploadFile = File(...)):
    """Un file audio caricato dal pannello: resta nella cartella di lavoro finché non è
    trascritto. Ritorna il suo riferimento e i dati proposti dai tag."""
    name = Path(file.filename or "audio").name
    if not re.search(r"\.(mp3|wav|flac|ogg|oga|opus|m4a|aac|aif|aiff|wma|webm|mp4)$", name, re.I):
        raise HTTPException(400, f"“{name}” doesn't look like an audio file.")
    batch.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    token = f"{time.time_ns():x}-{safe_filename(Path(name).stem)[:60]}{Path(name).suffix.lower()}"
    dst = batch.UPLOAD_DIR / token
    with dst.open("wb") as out:
        while chunk := await file.read(1 << 20):
            out.write(chunk)
    tags = await asyncio.to_thread(transcriber.audio_tags, dst)
    return {"token": token, "name": name, "title": tags.get("track") or Path(name).stem,
            "artist": tags.get("artist") or "", "album": tags.get("album") or "",
            "track_number": tags.get("track_number")}


@app.delete("/api/trascrivi/file/{token}")
def transcribe_upload_remove(token: str):
    """File caricato e poi tolto dal pannello prima di trascriverlo."""
    (batch.UPLOAD_DIR / Path(token).name).unlink(missing_ok=True)
    return {"ok": True}


@app.post("/api/trascrivi")
async def transcribe_start(request: Request):
    """Mette in coda i brani scelti nel pannello (uno o tanti), con le impostazioni scelte."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid data.")
    settings = _settings_from(body.get("settings") or {})
    items = []
    for it in body.get("items") or []:
        title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()[:200]
        artist = re.sub(r"\s+", " ", str(it.get("artist") or "")).strip()[:200]
        album = re.sub(r"\s+", " ", str(it.get("album") or "")).strip()[:200]
        try:
            track = int(it["track_number"]) if it.get("track_number") not in (None, "") else None
        except (TypeError, ValueError):
            track = None
        if it.get("kind") == "file":
            token = Path(str(it.get("token") or "")).name
            path = batch.UPLOAD_DIR / token
            if not token or not path.exists():
                raise HTTPException(400, "An uploaded file is gone: upload it again.")
            src, kind = str(path), "file"
        else:
            src, kind = str(it.get("url") or "").strip(), "youtube"
            if not _YT_VIDEO.search(src) or transcriber.is_playlist_url(src):
                raise HTTPException(400, "One of the links is not a YouTube video link.")
        fallback = Path(src).stem if kind == "file" else f"YouTube video {_video_id(src)}".strip()
        item = {"kind": kind, "src": src, "title": title or fallback,
                "duration": it.get("duration"), "meta": {"artist": artist, "album": album, "track_number": track}}
        if title:
            item["name"] = f"{artist} - {title}" if artist else title
        items.append(item)
    if not items:
        raise HTTPException(400, "Paste a link or choose at least one audio file.")
    try:
        return batch.add(items, settings)
    except batch.QueueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/lavori")
def jobs_list():
    """Elenco dei lavori della coda per il pannello Trascrivi."""
    st = batch.snapshot()
    now = time.time()
    out = []
    for i in st["items"]:
        out.append({"id": i["id"], "run": i.get("run"), "kind": i.get("kind"), "title": i.get("title") or "",
                    "state": i["state"], "phase": i.get("phase") or "", "frac": i.get("frac") or 0.0,
                    "msg": i.get("msg") or "", "seconds": i.get("seconds"),
                    "elapsed": (now - i["started"]) if i["state"] == "corso" and i.get("started") else None,
                    "target": i.get("target"), "song": i.get("song"), "results": i.get("results") or [],
                    "errors": i.get("errors") or [], "audio": bool(i.get("audio")),
                    "settings": settings_text(i.get("settings") or {}), "meta": i.get("meta") or {},
                    "source": i["src"] if i.get("kind") == "youtube" else ""})
    return JSONResponse({"running": st["running"], "stop": st["stop"], "run": st["run"], "items": out},
                        headers=NO_CACHE)


def _queue_call(fn, *args):
    try:
        return fn(*args)
    except batch.QueueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/lavori/ferma")
def jobs_stop():
    batch.stop()
    return {"ok": True}


@app.post("/api/lavori/riprendi")
def jobs_resume():
    """Rimette in coda tutti i brani saltati quando la coda è stata fermata."""
    return _queue_call(batch.resume_skipped)


@app.post("/api/lavori/togli-finiti")
def jobs_clear():
    return {"removed": batch.clear_finished()}


@app.delete("/api/lavori/{item_id}")
def jobs_remove(item_id: int):
    _queue_call(batch.remove, item_id)
    return {"ok": True}


@app.post("/api/lavori/{item_id}/riprova")
def jobs_retry(item_id: int):
    return _queue_call(batch.retry, item_id)


@app.get("/api/lavori/{item_id}/audio")
def jobs_audio(item_id: int):
    item = next((i for i in batch.snapshot()["items"] if i["id"] == item_id), None)
    if not item or not item.get("audio") or not Path(item["audio"]).exists():
        raise HTTPException(404, "The audio of this job is no longer available.")
    return FileResponse(item["audio"])


@app.put("/api/archivio/{song}/{file}")
async def archive_replace_midi(song: str, file: str, request: Request):
    """Salva nell'Archivio, al posto dell'originale, il MIDI modificato nel piano roll."""
    return _archive_call(archive.replace_midi, song, file, await request.body())


@app.patch("/api/archivio/{song}/{file}")
async def archive_version_meta(song: str, file: str, request: Request):
    """Nota di una versione e versione preferita del brano."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid data.")
    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid data.")
    meta = {k: body[k] for k in ("note", "preferred") if k in body}
    return _archive_call(archive.set_version_meta, song, file, meta)


@app.delete("/api/archivio-album")
def archive_delete_album(album: str, artist: str = ""):
    # un brano dell'album in coda di ritrascrizione verrebbe ricreato a fine lavoro: prima la coda
    songs = set(_archive_call(archive.album_songs, artist, album))
    busy = [i for i in batch.snapshot()["items"] if i.get("target") in songs and i["state"] in ("attesa", "corso")]
    if busy:
        raise HTTPException(400, "A song of this album is queued for retranscription: "
                                 "wait for it to finish (or remove it from the queue), then delete the album.")
    return {"ok": True, "deleted": _archive_call(archive.delete_album, artist, album)}


@app.delete("/api/archivio/{song}")
def archive_delete_song(song: str):
    _archive_call(archive.delete_song, song)
    return {"ok": True}


# colori comuni di piano roll e Archivio: cambiano con gli aggiornamenti, quindi niente copie vecchie
@app.get("/dk-assets/dk-tokens.css")
def design_tokens():
    return FileResponse(ASSETS_DIR / "dk-tokens.css", media_type="text/css", headers=NO_CACHE)


# librerie e campioni del pianoforte inclusi nell'app: il piano roll funziona anche offline
app.mount("/player-assets", StaticFiles(directory=PLAYER_DIR), name="player-assets")
# logo, icone e colori comuni
app.mount("/dk-assets", StaticFiles(directory=ASSETS_DIR), name="dk-assets")

SERVER = None        # il server in funzione, per chiuderlo dalla pagina
RESTART = False      # riavvio chiesto dalla pagina
LOCAL_ONLY = False   # --local-only


class _Server(uvicorn.Server):
    """Al primo Ctrl+C ferma subito i motori in corso (con i loro processi figli) e fa
    partire un conto alla rovescia: se lo spegnimento si blocca, dopo SHUTDOWN_LIMIT secondi
    l'app esce comunque. Un secondo Ctrl+C esce subito."""
    SHUTDOWN_LIMIT = 6.0

    def __init__(self, config):
        super().__init__(config)
        self._exit_requested = False

    def handle_exit(self, sig, frame):
        if self._exit_requested:          # secondo Ctrl+C: uscita immediata
            stop_running(grace=0.5)
            os._exit(130)
        self._exit_requested = True
        print("\nShutting down Dusty Keys…", flush=True)
        threading.Thread(target=stop_running, daemon=True).start()

        def watchdog():
            time.sleep(self.SHUTDOWN_LIMIT)
            print("Forced shutdown: something was not responding.", flush=True)
            stop_running(grace=0.5)
            _leave(0)
        threading.Thread(target=watchdog, daemon=True).start()
        super().handle_exit(sig, frame)


class _QuietShutdown(logging.Filter):
    """Nasconde i messaggi di uvicorn sulla chiusura forzata delle connessioni dei browser alla
    fine dell'attesa: sono l'effetto voluto del Ctrl+C, non errori. Gli altri errori restano."""
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "timeout graceful shutdown exceeded" in msg:
            return False
        exc = record.exc_info[1] if record.exc_info else None
        if msg.startswith("Exception in ASGI application") and isinstance(
                exc, (asyncio.CancelledError, KeyboardInterrupt)):
            return False
        return True


def clean_workdir() -> None:
    """Svuota la cartella di lavoro temporanea (audio scaricati o caricati, file intermedi)."""
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)


def _leave(code: int) -> None:
    """Esce subito. Per ripartire esce con RESTART_CODE: ci pensa launcher.py a rilanciare l'app."""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(RESTART_CODE if RESTART else code)


def host_name() -> str:
    return socket.gethostname().split(".")[0]


def own_ips() -> set[str]:
    """Indirizzi di questo computer nella rete."""
    ips = set()
    try:  # IP dell'interfaccia usata per uscire in rete (nessun pacchetto viene inviato)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.254.254.254", 1))
            ips.add(sk.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return {ip for ip in ips if not ip.startswith("127.")}


def network_addresses() -> list[str]:
    """Indirizzi con cui raggiungere l'app dagli altri dispositivi della rete."""
    urls = [f"http://{ip}:{PORT}" for ip in sorted(own_ips())]
    host = host_name()
    if host and host != "localhost":
        urls.append(f"http://{host}.local:{PORT}")   # nome del computer (Mac e iPad lo risolvono da soli)
    return urls


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Dusty Keys")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--local-only", action="store_true", help="only accept connections from this computer")
    args = ap.parse_args()

    clean_workdir()   # avanzi di una chiusura forzata precedente
    LOCAL_ONLY = args.local_only
    host = "127.0.0.1" if LOCAL_ONLY else "0.0.0.0"
    local = f"http://127.0.0.1:{PORT}"
    print(f"\nDusty Keys v{engines.app_version()} · {engines.__copyright__}")
    print("running")
    print(f"  on this computer:  {local}")
    if not args.local_only:
        others = network_addresses()
        if others:
            print("  from iPads, Macs and other devices on the same network:")
            for u in others:
                print(f"    {u}")
        else:
            print("  no network found: for now it can only be reached from this computer")
    print(flush=True)
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(local)).start()
    # i browser aperti (anche su iPad) tengono sempre una connessione col server: senza un
    # limite, al Ctrl+C il server le aspetterebbe all'infinito. Dopo 2 s le chiude lui.
    logging.getLogger("uvicorn.error").addFilter(_QuietShutdown())
    # timeout_keep_alive: una connessione inattiva resta aperta 60 s (uvicorn ne darebbe 5). Con 5 s
    # Safari a volte manda una richiesta proprio mentre il server chiude la connessione, e la perde
    # ("Load failed"); le letture le ritenta, eliminazioni e salvataggi no. Apple consiglia almeno 30 s:
    # Safari non riusa una connessione ferma da più di 29 s, quindi la chiusura non lo coglie mai.
    # access_log: l'elenco delle richieste solo nel terminale; avviata dall'icona riempirebbe il log
    SERVER = _Server(uvicorn.Config(app, host=host, port=PORT, timeout_graceful_shutdown=2, timeout_keep_alive=60,
                                    access_log=sys.stdout.isatty()))
    code = 0
    try:
        SERVER.run()
    except KeyboardInterrupt:
        pass
    except SystemExit as e:   # non è partito, per esempio perché la porta è occupata
        code = e.code if isinstance(e.code, int) else 1
    finally:
        # una trascrizione ancora in corso (per esempio ByteDance, che gira dentro l'app)
        # non deve impedire l'uscita: si chiudono i motori esterni e si esce subito
        stop_running(grace=1.0)
        clean_workdir()   # audio scaricato o caricato e file intermedi: i MIDI restano nell'archivio
        _leave(code)
