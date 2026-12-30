"""
Copyright © 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).

Gestione dei motori di trascrizione: stato, menu di installazione, comandi.

Motori nell'ambiente principale dell'app (.venv):
- ByteDance  (piano_transcription_inference)  note + dinamiche + pedale
- Transkun                                     piano solo, registrazioni pulite
- Demucs                                       isola il piano nei brani con più strumenti

Motori in ambienti separati (engines/<nome>/.venv), creati con uv con la versione di Python
che serve a ciascuno, così le loro dipendenze non entrano in conflitto con l'app:
- Aria-AMT  (Python 3.11, torch 2.5, solo GPU NVIDIA)
- RoFormer  (Python 3.12, toglie la voce con audio-separator)

Uso:
    python engines.py menu            menu interattivo (lo apre launcher.py)
    python engines.py status
    python engines.py install bytedance transkun demucs aria roformer
"""

from __future__ import annotations

__version__ = "0.35.0"   # versione di Dusty Keys: aggiornarla insieme a CHANGELOG.md
__copyright__ = "© 2026 l4zz4r0"

import argparse
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENGINES = ROOT / "engines"
WIN = os.name == "nt"
INTEL_MAC = sys.platform == "darwin" and platform.machine() == "x86_64"   # niente RoFormer: vedi constraints.txt

ARIA_DIR = ENGINES / "aria"
ARIA_SRC = ARIA_DIR / "src"
ARIA_REPO = "https://github.com/EleutherAI/aria-amt.git"
ARIA_CKPT = ARIA_DIR / "piano-medium-double-1.0.safetensors"
ARIA_CKPT_URL = ("https://huggingface.co/datasets/loubb/aria-midi/resolve/main/"
                 "piano-medium-double-1.0.safetensors?download=true")
ARIA_PY = "3.11"
ARIA_TORCH_NEW = "2.8"   # per le GPU Blackwell (RTX serie 50): prima versione stabile con CUDA 12.8

ROFORMER_DIR = ENGINES / "roformer"
ROFORMER_MODELS = ROFORMER_DIR / "models"
ROFORMER_PY = "3.12"
# BS-RoFormer per voce/strumentale, dal catalogo di Ultimate Vocal Remover (SDR voce ~12,9)
ROFORMER_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"

BYTEDANCE_CKPT = (Path.home() / "piano_transcription_inference_data"
                  / "note_F1=0.9677_pedal_F1=0.9186.pth")

ORDER = ["bytedance", "transkun", "demucs", "aria", "roformer"]
SEPARATORS = ("demucs", "roformer")   # non trascrivono: preparano l'audio
# motore: (nome, a cosa serve, spazio occupato). I primi tre condividono PyTorch, fino a 5 GB
INFO = {
    "bytedance":  ("ByteDance",  "notes + dynamics + pedal (recommended without a GPU)", ""),
    "transkun":   ("Transkun",   "solo piano, clean recordings", ""),
    "demucs":     ("Demucs",     "removes vocals or isolates the piano", ""),
    "aria":       ("Aria-AMT",   "most robust on old records · NVIDIA GPU only", "~7.5 GB"),
    "roformer":   ("RoFormer",   "removes vocals better than Demucs (recommended)", "~8 GB"),
}


class EngineError(RuntimeError):
    pass


def app_version() -> str:
    return __version__


# ---------------------------------------------------------------- stato

def venv_bin(engine_dir: Path, name: str) -> Path:
    sub = "Scripts" if WIN else "bin"
    exe = name + (".exe" if WIN else "")
    return engine_dir / ".venv" / sub / exe


def _has(*modules: str) -> bool:
    return all(importlib.util.find_spec(m) is not None for m in modules)


def _bytedance_state() -> str:
    if not _has("piano_transcription_inference", "audioread"):
        return "assente"
    ok = BYTEDANCE_CKPT.exists() and BYTEDANCE_CKPT.stat().st_size >= 1.6e8
    return "ok" if ok else "incompleto"


def _aria_state() -> str:
    exe = venv_bin(ARIA_DIR, "aria-amt").exists()
    ckpt = ARIA_CKPT.exists() and ARIA_CKPT.stat().st_size > 5e7
    return "ok" if exe and ckpt else ("incompleto" if exe or ARIA_DIR.exists() else "assente")


def _roformer_state() -> str:
    exe = venv_bin(ROFORMER_DIR, "audio-separator").exists()
    model = ROFORMER_MODELS / ROFORMER_MODEL
    ok = model.exists() and model.stat().st_size > 5e7
    return "ok" if exe and ok else ("incompleto" if ROFORMER_DIR.exists() else "assente")


