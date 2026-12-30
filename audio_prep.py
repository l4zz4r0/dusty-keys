"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Preparazione dell'audio prima della trascrizione, pensata per le registrazioni storiche
(78 giri anni '20-'30): pulizia del rumore e correzione dell'intonazione.

- Pulizia: filtri ffmpeg a tre intensità. Toglie click e crepitio (adeclick), riduce il
  fruscio (afftdn) e taglia le frequenze dove c'è quasi solo rumore. Una pulizia troppo
  forte cancella anche le note deboli: conviene confrontare le intensità.
- Intonazione: i 78 giri venivano incisi e riversati a velocità non esatte e i pianoforti
  non erano sempre a La 440. Lo scarto viene misurato in centesimi e corretto cambiando la
  velocità di riproduzione, come se si regolasse il giradischi. Poiché cambia di poco
  anche la durata, i tempi del MIDI vengono poi riportati a quelli della registrazione.
- Attacco: se il disco parte lento e il primo secondo è fuori tono rispetto al resto, quel
  tratto viene riaccordato a parte (vedi attack_drift / fix_attack).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

# filtri ffmpeg per livello di pulizia
# leggera: solo click e banda; media e forte aggiungono la riduzione del fruscio (afftdn)
CLEAN_PRESETS = {
    "leggera": "highpass=f=45,lowpass=f=9000,adeclick",
    "media": "highpass=f=55,lowpass=f=7500,adeclick=t=2,afftdn=nr=12:nf=-45",
    "forte": "highpass=f=65,lowpass=f=6000,adeclick=t=1.5,adeclip,afftdn=nr=20:nf=-40",
}
CLEAN_LABELS = {"nessuna": "None", "leggera": "Light", "media": "Medium", "forte": "Strong"}

TUNE_MIN_CENTS = 5        # sotto questo scarto non si corregge


class PrepError(RuntimeError):
    pass


def _ffmpeg(ffmpeg: str, src: Path, dst: Path, afilter: str, what: str) -> Path:
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
           "-af", afilter, "-c:a", "pcm_s16le", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not dst.exists():
        raise PrepError(f"Error during {what}:\n{(r.stderr or '').strip()[-800:]}")
    return dst


def measure_delay(processed: Path, original: Path, max_seconds: float = 20.0,
                  max_delay_s: float = 0.2) -> int:
    """Ritardo in campioni di 'processed' rispetto a 'original' (positivo = in ritardo),
    misurato con la correlazione incrociata sui primi secondi."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import correlate
    a, sr = sf.read(str(processed), frames=int(44100 * max_seconds), always_2d=True)
    b, _ = sf.read(str(original), frames=int(44100 * max_seconds), always_2d=True)
    a, b = a.mean(axis=1), b.mean(axis=1)
    n = min(len(a), len(b))
    if n < sr // 2:
        return 0
    c = correlate(a[:n], b[:n], mode="full", method="fft")
    lags = np.arange(-(n - 1), n)
    window = np.abs(lags) <= int(max_delay_s * sr)
    return int(lags[window][np.argmax(c[window])])


def shift_audio(path: Path, samples: int) -> None:
    """Riporta in anticipo l'audio di 'samples' campioni, mantenendo la stessa durata."""
    import numpy as np
    import soundfile as sf
    if samples <= 0:
        return
    y, sr = sf.read(str(path), always_2d=True)
    y = np.concatenate([y[samples:], np.zeros((samples, y.shape[1]), dtype=y.dtype)])
    sf.write(str(path), y, sr, subtype="PCM_16")


