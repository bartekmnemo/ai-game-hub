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


def recommend_stt(hw: dict) -> HfModel:
    # Whisper na GPU, gdy obok modelu językowego zostaje miejsce w VRAM; inaczej szybki Parakeet na CPU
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