def state(name: str) -> str:
    """'ok', 'incompleto' o 'assente'."""
    return {
        "bytedance": _bytedance_state,
        "transkun": lambda: "ok" if _has("transkun", "pkg_resources") else
                            ("incompleto" if _has("transkun") else "assente"),
        "demucs": lambda: "ok" if _has("demucs") else "assente",
        "aria": _aria_state,
        "roformer": _roformer_state,
    }[name]()


def ready(name: str) -> bool:
    # ByteDance scarica da solo i pesi mancanti al primo uso: basta il pacchetto
    if name == "bytedance":
        return _bytedance_state() != "assente"
    return state(name) == "ok"


def status() -> dict:
    return {n: ready(n) for n in ORDER}


INSTALL_HINT = "on the computer running Dusty Keys, open Settings → Engines"


# ---------------------------------------------------------------- correzione Aria-AMT

# testo presente in ogni versione della correzione: evita di applicarla due volte
ARIA_PATCH_MARK = "lettura audio senza le librerie FFmpeg di torchaudio"
ARIA_PATCH = '''

# --- correzione Dusty Keys: lettura audio senza le librerie FFmpeg di torchaudio -------------------
# torchaudio 2.5 supporta solo FFmpeg 4-6: con FFmpeg 7 StreamReader non si inizializza e
# la trascrizione fallisce. Qui, solo in questo modulo, `torchaudio` viene sostituito da un
# proxy che legge i file con soundfile e lascia invariato tutto il resto.
import types as _dk_types
import numpy as _dk_np
import soundfile as _dk_sf
import torchaudio as _dk_ta


def _dk_read(path, frame_offset=0, num_frames=-1):
    with _dk_sf.SoundFile(path) as f:
        sr = f.samplerate
        if frame_offset:
            f.seek(int(frame_offset))
        n = int(num_frames) if num_frames and num_frames > 0 else -1
        data = f.read(frames=n, dtype="float32", always_2d=True)
    return data, sr  # (frames, canali)


class _DKStreamReader:
    def __init__(self, src, *args, **kwargs):
        self._src, self._offset, self._fpc, self._sr = src, 0.0, None, None

    def seek(self, timestamp, *args, **kwargs):
        self._offset = float(timestamp)

    def add_basic_audio_stream(self, frames_per_chunk, stream_index=None, sample_rate=None,
                               **kwargs):
        self._fpc, self._sr = int(frames_per_chunk), sample_rate

    def stream(self, *args, **kwargs):
        data, sr = _dk_read(self._src)
        wav = torch.from_numpy(_dk_np.ascontiguousarray(data.T))  # (canali, frames)
        if self._sr and sr != self._sr:
            wav = _dk_ta.functional.resample(wav, orig_freq=sr, new_freq=self._sr)
            sr = self._sr
        wav = wav.T.contiguous()  # (frames, canali), come StreamReader
        for i in range(int(self._offset * sr), wav.shape[0], self._fpc):
            yield (wav[i:i + self._fpc],)


class _DKInfo:
    def __init__(self, path):
        i = _dk_sf.info(path)
        self.sample_rate, self.num_frames, self.num_channels = i.samplerate, i.frames, i.channels


class _DKTorchaudio:
    io = _dk_types.SimpleNamespace(StreamReader=_DKStreamReader)

    def __getattr__(self, name):
        return getattr(_dk_ta, name)

    @staticmethod
    def info(path, *args, **kwargs):
        return _DKInfo(path)

    @staticmethod
    def load(path, frame_offset=0, num_frames=-1, *args, **kwargs):
        data, sr = _dk_read(path, frame_offset, num_frames)
        return torch.from_numpy(_dk_np.ascontiguousarray(data.T)), sr


torchaudio = _DKTorchaudio()
# --- fine correzione Dusty Keys
'''


def patch_aria() -> bool:
    """Applica (una volta sola) la correzione della lettura audio ad Aria-AMT.
    Ritorna True se il file è corretto, False se Aria non è presente."""
    data_py = ARIA_SRC / "amt" / "data.py"
    if not data_py.exists():
        return False
    text = data_py.read_text(encoding="utf-8")
    if ARIA_PATCH_MARK not in text:
        data_py.write_text(text.rstrip("\n") + "\n" + ARIA_PATCH, encoding="utf-8")
    return True


# ---------------------------------------------------------------- comandi di trascrizione

def aria_command(wav: Path, out_dir: Path) -> list[str]:
    return [str(venv_bin(ARIA_DIR, "aria-amt")), "transcribe", "medium-double", str(ARIA_CKPT),
            "-load_path", str(wav), "-save_dir", str(out_dir), "-bs", "1"]


