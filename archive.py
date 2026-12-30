"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Archivio dei MIDI di Dusty Keys.

Ogni trascrizione riuscita viene salvata in archivio/<brano>/, un file per motore:
    archivio/Jelly_Roll_Morton-King_Porter_Stomp/
        Jelly_Roll_Morton-King_Porter_Stomp_aria.mid
        Jelly_Roll_Morton-King_Porter_Stomp_bytedance.mid
        Jelly_Roll_Morton-King_Porter_Stomp_bytedance_2.mid     (seconda trascrizione)
        info.json        (titolo, artista, album, numero di traccia e dati di ogni versione)

Una nuova trascrizione dello stesso brano con lo stesso motore non sovrascrive la precedente.
Si conservano solo i MIDI: l'audio resta nella cartella di lavoro temporanea.

Artista, album e numero di traccia stanno in info.json: le cartelle restano piatte (una per
brano) e l'interfaccia raggruppa per album. Un brano senza album è un "brano singolo".
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARCHIVE_DIR = Path(os.environ.get("DUSTYKEYS_ARCHIVE", ROOT / "archivio"))
_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]*$")
_LOCK = threading.Lock()   # più dispositivi possono usare l'app insieme


class ArchiveError(RuntimeError):
    pass


def _safe_name(name: str) -> str:
    if not name or not _SAFE.match(name) or ".." in name:
        raise ArchiveError("Invalid name.")
    return name


def song_dir(song: str) -> Path:
    path = (ARCHIVE_DIR / _safe_name(song)).resolve()
    if path.parent != ARCHIVE_DIR.resolve():
        raise ArchiveError("Invalid path.")
    return path


def midi_path(song: str, file: str) -> Path:
    if not file.lower().endswith(".mid"):
        raise ArchiveError("Only MIDI files can be opened.")
    path = (song_dir(song) / _safe_name(file)).resolve()
    if path.parent != song_dir(song):
        raise ArchiveError("Invalid path.")
    return path