def clean_historical(ffmpeg: str, src: Path, dst: Path, level: str) -> Path:
    """Pulizia per registrazioni storiche. level: 'leggera', 'media' o 'forte'."""
    if level not in CLEAN_PRESETS:
        raise PrepError(f"Unknown cleanup level: {level}")
    # alimiter finale: la riduzione del rumore non deve mai portare il segnale in saturazione
    _ffmpeg(ffmpeg, src, dst, CLEAN_PRESETS[level] + ",alimiter=limit=0.95",
            f"audio cleanup ({CLEAN_LABELS[level].lower()})")
    # la riduzione del fruscio ritarda l'audio (~25 ms): le note del MIDI risulterebbero in
    # ritardo rispetto alla registrazione, quindi il ritardo viene misurato e tolto
    shift_audio(dst, measure_delay(dst, src))
    return dst


def estimate_tuning_cents(wav: Path, max_seconds: float = 240.0) -> float:
    """Scarto medio dell'intonazione rispetto a La 440, in centesimi (-50..+50).
    Positivo = registrazione crescente, negativo = calante."""
    import librosa
    import numpy as np
    y, sr = librosa.load(str(wav), sr=22050, mono=True, duration=max_seconds)
    if y.size < sr or float(np.max(np.abs(y))) < 1e-4:
        return 0.0
    # solo la zona tra La1 e La6: sopra, l'inarmonicità del pianoforte falsa la misura
    tuning = librosa.estimate_tuning(y=y, sr=sr, bins_per_octave=12, resolution=0.01,
                                     fmin=55.0, fmax=1760.0)
    return float(tuning) * 100.0


def tuning_factor(cents: float) -> float:
    """Fattore di velocità che porta la registrazione a La 440 (minore di 1 = più lenta)."""
    return 2.0 ** (-cents / 1200.0)


def retune(ffmpeg: str, src: Path, dst: Path, cents: float, sr: int = 44100) -> Path:
    """Corregge l'intonazione cambiando la velocità di riproduzione (altezza e durata insieme)."""
    f = tuning_factor(cents)
    return _ffmpeg(ffmpeg, src, dst, f"asetrate={sr * f:.3f},aresample={sr}",
                   "pitch correction")


def scale_midi_times(path: Path, factor: float) -> None:
    """Moltiplica tutti i tempi del MIDI per factor (riallinea alla registrazione originale)."""
    import pretty_midi
    pm = pretty_midi.PrettyMIDI(str(path))
    for inst in pm.instruments:
        for n in inst.notes:
            n.start *= factor
            n.end *= factor
        for c in inst.control_changes:
            c.time *= factor
        for b in inst.pitch_bends:
            b.time *= factor
    pm.write(str(path))


# --- Attacco: il disco che parte lento ---------------------------------------------------
# Nel primo secondo il 78 giri a volte non è ancora a velocità (o il riversamento parte con il
# piatto che accelera): l'attacco suona calante anche di mezzo semitono rispetto al resto, e il
# motore scrive mezzo tono sotto le note del primo accordo. La correzione unica dell'intonazione,
# misurata sull'intero brano, non lo può vedere. Qui l'intonazione dei primi secondi viene seguita
# a piccoli passi e, se l'attacco si scosta, quel tratto viene riaccordato cambiando la velocità
# in modo continuo (come un giradischi che si stabilizza), senza toccare il resto del brano.

ATTACK_MIN_CENTS = 20     # scostamento dell'attacco oltre cui si corregge
ATTACK_SETTLE_CENTS = 12  # sotto questo scostamento (due misure di fila) l'attacco è assestato
ATTACK_MAX_RAMP_S = 12.0  # la partenza lenta può durare fino a una dozzina di secondi
ATTACK_PEAK_S = 1.0       # lo scostamento più forte deve stare nel primo secondo
# finestre di misura: corte nei primi 2 s (la partenza cambia in fretta), poi più lunghe e
# più affidabili; il riferimento è il tratto stabile da 15 a 55 s (finestre da 2 s)
_ATTACK_FAST = (2.0, 0.3, 0.1)      # (fino a s, finestra, passo)
_ATTACK_SLOW = (1.0, 0.5)
_ATTACK_REF = (15.0, 55.0, 2.0)


