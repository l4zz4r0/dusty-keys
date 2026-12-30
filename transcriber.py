"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Pipeline di trascrizione pianoforte -> MIDI.

1. Sorgente: file audio caricato oppure link YouTube (scaricato con yt-dlp)
2. Conversione in WAV con ffmpeg
3. (opzionale) Isolamento del pianoforte con Demucs htdemucs_6s (stem "piano")
4. Trascrizione con un modello specifico per pianoforte:
   - "bytedance": High-Resolution Piano Transcription (Kong et al.) — note + pedale sustain
   - "transkun":  Transkun (Yan et al.) — stato dell'arte su MAESTRO
5. Post-processing leggero opzionale (filtro note fantasma)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import contextlib
import threading
import re
import unicodedata
import uuid
from pathlib import Path

WORK_DIR = Path(os.environ.get("DUSTYKEYS_WORKDIR", Path(tempfile.gettempdir()) / "dusty-keys"))
WORK_DIR.mkdir(parents=True, exist_ok=True)


class TranscriptionError(RuntimeError):
    pass


# ---------------------------------------------------------------- utilità

def _require_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:  # fallback: ffmpeg incluso nel pacchetto imageio-ffmpeg
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        raise TranscriptionError(
            "ffmpeg not found. Install it (macOS: brew install ffmpeg, "
            "Windows: winget install ffmpeg, Linux: apt install ffmpeg)."
        )


# Processi esterni in corso (motori, ffmpeg, Demucs). Ognuno parte in un proprio gruppo di
# processi, così alla chiusura dell'app si possono fermare insieme ai loro figli (Aria-AMT ne
# lancia diversi in parallelo) e il Ctrl+C del terminale non li lascia appesi.
# Un solo lavoro di trascrizione alla volta (tab Trascrivi e coda): due modelli insieme si
# contenderebbero la memoria della GPU.
PIPELINE_LOCK = threading.Lock()
_RUNNING: set[subprocess.Popen] = set()
_RUNNING_LOCK = threading.Lock()
_STOPPING = threading.Event()


