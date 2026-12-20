"""Kreator modeli: rozpoznaje sprzęt, podpowiada modele i pobiera tylko te, których naprawdę brakuje.

Zasady (patrz HANDOFF / pamięć projektu):
- model, który już jest na dysku albo w Ollamie, jest używany na miejscu - nigdy nie pobieramy go drugi raz,
- pobieramy wyłącznie z oficjalnych źródeł bibliotek Huba (Hugging Face: repozytoria, z których korzystają
  supertonic, onnx-asr i faster-whisper; Ollama: oficjalny rejestr) do ich JEDNEGO wspólnego miejsca
  (pamięć podręczna Hugging Face i folder modeli Ollamy), żeby inne programy też z nich korzystały,
- nic nie jest wysyłane do chmury: to tylko pobieranie plików modeli.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import psutil

log = logging.getLogger("hub.modelsetup")
GB = 1_000_000_000


# ---------------------------------------------------------------- sprzęt
def hardware() -> dict[str, Any]:
    hw: dict[str, Any] = {"gpu": None, "vram_gb": 0.0, "nvidia": False,
                          "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
                          "cpu_threads": psutil.cpu_count(logical=True) or 0}
    try:
        import pynvml

        pynvml.nvmlInit()
        h = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(h)
        hw.update(gpu=name if isinstance(name, str) else name.decode(), nvidia=True,
                  vram_gb=round(pynvml.nvmlDeviceGetMemoryInfo(h).total / 2**30, 1))
        drv = pynvml.nvmlSystemGetDriverVersion()
        hw["driver"] = drv if isinstance(drv, str) else drv.decode()
    except Exception:
        hw["gpu"] = _other_gpu_name()
    return hw


def _other_gpu_name() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join '|'"],
                           capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        names = [n for n in (r.stdout or "").strip().split("|") if n and "Basic" not in n]
        return names[0] if names else None
    except Exception:
        return None


# ---------------------------------------------------------------- katalog modeli
@dataclass(frozen=True)
class HfModel:
    key: str            # klucz z discovery (whisper / parakeet / silero_vad / supertonic)
    repo: str
    size_gb: float
    label: str
    revision: Optional[str] = None
    allow: Optional[tuple[str, ...]] = None


SUPERTONIC = HfModel("supertonic", "Supertone/supertonic-3", 0.40, "Supertonic 3 - głosy postaci (CPU)",
                     revision="724fb5abbf5502583fb520898d45929e62f02c0b")   # wersja przypięta w pakiecie supertonic 1.3
WHISPER_TURBO = HfModel("whisper", "mobiuslabsgmbh/faster-whisper-large-v3-turbo", 1.62,
                        "Whisper large-v3-turbo - rozpoznawanie mowy (karta graficzna)")
PARAKEET = HfModel("parakeet", "istupakov/parakeet-tdt-0.6b-v3-onnx", 0.67, "Parakeet TDT 0.6B v3 - rozpoznawanie mowy (CPU)",
                   allow=("encoder-model.int8.onnx", "decoder_joint-model.int8.onnx", "nemo128.onnx", "vocab.txt", "config.json"))
SILERO = HfModel("silero_vad", "istupakov/silero-vad-onnx", 0.01, "Silero VAD - wykrywanie mowy")

# (minimalny VRAM NVIDIA w GB, model Ollamy, rozmiar GB, opis)
LLM_TIERS: list[tuple[float, str, float, str]] = [
    (24, "gemma4:26b", 18.7, "Gemma 4 26B - najlepsze rozmowy, dla kart z 24 GB VRAM"),
    (12, "gemma4:12b-it-qat", 7.2, "Gemma 4 12B (QAT) - świetne rozmowy, karta 12-16 GB VRAM"),
    (8, "gemma4:e4b-it-qat", 6.2, "Gemma 4 E4B (QAT) - dobre rozmowy, karta 8-11 GB VRAM"),
    (6, "gemma4:e2b", 4.6, "Gemma 4 E2B - lżejszy, karta 6-7 GB VRAM"),
]
LLM_CPU = ("gemma4:e2b", 4.6, "Gemma 4 E2B na procesorze - działa wolniej, ale działa")
LLM_TINY = ("gemma3:1b", 0.8, "Gemma 3 1B - bardzo lekki, dla słabszych komputerów")


def recommend_llm(hw: dict) -> tuple[str, float, str]:
    if hw.get("nvidia"):
        for min_vram, name, size, why in LLM_TIERS:
            if hw["vram_gb"] >= min_vram - 0.5:   # karty „16 GB” raportują ~15.9
                return name, size, why
    return LLM_CPU if hw.get("ram_gb", 0) >= 15 else LLM_TINY


# ---------------------------------------------------------------- Muse (llama.cpp)
@dataclass(frozen=True)
class GgufModel:
    repo: str
    revision: str
    file: str
    size_bytes: int
    sha256: str
    label: str

    @property
    def size_gb(self) -> float:
        return round(self.size_bytes / GB, 2)


# Bajt w bajt ten sam plik, na którym Hub był testowany (UD-IQ3_M: ~12,7 GB VRAM z kontekstem 32k, obok Whisper turbo).
MUSE = GgufModel("unsloth/Muse-Glimmer-1.5-30B-GGUF", "ed6648bec6218743a833b54606b4ab8a6fce0d87",
                 "Muse-Glimmer-1.5-30B-UD-IQ3_M.gguf", 13_354_025_248,
                 "35f3b01dde6e168d973ce8af4b6a7495acd92c4d05eb116af53f991168e71595",
                 "Muse Glimmer 1.5 30B - najlepsze rozmowy i polszczyzna, karta 16 GB VRAM")
# Projektor wizji (opcja "NPC widzą obraz z gry"): ten sam repozytorium i rewizja co Muse, wariant Q4_K_M.
MUSE_VISION = GgufModel(MUSE.repo, MUSE.revision, "mmproj-Muse-Glimmer-1.5-30B-Q4_K_M.gguf", 1_664_293_824,
                        "117d56155de6e58119cc05d29ec1a7a9870c27430ec519648c3323bd3179a629",
                        "Wizja Muse - postacie widzą obraz z gry (działa na procesorze, bez dodatkowego VRAM)")
MUSE_MIN_VRAM = 15.5   # karty „16 GB” raportują ~15,9

# Oficjalne wydanie llama.cpp (github.com/ggml-org/llama.cpp), przypięte do kompilacji, na której Hub był testowany.
# CUDA 13 wymaga sterownika NVIDIA 580+; starsze sterowniki dostają kompilację CUDA 12.4.
LLAMA_CPP_TAG = "b13536"
LLAMA_CPP_ASSETS: dict[str, list[tuple[str, int, str]]] = {
    "13.5": [(f"llama-{LLAMA_CPP_TAG}-bin-win-cuda-13.5-x64.zip", 240_446_498,
              "ca8ef8b1fa3219835fbe7d94f0bfec7906c18e67a2330f13276033df319903fc"),
             ("cudart-llama-bin-win-cuda-13.5-x64.zip", 426_314_199,
              "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba")],
    "12.4": [(f"llama-{LLAMA_CPP_TAG}-bin-win-cuda-12.4-x64.zip", 408_251_502,
              "fdc80ec7fad1f803d6dafcf698fbf533edfc87b2d30b3460c4212572868dc2d7"),
             ("cudart-llama-bin-win-cuda-12.4-x64.zip", 391_443_627,
              "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6")],
}


def muse_fits(hw: dict) -> bool:
    return bool(hw.get("nvidia")) and hw.get("vram_gb", 0) >= MUSE_MIN_VRAM


def cuda_flavor(hw: dict) -> str:
    try:
        return "13.5" if int(str(hw.get("driver") or "0").split(".")[0]) >= 580 else "12.4"
    except ValueError:
        return "12.4"


def llama_cpp_size(hw: dict) -> int:
    return sum(sz for _n, sz, _h in LLAMA_CPP_ASSETS[cuda_flavor(hw)])


def llama_cpp_dir() -> Path:
    """Własna kopia llama.cpp Huba (pobierana kreatorem): <folder Huba>/tools/llama.cpp-<tag>."""
    from .config import home_dir

    return home_dir() / "tools" / f"llama.cpp-{LLAMA_CPP_TAG}"


def recommend_stt(hw: dict, llm_backend: str = "ollama") -> HfModel:
    # Muse w llama-server zajmuje ~12,7 GB VRAM: na karcie 16 GB obok mieści się Whisper turbo (0,3-0,5 s na zdanie).
    # Przy mniejszym modelu z Ollamy: Whisper turbo na GPU, gdy obok zostaje miejsce w VRAM; inaczej Parakeet na CPU.
    if llm_backend == "llamacpp":
        return WHISPER_TURBO if hw.get("nvidia") and hw.get("vram_gb", 0) >= 15.5 else PARAKEET
    return WHISPER_TURBO if hw.get("nvidia") and hw.get("vram_gb", 0) >= 11.5 else PARAKEET


def llm_choices(hw: dict) -> list[dict]:
    out = []
    for _min, name, size, why in LLM_TIERS + [(0, *LLM_CPU), (0, *LLM_TINY)]:
        if not any(o["name"] == name for o in out):
            out.append({"name": name, "size_gb": size, "label": why,
                        "fits": (not hw.get("nvidia") and _min == 0) or hw.get("vram_gb", 0) >= _min - 0.5})
    return out


# ---------------------------------------------------------------- miejsca i dysk
def hf_cache_dir() -> Path:
    from huggingface_hub import constants

    return Path(constants.HF_HUB_CACHE)


def ollama_models_dir() -> Path:
    env = os.environ.get("OLLAMA_MODELS")
    return Path(env) if env else Path.home() / ".ollama" / "models"


def free_gb(p: Path) -> Optional[float]:
    q = p
    while not q.exists() and q.parent != q:
        q = q.parent
    try:
        return round(shutil.disk_usage(q).free / GB, 1)
    except OSError:
        return None


# ---------------------------------------------------------------- zadania pobierania
@dataclass
class Job:
    component: str
    label: str
    total_bytes: int = 0
    done_bytes: int = 0
    status: str = "running"        # running | done | error
    message: str = ""
    started_at: float = field(default_factory=time.time)

    def public(self) -> dict:
        pct = round(100 * self.done_bytes / self.total_bytes, 1) if self.total_bytes else None
        return {"component": self.component, "label": self.label, "status": self.status, "message": self.message,
                "done_bytes": self.done_bytes, "total_bytes": self.total_bytes, "percent": pct}


class ModelSetup:
    """Pobieranie w wątkach w tle; Hub odpytuje `jobs` co sekundę."""

    def __init__(self, ollama_url: str) -> None:
        self.ollama_url = ollama_url.rstrip("/")
        self.jobs: dict[str, Job] = {}
        self.ollama_proc = None     # Ollama uruchomiona przez kreator (zatrzymywana razem z Hubem)
        self._lock = threading.Lock()

    def busy(self, component: str) -> bool:
        j = self.jobs.get(component)
        return bool(j and j.status == "running")

    def _start(self, component: str, label: str, target: Callable[[Job], None],
               on_done: Optional[Callable[[], None]]) -> bool:
        with self._lock:
            if self.busy(component):
                return False
            job = self.jobs[component] = Job(component, label)

        def run() -> None:
            try:
                target(job)
                job.status, job.done_bytes = "done", max(job.done_bytes, job.total_bytes)
                job.message = job.message or "Gotowe."
                log.info("Pobrano: %s", label)
                if on_done:
                    on_done()
            except Exception as e:
                job.status, job.message = "error", _friendly(e)
                log.warning("Pobieranie %s nie powiodło się: %s", label, e)

        threading.Thread(target=run, name=f"download-{component}", daemon=True).start()
        return True

    # -- Hugging Face
    def download_hf(self, component: str, m: HfModel, on_done: Optional[Callable[[], None]] = None) -> bool:
        def target(job: Job) -> None:
            os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            from huggingface_hub import snapshot_download

            job.total_bytes = int(m.size_gb * GB)
            folder = hf_cache_dir() / ("models--" + m.repo.replace("/", "--"))
            base = _dir_size(folder)
            stop = threading.Event()

            def poll() -> None:
                while not stop.wait(1.0):
                    job.done_bytes = min(max(_dir_size(folder) - base, 0), job.total_bytes)

            t = threading.Thread(target=poll, daemon=True)
            t.start()
            job.message = "Pobieram z Hugging Face…"
            try:
                snapshot_download(m.repo, revision=m.revision,
                                  allow_patterns=list(m.allow) if m.allow else None)
            finally:
                stop.set()
            job.message = "Pobrano do wspólnego folderu modeli Hugging Face."

        return self._start(component, m.label, target, on_done)

    # -- Muse: llama-server (GitHub, suma SHA-256) i plik modelu (Hugging Face, suma SHA-256)
    def download_muse(self, hw: dict, need_server: bool, need_model: bool,
                      on_done: Optional[Callable[[], None]] = None) -> bool:
        def target(job: Job) -> None:
            assets = LLAMA_CPP_ASSETS[cuda_flavor(hw)] if need_server else []
            job.total_bytes = sum(sz for _n, sz, _h in assets) + (MUSE.size_bytes if need_model else 0)
            done = 0
            if assets:
                done = _install_llama_cpp(job, assets)
            if need_model:
                _download_gguf(job, done)
            job.message = "Muse gotowa. Uruchamiam model…"

        return self._start("muse", "Muse Glimmer 1.5 30B", target, on_done)

    def download_vision(self, on_done: Optional[Callable[[], None]] = None) -> bool:
        def target(job: Job) -> None:
            job.total_bytes = MUSE_VISION.size_bytes
            _download_gguf(job, 0, MUSE_VISION, "wizję Muse (ok. 1,7 GB)")
            job.message = "Wizja pobrana. Uruchamiam model ponownie…"

        return self._start("vision", "Wizja Muse", target, on_done)

    # -- Ollama
    def pull_ollama(self, name: str, size_gb: float, on_done: Optional[Callable[[], None]] = None) -> bool:
        def target(job: Job) -> None:
            job.total_bytes = int(size_gb * GB)
            layers: dict[str, tuple[int, int]] = {}
            with httpx.stream("POST", f"{self.ollama_url}/api/pull", json={"model": name, "stream": True},
                              timeout=httpx.Timeout(60.0, read=600.0)) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line:
                        continue
                    ev = json.loads(line)
                    if ev.get("error"):
                        raise RuntimeError(ev["error"])
                    if ev.get("digest") and ev.get("total"):
                        layers[ev["digest"]] = (int(ev.get("completed") or 0), int(ev["total"]))
                        job.total_bytes = max(job.total_bytes, sum(t for _c, t in layers.values()))
                        job.done_bytes = sum(c for c, _t in layers.values())
                    if ev.get("status"):
                        job.message = _ollama_status(ev["status"])
            job.message = "Model jest w Ollamie."

        return self._start("llm", f"Model językowy {name}", target, on_done)

    # -- Ollama: instalacja programu
    def install_ollama(self, on_done: Optional[Callable[[], None]] = None) -> bool:
        def target(job: Job) -> None:
            winget = shutil.which("winget")
            if not winget:
                raise RuntimeError("Brak winget - pobierz Ollamę ze strony ollama.com/download.")
            job.message = "Instaluję Ollamę (oficjalny instalator przez winget)…"
            r = subprocess.run([winget, "install", "-e", "--id", "Ollama.Ollama", "--silent",
                                "--accept-package-agreements", "--accept-source-agreements"],
                               capture_output=True, text=True, timeout=1800, creationflags=subprocess.CREATE_NO_WINDOW)
            if r.returncode != 0:
                tail = (r.stdout or r.stderr or "").strip().splitlines()[-1:] or [""]
                raise RuntimeError(f"Instalacja Ollamy nie powiodła się ({tail[0][:160]}).")
            job.message = "Ollama zainstalowana."

        return self._start("ollama", "Ollama", target, on_done)

    def public_jobs(self) -> dict[str, dict]:
        return {k: j.public() for k, j in self.jobs.items()}


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(8 * 1_048_576)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _install_llama_cpp(job: Job, assets: list[tuple[str, int, str]]) -> int:
    """Pobiera paczki llama.cpp z GitHuba, sprawdza SHA-256 i rozpakowuje do llama_cpp_dir(). Zwraca pobrane bajty."""
    import zipfile

    dest = llama_cpp_dir()
    work = dest.parent / f"_pobieranie-{LLAMA_CPP_TAG}"
    shutil.rmtree(work, ignore_errors=True)
    (work / "zip").mkdir(parents=True)
    out = work / "llama.cpp"
    out.mkdir()
    base = job.done_bytes
    for name, size, sha in assets:
        url = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_CPP_TAG}/{name}"
        zp = work / "zip" / name
        job.message = f"Pobieram llama.cpp ({name})…"
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(30.0, read=120.0)) as r:
            r.raise_for_status()
            with open(zp, "wb") as f:
                for chunk in r.iter_bytes(1_048_576):
                    f.write(chunk)
                    job.done_bytes += len(chunk)
        job.message = "Sprawdzam sumę kontrolną llama.cpp…"
        if zp.stat().st_size != size or _sha256(zp) != sha:
            raise RuntimeError(f"Plik {name} jest uszkodzony (suma kontrolna się nie zgadza). Spróbuj ponownie.")
        with zipfile.ZipFile(zp) as z:
            root = out.resolve()
            for m in z.infolist():
                target = (out / m.filename).resolve()
                if root not in target.parents and target != root:   # ochrona przed ../ w archiwum
                    raise RuntimeError(f"Niebezpieczna ścieżka w archiwum {name}: {m.filename}")
            z.extractall(out)
        zp.unlink()
    exe = next(out.rglob("llama-server.exe"), None)
    if exe is None:
        raise RuntimeError("W paczce llama.cpp nie ma llama-server.exe.")
    if exe.parent != out:   # paczka z podfolderem: przenieś zawartość wyżej, obok bibliotek CUDA
        for f in list(exe.parent.iterdir()):
            shutil.move(str(f), out / f.name)
    shutil.rmtree(dest, ignore_errors=True)
    out.rename(dest)
    shutil.rmtree(work, ignore_errors=True)
    log.info("Zainstalowano llama.cpp %s w %s", LLAMA_CPP_TAG, dest)
    return job.done_bytes - base


def hf_snapshot_file(m: GgufModel) -> Path:
    """Gdzie hf_hub_download kładzie plik (pamięć Hugging Face, przypięta rewizja)."""
    return hf_cache_dir() / ("models--" + m.repo.replace("/", "--")) / "snapshots" / m.revision / m.file


def _download_gguf(job: Job, already: int, model: Optional[GgufModel] = None, what: str = "Muse z Hugging Face (ok. 13 GB - to potrwa)") -> None:
    model = model or MUSE
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    from huggingface_hub import hf_hub_download

    folder = hf_cache_dir() / ("models--" + model.repo.replace("/", "--"))
    base = _dir_size(folder)
    stop = threading.Event()

    def poll() -> None:
        while not stop.wait(1.0):
            job.done_bytes = already + min(max(_dir_size(folder) - base, 0), model.size_bytes)

    t = threading.Thread(target=poll, daemon=True)
    t.start()
    job.message = f"Pobieram {what}…"
    try:
        path = Path(hf_hub_download(model.repo, model.file, revision=model.revision))
    finally:
        stop.set()
    job.done_bytes = already + model.size_bytes
    job.message = "Sprawdzam sumę kontrolną pliku…"
    if path.stat().st_size != model.size_bytes or _sha256(path) != model.sha256:
        try:   # usuń uszkodzony plik (i jego blob w pamięci Hugging Face), żeby ponowna próba pobrała go od nowa
            real = path.resolve()
            path.unlink(missing_ok=True)
            if real != path:
                real.unlink(missing_ok=True)
        except OSError as e:
            log.warning("Nie udało się usunąć uszkodzonego pliku %s: %s", path, e)
        raise RuntimeError("Pobrany plik modelu jest uszkodzony (suma kontrolna się nie zgadza). Spróbuj ponownie.")


def _dir_size(p: Path) -> int:
    tot = 0
    if not p.exists():
        return 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                fp = os.path.join(root, f)
                if not os.path.islink(fp):
                    tot += os.path.getsize(fp)
            except OSError:
                pass
    return tot


def _ollama_status(s: str) -> str:
    s = s.lower()
    if s.startswith("pulling manifest"):
        return "Łączę się z rejestrem Ollamy…"
    if s.startswith("pulling"):
        return "Pobieram model…"
    if "verifying" in s:
        return "Sprawdzam pobrane pliki…"
    if "writing" in s:
        return "Zapisuję model…"
    if s == "success":
        return "Gotowe."
    return s


def _friendly(e: Exception) -> str:
    t = str(e) or type(e).__name__
    low = t.lower()
    if "connect" in low or "getaddrinfo" in low or "network" in low or "timed out" in low:
        return "Brak połączenia z internetem albo serwer nie odpowiada. Spróbuj ponownie."
    if "no space" in low or "disk" in low:
        return "Za mało miejsca na dysku."
    return t[:300]