def _window_tuning(y, sr: int, a: float, b: float) -> float | None:
    """Scostamento medio (cents, -50..+50) dal temperamento equabile nella finestra a-b secondi."""
    import librosa
    import numpy as np
    s = y[max(0, int(a * sr)):int(b * sr)]
    if len(s) < int(0.2 * sr):
        return None
    p, m = librosa.piptrack(y=s, sr=sr, n_fft=4096, hop_length=512, fmin=80, fmax=2000)
    if not (m > 0).any():
        return None
    f = p[(m >= np.percentile(m[m > 0], 90)) & (p > 0)]
    if len(f) < 5:
        return None
    c = (librosa.hz_to_midi(f) - np.round(librosa.hz_to_midi(f))) * 100
    return float(np.angle(np.mean(np.exp(2j * np.pi * c / 100)))) * 100 / (2 * np.pi)


def attack_drift(wav: Path) -> dict | None:
    """Misura se l'attacco è fuori intonazione rispetto al resto del brano (da chiamare dopo la
    correzione globale). Ritorna {"times": [...], "cents": [...], "peak": cents, "until": s} con la
    curva di correzione (cents nel tempo, 0 alla fine), oppure None se l'attacco è a posto.
    - Riferimento: il tratto stabile da 15 a 55 s (alcuni dischi impiegano vari secondi ad
      andare a velocità, quindi i primi secondi non fanno da riferimento).
    - L'intonazione viene seguita all'indietro dal tratto stabile verso l'inizio: così uno
      scostamento oltre il mezzo semitono non viene scambiato per uno nella direzione opposta.
    - Una mediana su 5 misure toglie le finestre isolate falsate da voce, glissati, rumore."""
    import librosa
    import numpy as np
    y, sr = librosa.load(str(wav), sr=22050, mono=True, duration=_ATTACK_REF[1] + 5)
    if y.size < sr * 20 or float(np.max(np.abs(y))) < 1e-4:
        return None
    dur = y.size / sr
    rms = librosa.feature.rms(y=y)[0]
    db = 20 * np.log10(rms / (rms.max() + 1e-12) + 1e-12)
    t0 = float(librosa.frames_to_time(int(np.argmax(db > -30)), sr=sr))   # primo suono
    a, b, w = _ATTACK_REF
    refs = [_window_tuning(y, sr, x, x + w) for x in np.arange(t0 + a, min(dur - w, t0 + b), w)]
    refs = np.array([r for r in refs if r is not None])
    if len(refs) < 5:
        return None
    ref = float(np.angle(np.mean(np.exp(2j * np.pi * refs / 100)))) * 100 / (2 * np.pi)
    fast_t, fast_d, slow_t, slow_d = [], [], [], []
    t = t0
    while t < t0 + ATTACK_MAX_RAMP_S + 3 and t + 1 < dur:
        fast = t < t0 + _ATTACK_FAST[0]
        win, hop = _ATTACK_FAST[1:] if fast else _ATTACK_SLOW
        r = _window_tuning(y, sr, t, t + win)
        (fast_t if fast else slow_t).append(t + win / 2)
        (fast_d if fast else slow_d).append(np.nan if r is None else (r - ref + 50) % 100 - 50)
        t += hop
    # tratto lento (dopo 2 s): il disco è già quasi a velocità, lo scostamento resta sotto il mezzo
    # semitono. Niente "srotolamento": un salto qui è rumore (voce, glissati) e srotolandolo si
    # spostava tutta la curva di un semitono (0.31.4, You Stole My Cherry). Solo mediana su 5.
    s = np.nan_to_num(np.array(slow_d, dtype=float), nan=0.0)
    s = np.array([np.median(s[max(0, i - 2):i + 3]) for i in range(len(s))])
    # primi 2 s: srotolati all'indietro partendo dal tratto lento, così −60 non diventa +40
    f = np.array(fast_d, dtype=float)
    last = float(s[0]) if len(s) else 0.0
    for i in range(len(f) - 1, -1, -1):
        if np.isnan(f[i]):
            f[i] = last
            continue
        f[i] += 100 * np.round((last - f[i]) / 100)
        last = f[i]
    f = np.array([np.median(f[max(0, i - 1):i + 2]) for i in range(len(f))])
    ts, sm = np.array(fast_t + slow_t), np.concatenate([f, s])
    if len(sm) < 5:
        return None
    end = next((i for i in range(len(sm) - 1)
                if abs(sm[i]) < ATTACK_SETTLE_CENTS and abs(sm[i + 1]) < ATTACK_SETTLE_CENTS), None)
    if not end or ts[end] - t0 > ATTACK_MAX_RAMP_S:
        return None
    head = sm[:end]
    k = int(np.argmax(np.abs(head)))
    peak = float(head[k])
    # una partenza lenta è più fuori tono all'inizio e poi si assesta: il massimo dello
    # scostamento deve stare nel primo secondo (altrimenti è una nota "blue", un glissato…)
    if abs(peak) < ATTACK_MIN_CENTS or abs(peak) > 100 or ts[k] - t0 > ATTACK_PEAK_S:
        return None
    # fino all'assestamento si segue la curva, poi si torna a 0 in mezzo secondo
    return {"times": [float(x) for x in ts[:end + 1]] + [float(ts[end]) + 0.5],
            "cents": [float(x) for x in head] + [float(sm[end]), 0.0],
            "peak": peak, "until": float(ts[end] - t0)}