@contextlib.contextmanager
def tracked_process(cmd: list[str], **kw):
    """Avvia un comando nel suo gruppo di processi e lo tiene nell'elenco di quelli da fermare alla
    chiusura dell'app (stop_running)."""
    kw.update({"start_new_session": True} if os.name == "posix" else {
        "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)})
    proc = subprocess.Popen(cmd, **kw)
    with _RUNNING_LOCK:
        _RUNNING.add(proc)
    try:
        yield proc
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(proc)


def _run(cmd: list[str], what: str, cwd: Path | None = None, watch=None) -> None:
    """Esegue un comando esterno nel suo gruppo di processi.
    watch: funzione chiamata ogni secondo; se ritorna un messaggio, il comando viene fermato
    (con tutti i suoi figli) e il messaggio diventa l'errore."""
    if _STOPPING.is_set():
        raise TranscriptionError("The app is shutting down.")
    with tracked_process(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd) as proc:
        while True:
            try:
                out, err = proc.communicate(timeout=1.0)
                break
            except subprocess.TimeoutExpired:
                problem = watch() if watch else None
                if problem:
                    _kill_group(proc, grace=2.0)
                    proc.communicate()
                    raise TranscriptionError(problem)
    if _STOPPING.is_set():
        raise TranscriptionError("Transcription interrupted: the app is shutting down.")
    if proc.returncode != 0:
        tail = (err or out or "").strip()[-1500:]
        raise TranscriptionError(f"Error during {what}:\n{tail}")


def _signal_group(p: subprocess.Popen, sig) -> None:
    try:
        if os.name == "posix":
            os.killpg(p.pid, sig)          # tutto il gruppo, figli compresi
        elif p.poll() is None:             # Windows: taskkill /T chiude anche i figli
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _kill_group(p: subprocess.Popen, grace: float = 2.0) -> None:
    """Chiede al gruppo di chiudersi, poi lo chiude per forza (anche i figli rimasti)."""
    import signal
    import time
    _signal_group(p, signal.SIGTERM)
    deadline = time.time() + grace
    while time.time() < deadline and p.poll() is None:
        time.sleep(0.1)
    _signal_group(p, getattr(signal, "SIGKILL", signal.SIGTERM))


def stop_running(grace: float = 2.0) -> int:
    """Ferma tutti i processi esterni in corso e i loro figli. Ritorna quanti erano."""
    import signal
    import time
    _STOPPING.set()
    with _RUNNING_LOCK:
        procs = [p for p in _RUNNING if p.poll() is None]
    for p in procs:
        _signal_group(p, signal.SIGTERM)
    deadline = time.time() + grace
    while time.time() < deadline and any(p.poll() is None for p in procs):
        time.sleep(0.1)
    for p in procs:
        # anche se il capogruppo è uscito, eventuali figli rimasti nel gruppo vanno chiusi
        _signal_group(p, getattr(signal, "SIGKILL", signal.SIGTERM))
    return len(procs)


def pick_device(pref: str = "auto") -> str:
    if pref != "auto":
        return pref
    try:
        import torch
        if torch.cuda.is_available():
            return "cuda"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            # Demucs gira su MPS; i modelli di trascrizione restano su CPU per compatibilità
            return "mps"
    except Exception:
        pass
    return "cpu"


# ---------------------------------------------------------------- sorgenti

# parole che nei titoli di YouTube indicano aggiunte da togliere, es. "(Official Video)", "[HD]"
_TITLE_NOISE = re.compile(
    r"\s*[\(\[](?:[^\)\]]*\b(?:official|video|audio|lyrics?|hd|hq|4k|1080p|720p|"
    r"remaster(?:ed)?|visuali[sz]er|live session|full album)\b[^\)\]]*)[\)\]]",
    re.IGNORECASE)


def song_name(info: dict) -> str:
    """Nome leggibile del brano dai metadati di YouTube: 'Artista - Titolo' se disponibili,
    altrimenti il titolo del video ripulito dalle aggiunte tipiche."""
    artist = info.get("artist") or info.get("creator")
    track = info.get("track")
    if artist and track:
        base = f"{artist.split(',')[0].strip()} - {track}"
    else:
        base = (info.get("title") or "").strip() or info.get("id") or ""
    return _TITLE_NOISE.sub("", base).strip(" -_")


def safe_filename(name: str, max_len: int = 80) -> str:
    """Nome file portabile: accenti convertiti in lettere semplici, solo lettere, cifre, '-' e
    '_' (il server del player accetta solo questi), senza separatori ripetuti."""
    name = re.sub(r"[\u2010-\u2015\u2212]", "-", name)   # trattini tipografici -> "-"
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    out = re.sub(r"[^A-Za-z0-9-]+", "_", ascii_name)
    out = re.sub(r"_*-_*", "-", out)          # "a _-_ b" -> "a-b"
    out = re.sub(r"-{2,}", "-", out).strip("_-.")
    return out[:max_len].rstrip("_-") or "song"


def is_playlist_url(url: str) -> bool:
    """True per un link che indica solo una playlist (non un singolo video della playlist)."""
    from urllib.parse import parse_qs, urlparse
    u = urlparse(url.strip())
    q = parse_qs(u.query)
    if "youtu.be" in u.netloc:
        return False                       # link breve: è sempre un video
    return u.path.rstrip("/").endswith("/playlist") or ("list" in q and "v" not in q)


# ---------------------------------------------------------------- album

_ALBUM_PREFIX = re.compile(r"^\s*(?:full\s+album|album)\s*[-–—:|]\s*", re.IGNORECASE)
_TOPIC = re.compile(r"\s*-\s*Topic\s*$", re.IGNORECASE)
_YEARS_SQ = re.compile(r"\s*\[\s*\d{4}(?:\s*[-–/]\s*\d{2,4})?\s*\]\s*")   # "[1926-1928]"
_SPLIT = re.compile(r"\s+[-–—]\s+")


def _clean_album_title(t: str) -> str:
    t = _ALBUM_PREFIX.sub("", t or "")
    t = _TITLE_NOISE.sub("", t)
    t = re.sub(r"\s*[\(\[]\s*full\s+album\s*[\)\]]", "", t, flags=re.IGNORECASE)
    t = _YEARS_SQ.sub(" ", t)
    return re.sub(r"\s{2,}", " ", t).strip(" -_|")


def guess_album(playlist_title: str, channel: str, entries: list[dict]) -> dict:
    """Artista e album probabili di una playlist che corrisponde a un album.
    - YouTube Music: canale "Artista - Topic", titolo "Album - Nome dell'album";
    - titoli dei brani che iniziano tutti (o quasi) con lo stesso "Artista - ";
    - titolo della playlist "Artista - Album"."""
    album = _clean_album_title(playlist_title)
    artist = ""
    chans = {_TOPIC.sub("", e.get("channel") or "") for e in entries if e.get("channel")}
    topic = channel and _TOPIC.search(channel)
    if topic:
        artist = _TOPIC.sub("", channel)
    elif len(chans) == 1 and any(_TOPIC.search(e.get("channel") or "") for e in entries):
        artist = chans.pop()
    if not artist and entries:
        heads = [_SPLIT.split(e["title"], maxsplit=1)[0].strip() for e in entries
                 if _SPLIT.search(e["title"])]
        if heads:
            best = max(set(heads), key=heads.count)
            if heads.count(best) >= max(2, 0.6 * len(entries)):
                artist = best
    parts = _SPLIT.split(album, maxsplit=1)
    if len(parts) == 2:
        if artist and parts[0].strip().lower() == artist.lower():
            album = parts[1].strip()
        elif not artist:
            artist, album = parts[0].strip(), parts[1].strip()
    return {"artist": artist, "album": album}


def strip_artist(title: str, artist: str) -> str:
    """'Jelly Roll Morton - King Porter Stomp' -> 'King Porter Stomp' se l'artista è quello."""
    parts = _SPLIT.split(title, maxsplit=1)
    if artist and len(parts) == 2 and parts[0].strip().lower() == artist.lower():
        return parts[1].strip()
    return title


def audio_tags(path: str | Path) -> dict:
    """Artista, album, titolo e numero di traccia dai tag di un file audio (ID3, Vorbis, MP4),
    letti con ffmpeg. Vuoto se non ci sono."""
    try:
        out = subprocess.run([_require_ffmpeg(), "-hide_banner", "-i", str(path)],
                             capture_output=True, text=True, errors="replace", timeout=30).stderr
    except Exception:
        return {}
    tags: dict[str, str] = {}
    for line in out.splitlines():
        if line.lstrip().startswith("Stream #"):
            break                          # i tag del file vengono prima degli stream
        m = re.match(r"\s{4,}([A-Za-z_]+)\s*:\s(.*)$", line)
        if m:
            tags.setdefault(m.group(1).lower(), m.group(2).strip())
    num = re.match(r"\s*(\d+)", tags.get("track", ""))
    meta = {"artist": tags.get("album_artist") or tags.get("artist") or "",
            "album": tags.get("album") or "", "track": tags.get("title") or "",
            "track_number": int(num.group(1)) if num else None}
    return {k: v for k, v in meta.items() if v}


def list_playlist(url: str, limit: int = 300) -> tuple[str, list[dict], dict]:
    """Titolo, elenco dei video di una playlist (senza scaricarli) e artista/album probabili.
    Ogni voce: {"url", "title", "duration", "channel", "index"} (durata in secondi, se nota;
    index = posizione nella playlist, da 1)."""
    try:
        import yt_dlp
    except ImportError:
        raise TranscriptionError("yt-dlp is not installed.")
    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
            "playlistend": limit, "skip_download": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url.strip(), download=False)
    except Exception as e:
        raise TranscriptionError(f"Can't read the playlist: {e}")
    if not info or info.get("_type") not in ("playlist", "multi_video"):
        raise TranscriptionError("This link is not a playlist.")
    entries = []
    for pos, e in enumerate(info.get("entries") or [], 1):
        if not e:
            continue
        vid = e.get("id")
        link = e.get("url") if str(e.get("url", "")).startswith("http") else (
            f"https://www.youtube.com/watch?v={vid}" if vid else None)
        title = e.get("title") or vid or "untitled"
        if not link or title in ("[Private video]", "[Deleted video]"):
            continue                       # video privati o rimossi: non scaricabili
        entries.append({"url": link, "title": title, "duration": e.get("duration"),
                        "channel": e.get("channel") or e.get("uploader") or "", "index": pos})
    title = info.get("title") or "Playlist"
    guess = guess_album(title, info.get("channel") or info.get("uploader") or "", entries)
    return title, entries, guess


def youtube_meta(info: dict) -> dict:
    """Artista, album, titolo e numero di traccia, quando YouTube li fornisce (YouTube Music)."""
    artist = info.get("artist") or info.get("creator") or ""
    if not artist and info.get("artists"):
        artist = info["artists"][0]
    meta = {"artist": artist.split(",")[0].strip(), "album": info.get("album") or "",
            "track": info.get("track") or "", "track_number": info.get("track_number")}
    return {k: v for k, v in meta.items() if v}


def youtube_info(url: str) -> dict:
    """Titolo, artista, album e numero di traccia proposti per un video, senza scaricarlo.
    Dai metadati di YouTube Music se ci sono, altrimenti dal titolo del video
    ("Artista - Titolo"). Vuoto se il link non si legge."""
    try:
        import yt_dlp
    except ImportError:
        return {}
    if not url or is_playlist_url(url):
        return {}
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url.strip(), download=False) or {}
    except Exception:
        return {}
    meta = youtube_meta(info)
    title, artist = meta.get("track") or "", meta.get("artist") or ""
    if not title:
        parts = _SPLIT.split(song_name(info), maxsplit=1)
        if len(parts) == 2 and not artist:
            artist, title = parts[0].strip(), parts[1].strip()
        else:
            title = strip_artist(song_name(info), artist)
    out = {"title": title, "artist": artist, "album": meta.get("album") or "",
           "track_number": meta.get("track_number")}
    # video aperto da una playlist (…&list=…): se la playlist è un album, album, artista e
    # numero di traccia vengono da lì, come nel tab Coda
    from urllib.parse import parse_qs, urlparse
    plist = (parse_qs(urlparse(url.strip()).query).get("list") or [""])[0]
    if plist and not out["album"] and not plist.startswith(("RD", "LL", "WL")):   # non i mix automatici
        try:
            _, entries, guess = list_playlist(f"https://www.youtube.com/playlist?list={plist}")
            if guess.get("album"):
                out["album"] = guess["album"]
                out["artist"] = out["artist"] or guess.get("artist") or ""
                vid = info.get("id")
                pos = next((e["index"] for e in entries if vid and vid in e["url"]), None)
                out["track_number"] = out["track_number"] or pos
                if out["artist"]:
                    out["title"] = strip_artist(out["title"], out["artist"])
        except Exception:
            pass   # la playlist è facoltativa: restano i dati del video
    return {k: v for k, v in out.items() if v}