def roformer_command(wav: Path, out_dir: Path) -> list[str]:
    """Separazione voce/strumentale con BS-RoFormer: scrive solo la traccia senza voce."""
    return [str(venv_bin(ROFORMER_DIR, "audio-separator")), str(wav),
            "--model_filename", ROFORMER_MODEL, "--model_file_dir", str(ROFORMER_MODELS),
            "--output_dir", str(out_dir), "--output_format", "WAV",
            "--single_stem", "Instrumental", "--log_level", "warning"]


# ---------------------------------------------------------------- utilità di installazione

def _say(msg: str) -> None:
    print(f"\n==> {msg}", flush=True)


def _run(cmd: list[str], env: dict | None = None) -> None:
    print("   $ " + " ".join(cmd), flush=True)
    r = subprocess.run(cmd, env=env)
    if r.returncode != 0:
        raise EngineError(f"command failed (code {r.returncode}), see the errors above")


def _pip_main(*pkgs: str) -> None:
    """Installa nell'ambiente principale (quello che esegue questo script), entro i limiti di
    constraints.txt: senza, un motore può aggiornare una libreria e romperne un altro."""
    _run([sys.executable, "-m", "pip", "install", "--upgrade", "-c", str(ROOT / "constraints.txt"), *pkgs])


def _import_test(code: str, label: str) -> None:
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["unknown error"]
        raise EngineError(f"{label} is installed but does not load: {tail[0]}")


def _uv() -> list[str]:
    try:
        subprocess.run([sys.executable, "-m", "uv", "--version"], check=True, capture_output=True)
    except Exception:
        _say("Installing uv (Python environment manager)")
        _run([sys.executable, "-m", "pip", "install", "--upgrade", "uv"])
    return [sys.executable, "-m", "uv"]


def _make_venv(engine_dir: Path, py: str) -> Path:
    py_exe = venv_bin(engine_dir, "python")
    if py_exe.exists():
        return py_exe
    _say(f"Creating the Python {py} environment in {engine_dir / '.venv'}")
    engine_dir.mkdir(parents=True, exist_ok=True)
    _run(_uv() + ["venv", "--python", py, str(engine_dir / ".venv")])
    return py_exe


def _pip_env(py_exe: Path, *pkgs: str, backend: str = "auto",
             overrides: Path | None = None) -> None:
    base = _uv() + ["pip", "install", "--python", str(py_exe)]
    if overrides:   # versioni imposte anche se il pacchetto ne dichiara altre
        base += ["--overrides", str(overrides)]
    try:  # --torch-backend sceglie le build di PyTorch adatte al driver CUDA presente
        _run(base + ["--torch-backend", backend, *pkgs])
    except EngineError:
        _say("Retrying without automatic PyTorch backend selection")
        _run(base + list(pkgs))


def _download(url: str, dest: Path, label: str, min_size: float) -> None:
    if dest.exists() and dest.stat().st_size >= min_size:
        print(f"   {label}: already there", flush=True)
        return
    _say(f"Downloading {label}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r   {done >> 20}/{total >> 20} MB", end="", flush=True)
        print()
    except Exception as e:
        part.unlink(missing_ok=True)
        raise EngineError(f"download failed: {e}")
    if part.stat().st_size < min_size:
        part.unlink(missing_ok=True)
        raise EngineError("incomplete download, try again")
    part.replace(dest)


def gpu_compute_capability() -> tuple[int, int] | None:
    """Generazione della GPU NVIDIA (es. (12, 0) per le RTX serie 50), None se non c'è."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=15)
        major, minor = r.stdout.strip().splitlines()[0].strip().split(".")
        return int(major), int(minor)
    except Exception:
        return None


def _cuda_kernel_check(py_exe: Path) -> str | None:
    """Esegue un piccolo calcolo sulla GPU nell'ambiente indicato.
    Ritorna None se funziona, altrimenti il messaggio d'errore."""
    code = ("import torch\n"
            "assert torch.cuda.is_available(), 'CUDA GPU not available'\n"
            "x = torch.ones(64, device='cuda')\n"
            "y = torch.nn.functional.pad(x[None, None], (1, 1))\n"
            "print(float((y * 2).sum()))\n")
    r = subprocess.run([str(py_exe), "-c", code], capture_output=True, text=True, timeout=180)
    if r.returncode == 0:
        return None
    lines = [l for l in (r.stderr or r.stdout).strip().splitlines()
             if l.strip() and not l.startswith((" ", "Traceback"))]
    return lines[-1] if lines else "unknown error"