def _read_info(folder: Path) -> dict:
    try:
        return json.loads((folder / "info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_info(folder: Path, info: dict) -> None:
    tmp = folder / "info.json.tmp"
    tmp.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(folder / "info.json")


def _free_name(folder: Path, stem: str) -> str:
    """'stem.mid', oppure 'stem_2.mid', 'stem_3.mid'… se esiste già."""
    name, n = f"{stem}.mid", 2
    while (folder / name).exists():
        name, n = f"{stem}_{n}.mid", n + 1
    return name


META_KEYS = ("artist", "album", "track_number")
EDIT_KEYS = META_KEYS + ("title", "recording")   # modificabili a mano dall'Archivio


def _clean_meta(meta: dict) -> dict:
    out = {}
    for k in META_KEYS:
        v = meta.get(k)
        if k == "track_number":
            try:
                v = int(v) if v not in (None, "") else None
            except (TypeError, ValueError):
                v = None
            if v is not None and not 0 < v < 1000:
                v = None
        else:
            v = re.sub(r"\s+", " ", str(v or "")).strip()[:200]
        out[k] = v or None
    return out


def _midi_stats(path) -> dict:
    try:
        import pretty_midi
        pm = pretty_midi.PrettyMIDI(str(path))
        return {"note": sum(len(i.notes) for i in pm.instruments), "durata": pm.get_end_time()}
    except Exception:
        return {}


def _same_song_or_new(song: str, res: dict) -> str:
    """Due brani con lo stesso titolo non sono per forza lo stesso brano (es. «The Snitchers
    Blues» traccia 2 e traccia 22 dello stesso album). Se nella cartella c'è già un brano con
    album o numero di traccia diversi da quelli del nuovo, il nuovo va in una cartella sua
    («…_2», «…_3»…). Lo stesso video ritrascritto resta invece una nuova versione."""
    meta = _clean_meta(res.get("meta") or {})
    forced = _clean_meta(res.get("meta_override") or {})
    new = {k: forced[k] if forced[k] is not None else meta[k] for k in ("album", "track_number")}
    src = res.get("source")
    base, n = song, 2
    while True:
        folder = ARCHIVE_DIR / song
        info = _read_info(folder) if folder.exists() else {}
        if not info or not any(folder.glob("*.mid")):
            return song
        if src and any(v.get("source") == src for v in info.get("versions", {}).values()):
            return song   # stesso video: è un'altra versione dello stesso brano
        clash = any(new[k] is not None and info.get(k) not in (None, "") and info.get(k) != new[k]
                    for k in ("album", "track_number"))
        if not clash:
            return song
        song, n = f"{base}_{n}", n + 1


def save_results(res: dict, safe_filename, song: str | None = None) -> dict:
    """Copia nell'archivio i MIDI di una trascrizione. Ritorna {"song", "title", "files", "album",
    "piano": [(motore, file)] i MIDI di pianoforte, uno per motore, per aprirli nel piano roll}.
    res["meta"]: artista/album/traccia trovati automaticamente, usati solo se il brano non li
    ha già (non cancellano le correzioni fatte a mano); res["meta_override"]: scelti
    dall'utente (tab Coda), sostituiscono quelli presenti.
    song: cartella in cui salvare (ritrascrizione di un brano dell'archivio), invece di quella
    ricavata dal titolo."""
    ok = [r for r in res["results"] if not r.get("error")]
    if not ok:
        return {"song": None, "title": res.get("name"), "files": [], "piano": []}
    title = res.get("name") or "song"
    retranscription = bool(song)
    if song:
        song_dir(song)   # valida il nome
    else:
        song = safe_filename(title)
    prep = res.get("prep") or {}
    with _LOCK:
        if not retranscription:
            song = _same_song_or_new(song, res)
        folder = ARCHIVE_DIR / song
        folder.mkdir(parents=True, exist_ok=True)
        info = _read_info(folder)
        info.setdefault("title", title)
        auto = _clean_meta(res.get("meta") or {})
        forced = _clean_meta(res.get("meta_override") or {})
        for k in META_KEYS:
            if forced[k] is not None:
                info[k] = forced[k]
            elif auto[k] is not None and not info.get(k):
                info[k] = auto[k]
        versions = info.setdefault("versions", {})
        saved, piano = [], []
        now = datetime.now().isoformat(timespec="seconds")
        for r in ok:
            src = r.get("midi")
            if not src or not Path(src).exists():
                continue
            name = _free_name(folder, f"{song}_{r['model']}")
            shutil.copy2(src, folder / name)
            st = r.get("stats") or {}
            versions[name] = {
                "engine": r["model"], "label": r.get("label", r["model"]),
                "date": now, "notes": st.get("note"), "duration": st.get("durata"),
                "clean": prep.get("clean"), "cents": prep.get("cents"), "attack": prep.get("attack"),
                "app": _app_version(),
                "separation": res.get("separated") if res.get("separated") in ("voce", "voce_roformer", "piano") else None,
                "merged": st.get("unite"),
                "trimmed": st.get("accorciate"),
                "source": res.get("source"),
            }
            saved.append(name)
            piano.append((r.get("label", r["model"]), name))
        _write_info(folder, info)
    return {"song": song, "title": title, "files": saved, "album": info.get("album"), "piano": piano}


def _app_version() -> str | None:
    """Versione di Dusty Keys che ha fatto la trascrizione (per sapere quali correzioni c'erano)."""
    try:
        from engines import __version__
        return __version__
    except Exception:
        return None


def _song_entry(folder: Path) -> dict | None:
    """Un brano con le sue versioni, come lo mostra l'Archivio; None se la cartella non ha MIDI."""
    info = _read_info(folder)
    meta = info.get("versions", {})
    srcs = _sources(info)
    versions = []
    for f in sorted(folder.glob("*.mid")):
        m = meta.get(f.name, {})
        stat = f.stat()
        versions.append({
            "file": f.name, "engine": m.get("engine", ""), "label": m.get("label") or f.stem,
            "date": m.get("date") or datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            "notes": m.get("notes"), "duration": m.get("duration"),
            "clean": m.get("clean"), "cents": m.get("cents"), "attack": m.get("attack"), "size": stat.st_size,
            "separation": m.get("separation"), "source": m.get("source"), "merged": m.get("merged"), "trimmed": m.get("trimmed"),
            "note": m.get("note") or "",
            "edited": m.get("edited"),   # data dell'ultima correzione a mano nel piano roll
            "transpose": _version_transpose(info, f.name),
            "source_n": (srcs.index(m["source"]) + 1) if m.get("source") in srcs else None,
        })
    if not versions:
        return None
    versions.sort(key=lambda v: v["date"], reverse=True)
    updated = versions[0]["date"]
    pref = info.get("preferred") if any(v["file"] == info.get("preferred") for v in versions) else None
    if pref:   # la versione preferita viene per prima
        versions.sort(key=lambda v: v["file"] != pref)
    return {"song": folder.name, "title": info.get("title") or folder.name.replace("_", " "),
            "artist": info.get("artist") or "", "album": info.get("album") or "",
            "track_number": info.get("track_number"), "recording": info.get("recording") or "",
            "preferred": pref, "sources": len(srcs),
            "favorite": info.get("favorite") or None,   # data in cui è diventato preferito
            "updated": updated, "versions": versions}


def list_songs() -> list[dict]:
    """Brani in archivio, dal più recente. I file aggiunti o tolti a mano vengono rilevati."""
    if not ARCHIVE_DIR.exists():
        return []
    songs = [s for s in (_song_entry(folder) for folder in ARCHIVE_DIR.iterdir()
                         if folder.is_dir() and _SAFE.match(folder.name)) if s]
    songs.sort(key=lambda s: s["updated"], reverse=True)
    return songs


def get_song(song: str) -> dict:
    """Un solo brano (per la testata del piano roll): non serve leggere tutto l'archivio."""
    folder = song_dir(song)
    entry = _song_entry(folder) if folder.is_dir() else None
    if entry is None:
        raise ArchiveError("This song is no longer in the archive.")
    return entry


def delete_version(song: str, file: str) -> None:
    path = midi_path(song, file)
    with _LOCK:
        if not path.exists():
            raise ArchiveError("This version no longer exists.")
        path.unlink()
        folder = path.parent
        info = _read_info(folder)
        info.get("versions", {}).pop(file, None)
        if info.get("preferred") == file:
            info.pop("preferred", None)
        if any(folder.glob("*.mid")):
            _write_info(folder, info)
        else:   # era l'ultima versione: via anche il brano
            shutil.rmtree(folder, ignore_errors=True)


def replace_midi(song: str, file: str, data: bytes) -> dict:
    """Sostituisce il MIDI di una versione con quello modificato nel piano roll (le note
    corrette a mano). Il file viene scritto per intero e poi messo al posto del vecchio, così un
    errore a metà non lascia un MIDI rovinato. Note e durata della versione si aggiornano."""
    path = midi_path(song, file)
    if not data.startswith(b"MThd") or len(data) > 20_000_000:
        raise ArchiveError("The file sent is not a valid MIDI file.")
    with _LOCK:
        if not path.exists():
            raise ArchiveError("This version no longer exists.")
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        folder = path.parent
        info = _read_info(folder)
        v = info.setdefault("versions", {}).setdefault(file, {})
        st = _midi_stats(path)
        if "note" in st:
            v["notes"] = st["note"]
        if "durata" in st:
            v["duration"] = round(float(st["durata"]), 3)
        v["edited"] = datetime.now().isoformat(timespec="seconds")
        _write_info(folder, info)
    return {"notes": v.get("notes"), "duration": v.get("duration"), "edited": v["edited"]}


def delete_song(song: str) -> None:
    folder = song_dir(song)
    with _LOCK:
        if not folder.exists():
            raise ArchiveError("This song no longer exists.")
        shutil.rmtree(folder)


def album_songs(artist: str, album: str) -> list[str]:
    """Cartelle dei brani di un album (stesso criterio dello zip dell'album)."""
    if not album:
        return []
    return [s["song"] for s in list_songs() if s["album"] == album and s["artist"] == (artist or "")]


def delete_album(artist: str, album: str) -> int:
    """Elimina tutti i brani di un album (con tutte le loro versioni). Ritorna quanti brani."""
    songs = album_songs(artist, album)
    if not songs:
        raise ArchiveError("Album not found.")
    with _LOCK:
        for song in songs:
            folder = song_dir(song)
            if folder.exists():
                shutil.rmtree(folder)
    return len(songs)


def update_meta(song: str, meta: dict) -> dict:
    """Modifica titolo, artista, album, numero di traccia e dati dell'incisione di un brano
    (album vuoto = brano singolo; il titolo non può restare vuoto), e se è tra i preferiti."""
    folder = song_dir(song)
    with _LOCK:
        if not folder.exists():
            raise ArchiveError("This song no longer exists.")
        info = _read_info(folder)
        clean = _clean_meta(meta)
        for k in META_KEYS:
            if k in meta:
                if clean[k] is None:
                    info.pop(k, None)
                else:
                    info[k] = clean[k]
        if "title" in meta:
            title = re.sub(r"\s+", " ", str(meta["title"] or "")).strip()[:200]
            if not title:
                raise ArchiveError("The title can't be empty.")
            info["title"] = title
        if "recording" in meta:
            rec = re.sub(r"\s+", " ", str(meta["recording"] or "")).strip()[:300]
            if rec:
                info["recording"] = rec
            else:
                info.pop("recording", None)
        if "favorite" in meta:   # brano preferito (quelli che si stanno studiando): si ricorda da quando
            if meta["favorite"]:
                info.setdefault("favorite", datetime.now().isoformat(timespec="seconds"))
            else:
                info.pop("favorite", None)
        _write_info(folder, info)
    return {k: info.get(k) for k in EDIT_KEYS + ("favorite",)}


def _clamp_tr(value) -> int:
    try:
        return max(-24, min(24, int(value or 0)))
    except (TypeError, ValueError):
        return 0


def _version_transpose(info: dict, file: str) -> int:
    """Trasposizione ricordata per una versione. Fino alla 0.26 era una sola per tutto il brano
    (info["transpose"]): vale ancora per le versioni che non ne hanno una loro."""
    m = info.get("versions", {}).get(file) or {}
    return _clamp_tr(m["transpose"] if "transpose" in m else info.get("transpose"))


def get_transpose(song: str, file: str) -> int:
    """Trasposizione ricordata per una versione del brano (in semitoni): il MIDI non viene
    modificato. Ogni versione ha la sua: due trascrizioni dello stesso brano da registrazioni
    diverse possono suonare in tonalità diverse (per esempio un disco riversato più veloce)."""
    path = midi_path(song, file)
    if not path.exists():
        raise ArchiveError("This version no longer exists.")
    return _version_transpose(_read_info(path.parent), file)


def set_transpose(song: str, file: str, value) -> int:
    path = midi_path(song, file)
    try:
        value = max(-24, min(24, int(value)))
    except (TypeError, ValueError):
        raise ArchiveError("Invalid transposition.")
    with _LOCK:
        if not path.exists():
            raise ArchiveError("This version no longer exists.")
        folder = path.parent
        info = _read_info(folder)
        versions = info.setdefault("versions", {})
        legacy = info.pop("transpose", None)
        if legacy:   # la vecchia trasposizione del brano passa alle versioni, una per una
            for f in folder.glob("*.mid"):
                if f.name != file and "transpose" not in versions.get(f.name, {}):
                    versions.setdefault(f.name, {})["transpose"] = _clamp_tr(legacy)
        m = versions.setdefault(file, {})
        if value:
            m["transpose"] = value
        else:
            m.pop("transpose", None)
        _write_info(folder, info)
    return value


def album_zip(artist: str, album: str, only_preferred: bool = False) -> tuple[str, bytes]:
    """Tutti i MIDI di un album in un .zip, nominati "NN - Titolo - Motore.mid".
    only_preferred: una sola versione per brano, la preferita (o, se non è indicata, la più
    recente). Ritorna (nome del file zip, contenuto)."""
    import zipfile
    songs = [s for s in list_songs() if s["album"] == album and s["artist"] == (artist or "")]
    if not album or not songs:
        raise ArchiveError("Album not found.")
    songs.sort(key=lambda s: (s["track_number"] or 999, s["title"].lower()))
    buf = io.BytesIO()
    used: set[str] = set()
    index = [" - ".join(x for x in (artist, album) if x), ""]
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for s in songs:
            prefix = f"{s['track_number']:02d} - " if s["track_number"] else ""
            title = _plain(_strip_artist(s["title"], artist))
            index.append(prefix + _strip_artist(s["title"], artist))
            if s.get("recording"):
                index.append("     " + s["recording"])
            versions = sorted(s["versions"], key=lambda v: v["file"])
            if only_preferred:   # una per brano, senza il nome del motore
                pick = next((v for v in versions if v["file"] == s.get("preferred")), None) or \
                       max(versions, key=lambda v: v["date"])
                name = (prefix + title or "song") + ".mid"
                while name in used:
                    name = name[:-4] + "_.mid"
                used.add(name)
                z.write(midi_path(s["song"], pick["file"]), name)
                continue
            for v in versions:
                extra = re.search(r"_(\d+)\.mid$", v["file"])
                parts = [prefix + title, _plain(v["label"])]
                if extra:
                    parts.append(f"#{extra.group(1)}")
                name = " - ".join(p for p in parts if p) + ".mid"
                while name in used:
                    name = name[:-4] + "_.mid"
                used.add(name)
                z.write(midi_path(s["song"], v["file"]), name)
        if any(s.get("recording") for s in songs):   # elenco dei brani con i dati delle incisioni
            z.writestr("Songs.txt", "\n".join(index) + "\n")
    zip_name = _plain(" - ".join(x for x in (artist, album) if x)) or "album"
    return zip_name + (" - preferred" if only_preferred else "") + ".zip", buf.getvalue()


def _strip_artist(title: str, artist: str) -> str:
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    if artist and len(parts) == 2 and parts[0].strip().lower() == artist.lower():
        return parts[1].strip()
    return title


def _plain(name: str) -> str:
    """Nome di file leggibile ma valido su Windows, macOS e Linux."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name).strip(" .")[:120]


def song_sources(song: str) -> tuple[str, list[str]]:
    """(titolo, link YouTube del brano): le fonti da cui è stato trascritto, nell'ordine in cui
    sono state usate la prima volta (fonte 1, fonte 2…). I file audio non contano: l'audio non
    viene conservato."""
    folder = song_dir(song)
    if not folder.exists():
        raise ArchiveError("This song no longer exists.")
    info = _read_info(folder)
    return info.get("title") or song, _sources(info)


def _sources(info: dict) -> list[str]:
    out = []
    for v in sorted(info.get("versions", {}).values(), key=lambda v: v.get("date") or ""):
        src = str(v.get("source") or "")
        if src.startswith("http") and src not in out:
            out.append(src)
    return out


def set_version_meta(song: str, file: str, meta: dict) -> dict:
    """Nota di una versione ("riversamento migliore"…) e versione preferita del brano."""
    path = midi_path(song, file)
    with _LOCK:
        if not path.exists():
            raise ArchiveError("This version no longer exists.")
        folder = path.parent
        info = _read_info(folder)
        v = info.setdefault("versions", {}).setdefault(file, {})
        if "note" in meta:
            note = re.sub(r"\s+", " ", str(meta["note"] or "")).strip()[:200]
            if note:
                v["note"] = note
            else:
                v.pop("note", None)
        if "preferred" in meta:
            if meta["preferred"]:
                info["preferred"] = file
            elif info.get("preferred") == file:
                info.pop("preferred", None)
        _write_info(folder, info)
    return {"note": v.get("note"), "preferred": info.get("preferred") == file}