def download_youtube(url: str, job: Path) -> tuple[Path, str, dict]:
    try:
        import yt_dlp
    except ImportError:
        raise TranscriptionError("yt-dlp is not installed: pip install yt-dlp")
    if is_playlist_url(url):
        raise TranscriptionError("This is a playlist link: a link to a single video is needed here.")

    ffmpeg = _require_ffmpeg()
    opts = {
        "format": "bestaudio/best",
        "outtmpl": str(job / "youtube.%(ext)s"),
        "noplaylist": True,
        "playlist_items": "1",   # in ogni caso mai più di un video
        "quiet": True,
        "no_warnings": True,
        "ffmpeg_location": str(Path(ffmpeg).parent),
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
    except Exception as e:
        raise TranscriptionError(f"YouTube download failed: {e}")
    if not path.exists():
        cands = list(job.glob("youtube.*"))
        if not cands:
            raise TranscriptionError("YouTube download failed (file not found).")
        path = cands[0]
    return path, song_name(info or {}), youtube_meta(info or {})


def to_wav(src: Path, dst: Path, sr: int = 44100, start: float | None = None,
           end: float | None = None) -> Path:
    ffmpeg = _require_ffmpeg()
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(src)]
    if end and (not start or end > start):
        cmd += ["-t", str(end - (start or 0))]
    cmd += ["-ac", "2", "-ar", str(sr), str(dst)]
    _run(cmd, "audio conversion")
    return dst