def fix_attack(src: Path, dst: Path, drift: dict) -> dict:
    """Riaccorda l'attacco seguendo la curva di attack_drift, cambiando la velocità di lettura in
    modo continuo (altezza e durata insieme, come retune). Il tratto corretto cambia di poco
    durata: la mappa ritornata serve a riportare i tempi del MIDI a quelli dell'audio d'ingresso."""
    import numpy as np
    import soundfile as sf
    y, sr = sf.read(str(src), always_2d=True)
    n = y.shape[0]
    cts, ccs = np.array(drift["times"]), np.array(drift["cents"])
    m = min(n, int((cts[-1] + 0.1) * sr))   # solo il tratto da correggere (al massimo ~13 s)
    t = np.arange(m) / sr
    c = np.interp(t, cts, ccs)                 # costante prima del primo punto, 0 dopo l'ultimo
    speed = 2.0 ** (-c / 1200.0)               # calante → letto più veloce, e viceversa
    tau = np.concatenate([[0.0], np.cumsum(1.0 / speed[:-1]) / sr])   # tempo d'uscita di ogni campione
    m2 = int(tau[-1] * sr)
    phi = np.interp(np.arange(m2) / sr, tau, t)                       # tempo d'ingresso di ogni campione d'uscita
    head = np.stack([np.interp(phi, t, y[:m, k]) for k in range(y.shape[1])], axis=1)
    sf.write(str(dst), np.concatenate([head, y[m:]]), sr, subtype="PCM_16")
    return {"tau": tau[::64].tolist() + [float(tau[-1])], "t": t[::64].tolist() + [float(t[-1])],
            "shift": (m2 - m) / sr}


def remap_midi_times(path: Path, mapping: dict) -> None:
    """Riporta i tempi del MIDI dall'audio con l'attacco corretto a quello d'ingresso."""
    import numpy as np
    import pretty_midi
    tau, t, shift = np.array(mapping["tau"]), np.array(mapping["t"]), mapping["shift"]

    def f(x: float) -> float:
        return float(np.interp(x, tau, t)) if x < tau[-1] else x - shift

    pm = pretty_midi.PrettyMIDI(str(path))
    for inst in pm.instruments:
        for n in inst.notes:
            n.start, n.end = f(n.start), max(f(n.end), f(n.start) + 1e-3)
        for c in inst.control_changes:
            c.time = f(c.time)
        for b in inst.pitch_bends:
            b.time = f(b.time)
    pm.write(str(path))