def _need_git(label: str) -> None:
    if not shutil.which("git"):
        raise EngineError(f"git is needed to download {label} (e.g. sudo apt install git, brew install git, winget install Git.Git)")


# ---------------------------------------------------------------- installatori

def install_bytedance() -> None:
    _say("Installing ByteDance")
    _pip_main("torch", "piano_transcription_inference>=0.0.6", "audioread>=3.1", "librosa>=0.10")
    _import_test("import piano_transcription_inference", "ByteDance")
    _download("https://zenodo.org/record/4034264/files/"
              "CRNN_note_F1%3D0.9677_pedal_F1%3D0.9186.pth?download=1",
              BYTEDANCE_CKPT, "ByteDance weights (~165 MB)", 1.6e8)


def install_transkun() -> None:
    _say("Installing Transkun")
    pkgs = ["torch", "transkun>=2.0", "setuptools<81"]  # transkun usa pkg_resources
    if sys.version_info >= (3, 13):
        pkgs.append("audioop-lts")
    _pip_main(*pkgs)
    _import_test("import pkg_resources, transkun.transcribe, transkun.ModelTransformer", "Transkun")


def install_demucs() -> None:
    _say("Installing Demucs")
    _pip_main("torch", "torchaudio", "demucs>=4.0.1", "soundfile")
    # le versioni recenti di torchaudio (non quella dei Mac Intel) salvano i file tramite torchcodec
    try:
        if not INTEL_MAC:
            _pip_main("torchcodec")
    except EngineError:
        print("   torchcodec can't be installed here: if Demucs fails to save its files, "
              "please open an issue.", flush=True)
    _import_test("import demucs.separate", "Demucs")
    print("   The Demucs weights (~80 MB) are downloaded on first use.", flush=True)


def install_aria() -> None:
    _need_git("Aria-AMT")
    if not (ARIA_SRC / "pyproject.toml").exists():
        _say("Downloading the Aria-AMT code")
        shutil.rmtree(ARIA_SRC, ignore_errors=True)
        ARIA_DIR.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", "--depth", "1", ARIA_REPO, str(ARIA_SRC)])
    patch_aria()
    py = _make_venv(ARIA_DIR, ARIA_PY)
    cap = gpu_compute_capability()
    if cap and cap[0] >= 12:
        # Aria-AMT dichiara torch 2.5, che non ha il codice per le GPU Blackwell (RTX serie 50):
        # "no kernel image is available". Il suo limite su torchaudio riguardava la lettura via
        # FFmpeg, già sostituita da patch_aria(), quindi si può usare torch 2.8 con CUDA 12.8.
        _say(f"New-generation GPU (compute capability {cap[0]}.{cap[1]}): "
             f"installing Aria-AMT with PyTorch {ARIA_TORCH_NEW} (a few minutes)")
        overrides = ARIA_DIR / "overrides.txt"
        overrides.write_text(f"torch=={ARIA_TORCH_NEW}.*\ntorchaudio=={ARIA_TORCH_NEW}.*\n")
        _pip_env(py, "-e", str(ARIA_SRC), "soundfile", "numpy", backend="cu128", overrides=overrides)
    else:
        _say("Installing Aria-AMT and its dependencies (torch 2.5, a few minutes)")
        _pip_env(py, "-e", str(ARIA_SRC), "soundfile", "numpy")
    _download(ARIA_CKPT_URL, ARIA_CKPT, "Aria-AMT weights", 5e7)
    _say("Testing the GPU in the Aria-AMT environment")
    err = _cuda_kernel_check(py)
    if err:
        raise EngineError("Aria-AMT is installed but can't use the GPU: " + err)
    print("   the GPU works", flush=True)


def install_roformer() -> None:
    if INTEL_MAC:
        raise EngineError("RoFormer is not available for Intel Macs: use Demucs instead")
    py = _make_venv(ROFORMER_DIR, ROFORMER_PY)
    cap = gpu_compute_capability()
    extra = "gpu" if cap else "cpu"
    _say("Installing the RoFormer separator (audio-separator, a few minutes)")
    # GPU Blackwell (RTX serie 50): servono le build di PyTorch con CUDA 12.8
    # audioread: usato da audio-separator ma non dichiarato fra le sue dipendenze (senza, il
    # comando si ferma subito con "No module named 'audioread'": verificato con la 0.47)
    _pip_env(py, f"audio-separator[{extra}]", "audioread",
             backend="cu128" if cap and cap[0] >= 12 else "auto")
    exe = venv_bin(ROFORMER_DIR, "audio-separator")
    if not exe.exists():
        raise EngineError("audio-separator is installed but its command can't be found")
    _say("Downloading the BS-RoFormer vocal model (~640 MB)")
    ROFORMER_MODELS.mkdir(parents=True, exist_ok=True)
    _run([str(exe), "--download_model_only", "--model_filename", ROFORMER_MODEL,
          "--model_file_dir", str(ROFORMER_MODELS)])
    if not (ROFORMER_MODELS / ROFORMER_MODEL).exists():
        raise EngineError("the BS-RoFormer model was not downloaded, try again")
    if cap:
        _say("Testing the GPU in the RoFormer environment")
        err = _cuda_kernel_check(py)
        if err:
            print(f"   the GPU doesn't work here ({err}): RoFormer will use the CPU, which is much slower.",
                  flush=True)
        else:
            print("   the GPU works", flush=True)
    else:
        print("   No NVIDIA GPU: RoFormer will use the CPU (a few minutes per song).", flush=True)