# ---------------------------------------------------------------- separazione

SEPARATIONS = ("nessuna", "voce", "voce_roformer", "piano")


DEMUCS_SEEDED = ("import random, sys, numpy, torch; random.seed(0); numpy.random.seed(0); "
                 "torch.manual_seed(0); sys.argv = ['demucs'] + sys.argv[1:]; "
                 "from demucs.separate import main; main()")


def separation_mode(value) -> str:
    """'nessuna', 'voce' o 'piano'. Accetta anche i vecchi valori True/False."""
    if value is True:
        return "piano"
    return value if value in SEPARATIONS else "nessuna"


def separate_audio(wav: Path, job: Path, device: str, mode: str) -> Path:
    """Separazione prima della trascrizione.
    Demucs htdemucs_6s: 'piano' tiene solo il pianoforte; 'voce' toglie solo la voce e lascia
    tutto il resto, che rovina meno il pianoforte.
    'voce_roformer': toglie la voce con BS-RoFormer (audio-separator), più preciso di Demucs
    sulla voce. Sui 78 giri è da verificare caso per caso."""
    import engines
    if mode == "voce_roformer":
        return _roformer_instrumental(wav, job)
    if mode == "piano":
        stem, keep, what = "piano", "piano.wav", "piano isolation (Demucs)"
    else:
        stem, keep, what = "vocals", "no_vocals.wav", "vocal removal (Demucs)"
    if not engines.ready("demucs"):
        raise TranscriptionError("Demucs is not installed: " + engines.INSTALL_HINT + ".\n"
                                 "In the meantime you can transcribe without separation.")
    out = job / "separated"
    cmd = [
        # come "python -m demucs", ma con il generatore casuale fissato: con --shifts Demucs
        # sposta l'audio di quantità casuali, e due separazioni dello stesso brano venivano
        # diverse (una con più voce residua dell'altra). Così lo stesso brano dà sempre lo
        # stesso risultato.
        sys.executable, "-c", DEMUCS_SEEDED,
        "-n", "htdemucs_6s",
        "--two-stems", stem,
        "-d", device,
        "--shifts", "2",          # più passaggi = separazione più pulita (più lento)
        "--overlap", "0.25",
        "-o", str(out),
        str(wav),
    ]
    _run(cmd, what)
    result = out / "htdemucs_6s" / wav.stem / keep
    if not result.exists():
        raise TranscriptionError(f"Demucs did not produce {keep}.")
    return result


def _roformer_instrumental(wav: Path, job: Path) -> Path:
    import engines
    if not engines.ready("roformer"):
        raise TranscriptionError("RoFormer is not installed: " + engines.INSTALL_HINT + ".\n"
                                 "In the meantime you can use “Remove vocals” with Demucs.")
    out = job / "roformer"
    out.mkdir(parents=True, exist_ok=True)
    _run(engines.roformer_command(wav, out), "vocal removal (RoFormer)")
    found = sorted(out.glob("*Instrumental*.wav")) or sorted(out.glob("*.wav"))
    if not found:
        raise TranscriptionError("RoFormer did not produce the track without vocals.")
    return found[0]


# ---------------------------------------------------------------- trascrizione

_bytedance_cache: dict[str, object] = {}


BYTEDANCE_CKPT = Path.home() / "piano_transcription_inference_data" / "note_F1=0.9677_pedal_F1=0.9186.pth"
BYTEDANCE_URL = ("https://zenodo.org/record/4034264/files/"
                 "CRNN_note_F1%3D0.9677_pedal_F1%3D0.9186.pth?download=1")


def _ensure_bytedance_checkpoint(progress=None) -> Path:
    """Scarica i pesi del modello in Python (il pacchetto originale usa wget)."""
    if BYTEDANCE_CKPT.exists() and BYTEDANCE_CKPT.stat().st_size >= 1.6e8:
        return BYTEDANCE_CKPT
    import urllib.request
    BYTEDANCE_CKPT.parent.mkdir(parents=True, exist_ok=True)
    part = BYTEDANCE_CKPT.with_suffix(".part")
    try:
        with urllib.request.urlopen(BYTEDANCE_URL, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(0.6 + 0.1 * done / total,
                             f"Downloading the ByteDance model… {done >> 20}/{total >> 20} MB")
    except Exception as e:
        part.unlink(missing_ok=True)
        raise TranscriptionError(
            f"Download of the ByteDance weights failed ({e}). Check your connection and try again."
        )
    if part.stat().st_size < 1.6e8:
        part.unlink(missing_ok=True)
        raise TranscriptionError("Download of the ByteDance weights is incomplete: try again.")
    part.replace(BYTEDANCE_CKPT)
    return BYTEDANCE_CKPT


def _load_mono_float(path: Path, sr: int):
    """Decodifica con ffmpeg in float32 mono al sample rate richiesto.
    Sostituisce load_audio del pacchetto ByteDance, che usa API interne di librosa
    non più presenti nelle versioni recenti."""
    import numpy as np
    ffmpeg = _require_ffmpeg()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "2", "-ar", str(sr), "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise TranscriptionError("Could not read the audio:\n"
                                 + proc.stderr.decode(errors="replace")[-800:])
    stereo = np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, 2)
    return stereo.mean(axis=1).astype(np.float32)  # media dei canali, come librosa


def transcribe_bytedance(wav: Path, midi_out: Path, device: str, progress=None) -> None:
    try:
        from piano_transcription_inference import PianoTranscription, sample_rate, load_audio
    except ImportError as e:
        import engines
        missing = getattr(e, "name", None) or str(e)
        raise TranscriptionError(
            f"ByteDance is not installed or is incomplete ('{missing}' is missing): "
            + engines.INSTALL_HINT + ".")
    dev = "cuda" if device == "cuda" else "cpu"
    if dev not in _bytedance_cache:
        ckpt = _ensure_bytedance_checkpoint(progress)
        _bytedance_cache[dev] = PianoTranscription(device=dev, checkpoint_path=str(ckpt))
    model = _bytedance_cache[dev]
    audio = _load_mono_float(wav, sample_rate)
    model.transcribe(audio, str(midi_out))


def _transkun_cmd() -> list[str] | None:
    """Trova Transkun nello stesso ambiente Python dell'app, anche se il venv non è attivato."""
    import importlib.util
    if importlib.util.find_spec("transkun") is None:
        return None
    bindir = Path(sys.executable).parent
    for name in ("transkun", "transkun.exe"):
        if (bindir / name).exists():
            return [str(bindir / name)]
    if shutil.which("transkun"):
        return [shutil.which("transkun")]
    return [sys.executable, "-m", "transkun.transcribe"]


def transcribe_transkun(wav: Path, midi_out: Path, device: str) -> None:
    cmd = _transkun_cmd()
    if not cmd:
        import engines
        raise TranscriptionError("Transkun is not installed: " + engines.INSTALL_HINT
                                 + ".\nIn the meantime you can use another engine.")
    dev = "cuda" if device == "cuda" else "cpu"
    _run(cmd + [str(wav), str(midi_out), "--device", dev], "transcription (Transkun)")


# righe generiche che PyTorch aggiunge dopo ogni errore della GPU: non dicono la causa
_CUDA_BOILERPLATE = ("TORCH_USE_CUDA_DSA", "CUDA_LAUNCH_BLOCKING",
                     "might be asynchronously reported", "stacktrace below might be incorrect")
# cause frequenti, spiegate
_CUDA_HINTS = [
    ("no kernel image is available",
     "the GPU is newer than Aria-AMT's version of PyTorch: repair Aria-AMT in Settings → Engines"),
    ("out of memory", "out of GPU memory: close other programs using the GPU or "
                      "transcribe a shorter range"),
    ("device-side assert", "internal model error on the GPU"),
    ("CUDA driver version is insufficient", "the NVIDIA driver is too old for this version of PyTorch"),
    ("KeyboardInterrupt", "transcription interrupted (Ctrl+C)"),
]


def _aria_log_error(log: Path) -> str:
    """Errore più significativo nel log di Aria-AMT (i suoi processi non lo propagano):
    la riga che descrive la causa, non quelle generiche che PyTorch aggiunge dopo."""
    if not log.exists():
        return ""
    lines = log.read_text(errors="replace").splitlines()
    idx = [i for i, l in enumerate(lines) if "[ERROR]" in l]
    if not idx:
        return ""
    block = [l.strip() for l in lines[idx[-1]:idx[-1] + 80]]
    candidates = [l for l in block if l and not l.startswith(("File ", "^", "~"))
                  and "[INFO]" not in l and not any(b in l for b in _CUDA_BOILERPLATE)]
    pattern = re.compile(r"(CUDA error|Error:|Exception:|error:|KeyboardInterrupt|out of memory)", re.I)
    best = next((l for l in reversed(candidates) if pattern.search(l)), candidates[-1] if candidates else block[0])
    hint = next((h for key, h in _CUDA_HINTS if key.lower() in best.lower()), "")
    return (best[-400:] + (f" ({hint})" if hint else "")).strip()