INSTALLERS = {
    "bytedance": install_bytedance,
    "transkun": install_transkun,
    "demucs": install_demucs,
    "aria": install_aria,
    "roformer": install_roformer,
}


def install(names: list[str]) -> dict[str, str | None]:
    """Installa i motori indicati uno alla volta. Un errore non ferma gli altri.
    Ritorna {nome: None se riuscito, altrimenti il messaggio d'errore}."""
    results: dict[str, str | None] = {}
    for n in [n for n in ORDER if n in names]:
        try:
            INSTALLERS[n]()
            results[n] = None
        except EngineError as e:
            results[n] = str(e)
        except KeyboardInterrupt:
            results[n] = "interrupted"
            break
    print("\n" + "─" * 60)
    for n, err in results.items():
        mark = "✔" if err is None else "✗"
        print(f" {mark} {INFO[n][0]:<11} {'installed' if err is None else err}")
    print("─" * 60, flush=True)
    return results


# ---------------------------------------------------------------- menu

LABEL = {"ok": "✔ installed", "incompleto": "◐ incomplete", "assente": "· not installed"}


def _print_table(selected: set[str]) -> None:
    print(f"\n  Dusty Keys v{app_version()} · {__copyright__}")
    print("  transcription engines\n")
    print(f"  {'':3}{'#':<3}{'Engine':<12}{'Status':<18}Notes")
    for i, n in enumerate(ORDER, 1):
        box = "[x]" if n in selected else "[ ]"
        name, what, size = INFO[n]
        print(f"  {box} {i:<2}{name:<12}{LABEL[state(n)]:<18}{what}" + (f" · {size}" if size else ""))
    print()


def menu() -> int:
    """Mostra lo stato, fa scegliere i motori da installare, li installa.
    Ritorna 0 per avviare l'app, 2 se l'utente vuole uscire."""
    if not sys.stdin.isatty():
        _print_table(set())
        return 0
    any_ready = any(ready(n) for n in ORDER if n not in SEPARATORS)
    selected: set[str] = set() if any_ready else {"bytedance"}
    while True:
        _print_table(selected)
        if not any_ready:
            print("  No transcription engine installed yet: ByteDance is preselected.")
        print("  Type the numbers to select or deselect (e.g. 2 4) and press Enter.\n"
              "  Selecting an engine that is already installed reinstalls or repairs it.\n"
              "  Enter on its own: " + ("installs the selected engines and starts the app"
                                        if selected else "starts the app")
              + " · q: quit")
        try:
            ans = input("  > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 2
        if ans in ("q", "quit"):
            return 2
        if not ans:
            break
        for tok in ans.replace(",", " ").split():
            if tok.isdigit() and 1 <= int(tok) <= len(ORDER):
                n = ORDER[int(tok) - 1]
                selected.symmetric_difference_update({n})
            else:
                print(f"  '{tok}' is not a number from 1 to {len(ORDER)}")

    if not selected:
        return 0

    results = install(sorted(selected, key=ORDER.index))
    if any(err for err in results.values()):
        print("  Some engines could not be installed: you can use the others and try again "
              "next time you start the app.")
        try:
            input("  Press Enter to start the app (Ctrl+C to quit) > ")
        except (EOFError, KeyboardInterrupt):
            return 2
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Dusty Keys transcription engines.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("menu")
    sub.add_parser("status")
    ins = sub.add_parser("install")
    ins.add_argument("engines", nargs="+", choices=ORDER + ["all"])
    a = ap.parse_args()

    if a.cmd == "menu":
        sys.exit(menu())
    if a.cmd == "status":
        _print_table(set())
        return
    names = ORDER if "all" in a.engines else a.engines
    results = install(names)
    sys.exit(1 if any(results.values()) else 0)


if __name__ == "__main__":
    main()