def transcribe_aria(wav: Path, midi_out: Path, device: str) -> None:
    import engines
    if not engines.ready("aria"):
        raise TranscriptionError("Aria-AMT is not installed: " + engines.INSTALL_HINT + ".")
    if device != "cuda":
        raise TranscriptionError("Aria-AMT only runs on an NVIDIA GPU (CUDA). "
                                 "Choose 'auto' or 'cuda' as the device, or another engine.")
    engines.patch_aria()
    work = midi_out.parent / "aria"
    out_dir = work / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    # audio già nel formato interno di Aria (16 kHz mono): niente ricampionamento da fare
    src = work / "aria_input.wav"
    _run([_require_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav),
          "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(src)], "audio preparation for Aria-AMT")
    log = work / "transcribe.log"
    error_seen = {"t": None}

    def watch_log():
        # i processi di Aria-AMT non si chiudono dopo un errore (per esempio della GPU): senza
        # questa sorveglianza la trascrizione resterebbe "in corso" all'infinito
        import time
        try:
            if "[ERROR]" not in log.read_text(errors="replace"):
                return None
        except OSError:
            return None
        if error_seen["t"] is None:
            error_seen["t"] = time.time()
            return None
        if time.time() - error_seen["t"] < 4:   # pochi secondi per chiudersi da solo
            return None
        return "Aria-AMT got stuck after an error: " + (_aria_log_error(log) or f"see {log}")

    try:
        _run(engines.aria_command(src, out_dir), "transcription (Aria-AMT)", cwd=work,
             watch=watch_log)
    except TranscriptionError as e:
        detail = _aria_log_error(log)
        msg = str(e)
        if detail and detail not in msg:   # la sorveglianza del log l'ha già incluso
            msg += f"\n\nFrom the Aria-AMT log: {detail}"
        raise TranscriptionError(msg)
    produced = sorted(out_dir.glob("*.mid"))
    if not produced:
        detail = _aria_log_error(log)
        raise TranscriptionError(
            "Aria-AMT did not produce a MIDI file."
            + (f"\n\nError reported by Aria-AMT: {detail}" if detail else
               f"\n\nFull log: {log}"))
    shutil.move(str(produced[0]), midi_out)


def normalize_midi(path: Path) -> bool:
    """Sposta sulla prima traccia tempo, tonalità e indicazione di tempo che alcuni motori
    scrivono sulle altre tracce. Lo standard MIDI li vuole sulla prima, e pretty_midi legge il
    tempo solo da lì: altrimenti avvisa ("Tempo, Key or Time signature change events found on
    non-zero tracks") e i tempi delle note possono risultare sbagliati. Ritorna True se ha
    corretto il file."""
    import mido
    meta = {"set_tempo", "time_signature", "key_signature"}
    try:
        mid = mido.MidiFile(str(path))
    except Exception:
        return False
    if mid.type != 1 or len(mid.tracks) < 2 or not any(
            e.type in meta for t in mid.tracks[1:] for e in t):
        return False

    def absolute(track):
        now, out = 0, []
        for e in track:
            now += e.time
            if e.type != "end_of_track":
                out.append((now, e))
        return out

    def rebuild(events):
        track, last = mido.MidiTrack(), 0
        for when, e in sorted(events, key=lambda x: x[0]):   # ordinamento stabile
            track.append(e.copy(time=when - last))
            last = when
        track.append(mido.MetaMessage("end_of_track", time=0))
        return track

    first, moved, rest = absolute(mid.tracks[0]), [], []
    for t in mid.tracks[1:]:
        events = absolute(t)
        moved += [x for x in events if x[1].type in meta]
        rest.append([x for x in events if x[1].type not in meta])
    mid.tracks = [rebuild(first + moved)] + [rebuild(ev) for ev in rest]
    mid.save(str(path))
    return True


# ---------------------------------------------------------------- post-processing

# Note ribattute false: una nota tenuta che il motore spezza in più colpi (succede con il
# crepitio dei 78 giri, con le oscillazioni di volume e dopo una separazione con Demucs).
# Regola ricavata confrontando trascrizioni con l'audio: la stessa nota ricomincia meno di
# 200 ms dopo la precedente, quasi senza pausa (<= 50 ms) e non più forte. Una nota ribattuta
# davvero dal pianista di solito ha una pausa più lunga o un colpo più forte.
REPEAT_MAX_INTERVAL = 0.20
REPEAT_MAX_GAP = 0.05


def merge_repeats(notes: list) -> tuple[list, int]:
    """Unisce le note ribattute false alla nota precedente. Ritorna (note, quante unite)."""
    out, merged = [], 0
    last: dict[int, tuple] = {}   # altezza -> (nota tenuta, inizio e velocity dell'ultimo colpo)
    for n in sorted(notes, key=lambda n: (n.start, n.pitch)):
        prev = last.get(n.pitch)
        if prev:
            kept, p_start, p_end, p_vel = prev
            if (n.start - p_start < REPEAT_MAX_INTERVAL and n.start - p_end <= REPEAT_MAX_GAP
                    and n.velocity <= p_vel):
                kept.end = max(kept.end, n.end)
                last[n.pitch] = (kept, n.start, n.end, n.velocity)
                merged += 1
                continue
        out.append(n)
        last[n.pitch] = (n, n.start, n.end, n.velocity)
    return out, merged


# Note lunghe accorciate dove nell'audio la loro altezza non suona più. Su dischi con molta
# risonanza (per esempio l'introduzione a grappoli di accordi di "Jookit Jookit" di Walter
# Roland) Aria-AMT scambia la coda della stanza e del pianoforte per note tenute: note di 2-5 s
# che nel disco durano 0,1-1 s. Si guarda l'energia della nota (spettro a semitoni, accordato
# sull'audio): se dopo l'attacco cala di TRIM_DROP dB rispetto al picco, o sotto TRIM_FLOOR dB
# rispetto al punto più forte del brano, per almeno TRIM_HOLD s, la nota finisce lì. Una nota
# che nel disco continua a suonare non cala e resta lunga; le note non vengono mai allungate.
# Sulle trascrizioni con riferimento umano ("You Can't Bet on Love") i punteggi non cambiano.
# Spenta di serie: si accende a mano per i brani che ne hanno bisogno. Con "Unisci le note
# ribattute" spenta, sull'introduzione a tremolo di "Jookit Jookit" le note oltre 1 s passano da 81 a 16.
TRIM_MIN_DUR = 0.5
TRIM_DROP = 15.0
TRIM_FLOOR = -38.0
TRIM_HOLD = 0.06
TRIM_KEEP = 0.12


def trim_to_audio(midi_path: Path, wav: Path) -> int:
    """Accorcia le note lunghe che nell'audio si sono già spente. Ritorna quante ne ha accorciate.
    Il MIDI e l'audio devono avere gli stessi tempi (audio dato al motore)."""
    import numpy as np
    import librosa
    import pretty_midi
    pm = pretty_midi.PrettyMIDI(str(midi_path))
    long_notes = [n for i in pm.instruments for n in i.notes
                  if n.end - n.start >= TRIM_MIN_DUR and 21 <= n.pitch <= 108]
    if not long_notes:
        return 0
    sr, hop = 22050, 256
    y, _ = librosa.load(str(wav), sr=sr, mono=True)
    if not len(y):
        return 0
    tuning = librosa.estimate_tuning(y=y, sr=sr)
    spec = np.abs(librosa.cqt(y, sr=sr, hop_length=hop, fmin=librosa.note_to_hz("A0"), n_bins=88,
                              bins_per_octave=12, tuning=tuning))
    db = librosa.amplitude_to_db(spec, ref=np.max)
    frames = db.shape[1]
    hold = max(1, int(round(TRIM_HOLD * sr / hop)))
    keep = int(round(TRIM_KEEP * sr / hop))
    attack = max(2, int(round(0.1 * sr / hop)))
    trimmed = 0
    for n in long_notes:
        f0 = int(round(n.start * sr / hop))
        f1 = min(frames, int(round(n.end * sr / hop)))
        row = db[n.pitch - 21, f0:f1]
        if len(row) <= keep + hold:
            continue
        threshold = max(row[:attack].max() - TRIM_DROP, TRIM_FLOOR)
        low = np.convolve((row < threshold).astype(int), np.ones(hold, int), "valid")
        found = np.where(low[keep:] >= hold)[0]
        if len(found):
            end = n.start + (keep + found[0]) * hop / sr
            if end < n.end - 0.05:
                n.end = end
                trimmed += 1
    if trimmed:
        pm.write(str(midi_path))
    return trimmed


def clean_midi(midi_path: Path, min_velocity: int, min_duration_ms: int,
               merge_repeated: bool = False, trimmed: int = 0) -> dict:
    import pretty_midi
    pm = pretty_midi.PrettyMIDI(str(midi_path))
    removed = merged = 0
    for inst in pm.instruments:
        if merge_repeated:
            inst.notes, k = merge_repeats(inst.notes)
            merged += k
        inst.program = 0  # Acoustic Grand Piano
        inst.name = "Piano"
        keep = []
        for n in inst.notes:
            if n.velocity < min_velocity or (n.end - n.start) * 1000 < min_duration_ms:
                removed += 1
            else:
                keep.append(n)
        inst.notes = keep
    pm.write(str(midi_path))
    notes = [n for i in pm.instruments for n in i.notes]
    pedals = sum(1 for i in pm.instruments for c in i.control_changes if c.number == 64 and c.value >= 64)
    return {
        "note": len(notes),
        "rimosse": removed,
        "unite": merged,
        "accorciate": trimmed,
        "pedale": pedals,
        "durata": pm.get_end_time(),
        "estensione": (
            (pretty_midi.note_number_to_name(min(n.pitch for n in notes)),
             pretty_midi.note_number_to_name(max(n.pitch for n in notes)))
            if notes else ("-", "-")
        ),
    }


# ---------------------------------------------------------------- orchestratore

ENGINE_LABELS = {"bytedance": "ByteDance", "transkun": "Transkun", "aria": "Aria-AMT"}


def _midi_name(safe: str, model: str, compare: bool) -> str:
    """Nome del MIDI prodotto. Con più motori a confronto il nome del motore va nel nome del file."""
    base = safe if re.search(r"[-_]piano$", safe, re.I) else f"{safe}_piano"
    return f"{base}_{model}.mid" if compare else f"{base}.mid"


def prepare_audio(job: Path, wav: Path, clean: str, fix_tuning: bool, progress) -> dict:
    """Pulizia e correzione dell'intonazione. Ritorna l'audio da trascrivere e cosa è stato fatto."""
    import audio_prep as ap
    ffmpeg = _require_ffmpeg()
    info = {"clean": clean, "cents": None, "factor": 1.0, "audio": wav, "changed": False,
            "attack": None, "warp": None}
    try:
        if clean and clean != "nessuna":
            progress(0.17, f"Cleaning up the audio ({ap.CLEAN_LABELS.get(clean, clean).lower()})…")
            info["audio"] = ap.clean_historical(ffmpeg, info["audio"], job / "pulito.wav", clean)
            info["changed"] = True
        if fix_tuning:
            progress(0.21, "Measuring the pitch…")
            cents = ap.estimate_tuning_cents(info["audio"])
            info["cents"] = cents
            if abs(cents) >= ap.TUNE_MIN_CENTS:
                progress(0.23, f"Correcting the pitch ({cents:+.0f} cents)…")
                info["audio"] = ap.retune(ffmpeg, info["audio"], job / "intonato.wav", cents)
                info["factor"] = ap.tuning_factor(cents)
                info["changed"] = True
            # il disco che parte lento: attacco fuori tono rispetto al resto del brano
            try:
                drift = ap.attack_drift(info["audio"])
            except Exception as e:   # è una rifinitura: se la misura non riesce si va avanti
                print(f"[Dusty Keys] Could not measure the start of the record: {e}", flush=True)
                drift = None
            if drift:
                progress(0.25, f"Correcting the slow start ({drift['peak']:+.0f} cents)…")
                info["warp"] = ap.fix_attack(info["audio"], job / "attacco.wav", drift)
                info["audio"] = job / "attacco.wav"
                info["attack"] = drift["peak"]
                info["changed"] = True
    except ap.PrepError as e:
        raise TranscriptionError(str(e))
    except ImportError as e:
        raise TranscriptionError(f"Measuring the pitch needs the module '{e.name}': "
                                 "run the start script again to install it.")
    return info


def _transcribe_one(model: str, audio: Path, job: Path, safe: str,
                    compare: bool, device: str, factor: float,
                    min_velocity: int, min_duration_ms: int, progress,
                    merge_repeated: bool = True, trim_long: bool = False, warp: dict | None = None) -> dict:
    import time
    midi = job / _midi_name(safe, model, compare)
    t0 = time.time()
    if model == "transkun":
        transcribe_transkun(audio, midi, device)
    elif model == "aria":
        transcribe_aria(audio, midi, device)
    elif model == "bytedance":
        transcribe_bytedance(audio, midi, device, progress)
    else:
        raise TranscriptionError(f"Unknown engine: {model}")
    if not midi.exists():
        raise TranscriptionError("the engine did not produce a MIDI file.")
    normalize_midi(midi)
    # note tenute che nel disco si sono già spente (prima di riportare i tempi all'originale:
    # qui MIDI e audio dato al motore coincidono)
    trimmed = 0
    if trim_long:
        try:
            trimmed = trim_to_audio(midi, audio)
        except Exception as e:   # è una rifinitura: se non riesce, resta il MIDI del motore
            print(f"[Dusty Keys] Could not check the note lengths: {e}", flush=True)
    if warp:   # attacco riaccordato: tempi riportati prima all'audio intonato…
        import audio_prep as ap
        ap.remap_midi_times(midi, warp)
    if factor != 1.0:   # …e poi a quelli della registrazione originale
        import audio_prep as ap
        ap.scale_midi_times(midi, factor)
    stats = clean_midi(midi, min_velocity, min_duration_ms, merge_repeated, trimmed)
    return {"model": model, "label": ENGINE_LABELS[model], "midi": str(midi),
            "stats": stats, "seconds": time.time() - t0, "error": None}


def run_pipeline(
    audio_file: str | None,
    youtube_url: str | None,
    separate: str | bool,   # "nessuna", "voce" (toglie la voce) o "piano" (isola il pianoforte)
    models: list[str] | str = "bytedance",
    device_pref: str = "auto",
    start: float | None = None,
    end: float | None = None,
    min_velocity: int = 0,
    min_duration_ms: int = 0,
    progress=lambda frac, desc="": None,
    clean: str = "nessuna",
    fix_tuning: bool = True,
    merge_repeated: bool = True,   # unisce le note ribattute false (vedi merge_repeats)
    trim_long: bool = False,       # accorcia le note già spente nell'audio (vedi trim_to_audio)
) -> dict:
    """Prepara l'audio una volta sola e lo trascrive con uno o più motori.
    Se un motore fallisce gli altri proseguono; errore solo se falliscono tutti."""
    if isinstance(models, str):
        models = [models]
    models = [m for m in ENGINE_LABELS if m in models]   # ordine fisso, senza doppioni
    if not models:
        raise TranscriptionError("Choose at least one transcription engine.")
    job = WORK_DIR / uuid.uuid4().hex[:10]
    job.mkdir(parents=True)
    device = pick_device(device_pref)

    progress(0.02, "Preparing the source…")
    if youtube_url and youtube_url.strip():
        progress(0.05, "Downloading from YouTube…")
        src, name, meta = download_youtube(youtube_url.strip(), job)
        name = name or "youtube"
        source = youtube_url.strip()
    elif audio_file:
        src = Path(audio_file)
        meta = audio_tags(src)
        name = (f"{meta['artist']} - {meta['track']}" if meta.get("artist") and meta.get("track")
                else meta.get("track") or Path(audio_file).stem)
        source = Path(audio_file).name
    else:
        raise TranscriptionError("Upload an audio file or paste a YouTube link.")

    progress(0.12, "Converting the audio…")
    wav = to_wav(src, job / "input.wav", start=start, end=end)
    prep = prepare_audio(job, wav, clean, fix_tuning, progress)
    audio = prep["audio"]

    separate = separation_mode(separate)
    if separate != "nessuna":
        progress(0.27, {"piano": "Isolating the piano (Demucs)",
                        "voce": "Removing the vocals (Demucs)",
                        "voce_roformer": "Removing the vocals (RoFormer)"}[separate]
                 + "… this may take a few minutes")
        audio = separate_audio(audio, job, device, separate)

    safe = safe_filename(name)
    compare = len(models) > 1
    results = []
    span = 0.6 / len(models)
    for i, m in enumerate(models):
        label = ENGINE_LABELS[m]
        step = f" ({i + 1}/{len(models)})" if compare else ""
        progress(0.3 + i * span, f"Transcribing with {label}{step}… (this may take a few minutes)")
        try:
            results.append(_transcribe_one(m, audio, job, safe, compare, device, prep["factor"],
                                           min_velocity, min_duration_ms, progress, merge_repeated,
                                           trim_long, prep.get("warp")))
        except TranscriptionError as e:
            if not compare:
                raise
            results.append({"model": m, "label": label, "error": str(e)})
    ok = [r for r in results if not r["error"]]
    if not ok:
        raise TranscriptionError("No engine managed to transcribe the song:\n\n"
                                 + "\n\n".join(f"{r['label']}: {r['error']}" for r in results))
    progress(1.0, "Done")

    shown_audio = audio if (separate != "nessuna" or prep["changed"]) else None
    return {
        "name": name,
        "source": source,
        "meta": meta,   # artista, album, traccia trovati da YouTube o nei tag del file
        "results": results,
        "prep": prep,
        "separated": separate,
        "processed_audio": str(shown_audio) if shown_audio else None,
        "device": device,
    }
