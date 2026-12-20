"""Uruchamianie i zatrzymywanie llama-server (llama.cpp) z modelem GGUF czytanym na miejscu.

Hub startuje własny llama-server tylko wtedy, gdy pod `llm.llamacpp_url` nic nie działa. Jeśli pod tym adresem
już działa llama-server z tym samym modelem (np. uruchomiony ręcznie), Hub go używa i niczego nie zatrzymuje.
Na Windows proces trafia do obiektu Job: gdy Hub się zamknie albo padnie, system zamyka też llama-server,
więc model nie zostaje w VRAM.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import httpx

from .config import LlmCfg, home_dir

log = logging.getLogger("hub.llamacpp")


class LlamaServerError(RuntimeError):
    def __init__(self, msg: str, kind: str = "failed") -> None:
        super().__init__(msg)
        self.kind = kind   # failed (nie wystartował) | missing (brak pliku modelu albo llama-server.exe)


def find_mmproj(model_dir: Optional[Path], pattern: str) -> Optional[Path]:
    """Projektor wizji obok pliku modelu; przy kilku wariantach najmniejszy (Q4_K_M działa jak BF16, a jest 2x mniejszy)."""
    if not model_dir or not model_dir.is_dir():
        return None
    files = [f for f in model_dir.glob(pattern) if f.is_file()]
    return min(files, key=lambda f: f.stat().st_size) if files else None


def server_args(cfg: LlmCfg, model_file: Path, mmproj: Optional[Path] = None) -> list[str]:
    u = urlparse(cfg.llamacpp_url)
    # wizja: projektor na procesorze (--no-mmproj-offload) - obok Muse i Whispera turbo na karcie 16 GB nie ma już miejsca
    vision = ["--mmproj", str(mmproj), "--no-mmproj-offload"] if mmproj else ["--no-mmproj"]
    args = [
        "-m", str(model_file), "--alias", cfg.gguf_alias, *vision,
        "-ngl", "99", "-fa", "on", "-np", "1",
        "-c", str(cfg.num_ctx), "-ctk", cfg.kv_cache_type, "-ctv", cfg.kv_cache_type,
        "--temp", str(cfg.temperature), "--top-p", str(cfg.top_p), "--top-k", str(cfg.top_k),
        "--jinja", "--host", u.hostname or "127.0.0.1", "--port", str(u.port or 8090),
    ]
    return args + list(cfg.llamacpp_args)


async def _has_vision(url: str) -> bool:
    try:
        async with httpx.AsyncClient(base_url=url, timeout=3.0) as c:
            return bool(((await c.get("/props")).json().get("modalities") or {}).get("vision"))
    except Exception:   # noqa: BLE001 - starsze llama-server bez /props: brak wizji
        return False


async def probe(url: str, timeout_s: float = 1.5) -> Optional[dict]:
    """Stan serwera pod adresem: None = nic nie odpowiada; inaczej {'status': 'ok'|'loading'|..., 'models': [...]}."""
    try:
        async with httpx.AsyncClient(base_url=url, timeout=timeout_s) as c:
            r = await c.get("/health")
            status = "ok" if r.status_code == 200 else ("loading" if r.status_code == 503 else f"http {r.status_code}")
            models: list[str] = []
            if r.status_code == 200:
                try:
                    data = (await c.get("/v1/models")).json().get("data") or []
                    models = [str(m.get("id", "")) for m in data]
                except Exception:   # noqa: BLE001 - lista modeli jest tylko pomocnicza
                    pass
            return {"status": status, "models": models}
    except httpx.HTTPError:
        return None


class _JobObject:
    """Windows: dzieci przypięte do obiektu Job giną razem z Hubem (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)."""

    def __init__(self) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                             "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

            class EXTENDED(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            k32.CreateJobObjectW.restype = wintypes.HANDLE
            h = k32.CreateJobObjectW(None, None)
            if not h:
                return
            info = EXTENDED()
            info.BasicLimitInformation.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(wintypes.HANDLE(h), 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(wintypes.HANDLE(h))
                return
            self.handle, self._k32, self._wt = h, k32, wintypes
        except Exception:   # noqa: BLE001 - bez Joba też działa, tylko bez sprzątania po awarii
            log.debug("Obiekt Job niedostępny", exc_info=True)

    def assign(self, proc: subprocess.Popen) -> None:
        if not self.handle:
            return
        try:
            ok = self._k32.AssignProcessToJobObject(self._wt.HANDLE(self.handle), self._wt.HANDLE(int(proc._handle)))  # type: ignore[attr-defined]
            if not ok:
                log.debug("AssignProcessToJobObject nie powiodło się")
        except Exception:   # noqa: BLE001
            log.debug("Nie udało się przypiąć llama-server do obiektu Job", exc_info=True)


_JOB: Optional[_JobObject] = None


class LlamaServer:
    """Jeden llama-server dla Huba."""

    def __init__(self, cfg: LlmCfg, exe_dir: Optional[str], model_dir: Optional[str], model_file: Optional[str]) -> None:
        self.cfg = cfg
        self.exe_dir = Path(exe_dir) if exe_dir else None
        self.model_path = Path(model_dir) / model_file if model_dir and model_file else None
        self.proc: Optional[subprocess.Popen] = None
        self.reused = False
        self.load_ms: Optional[int] = None
        self.message = ""
        self.vision = False   # serwer przyjmuje obrazki (sprawdzane w /props po starcie)

    @property
    def mmproj_path(self) -> Optional[Path]:
        """Projektor wizji obok modelu, a gdy go tam nie ma - pobrany przez kreator do pamięci Hugging Face."""
        p = find_mmproj(self.model_path.parent if self.model_path else None, self.cfg.mmproj_pattern)
        if p is None:
            from .modelsetup import MUSE_VISION, hf_snapshot_file   # leniwie: modelsetup jest ciężki

            f = hf_snapshot_file(MUSE_VISION)
            p = f if f.exists() else None
        return p

    @property
    def exe(self) -> Optional[Path]:
        if not self.exe_dir:
            return None
        return self.exe_dir / ("llama-server.exe" if os.name == "nt" else "llama-server")

    async def ensure(self) -> str:
        """Gotowy serwer z naszym modelem albo wyjątek LlamaServerError. Zwraca opis dla logu."""
        msg = await self._ensure()
        self.vision = await _has_vision(self.cfg.llamacpp_url)
        if self.cfg.vision and not self.vision:
            log.warning("Wizja włączona, ale llama-server nie przyjmuje obrazków (%s)",
                        "serwer uruchomiony poza Hubem" if self.reused else "brak pliku mmproj obok modelu")
        return msg

    async def _ensure(self) -> str:
        t0 = time.perf_counter()
        st = await probe(self.cfg.llamacpp_url)
        if st is not None:
            if st["status"] == "ok" and (not st["models"] or self.cfg.gguf_alias in st["models"]
                                         or any(self.model_path and m == self.model_path.name for m in st["models"])):
                self.reused = True
                self.message = f"llama-server już działa pod {self.cfg.llamacpp_url} - używam go"
                return self.message
            if st["status"] == "loading":
                await self._wait_ready(None, t0)
                self.reused = True
                self.message = f"llama-server pod {self.cfg.llamacpp_url} skończył ładować model - używam go"
                return self.message
            raise LlamaServerError(f"Adres {self.cfg.llamacpp_url} zajmuje inny serwer (modele: {', '.join(st['models']) or st['status']}).")
        if not self.exe or not self.exe.exists():
            raise LlamaServerError("Nie znaleziono llama-server.exe (llama.cpp z CUDA). Wpisz folder w models.llama_server_dir.", "missing")
        if not self.model_path or not self.model_path.exists():
            raise LlamaServerError(f"Nie znaleziono pliku modelu ({self.cfg.gguf_pattern}). Wpisz folder w models.llm_gguf_dir.", "missing")
        self._start()
        await self._wait_ready(self.proc, t0)
        self.load_ms = int((time.perf_counter() - t0) * 1000)
        self.message = f"uruchomiono llama-server z {self.model_path.name} w {self.load_ms} ms"
        return self.message

    def _start(self) -> None:
        global _JOB
        args = [str(self.exe)] + server_args(self.cfg, self.model_path,   # type: ignore[arg-type]
                                             self.mmproj_path if self.cfg.vision else None)
        log_dir = home_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_f = open(log_dir / "llama-server.log", "a", encoding="utf-8", errors="replace")
        log_f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(args)}\n")
        log_f.flush()
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        log.info("Uruchamiam llama-server: %s", " ".join(args[1:]))
        self.proc = subprocess.Popen(args, cwd=str(self.exe_dir), stdout=log_f, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, creationflags=flags)
        log_f.close()
        if _JOB is None:
            _JOB = _JobObject()
        _JOB.assign(self.proc)

    async def _wait_ready(self, proc: Optional[subprocess.Popen], t0: float) -> None:
        deadline = t0 + self.cfg.load_timeout_s
        while time.perf_counter() < deadline:
            if proc is not None and proc.poll() is not None:
                raise LlamaServerError(f"llama-server zakończył działanie przy starcie (kod {proc.returncode}). "
                                       "Szczegóły w logs/llama-server.log (często: za mało VRAM).")
            st = await probe(self.cfg.llamacpp_url, timeout_s=1.0)
            if st is not None and st["status"] == "ok":
                return
            await asyncio.sleep(0.5)
        self.stop()
        raise LlamaServerError(f"llama-server nie załadował modelu w {int(self.cfg.load_timeout_s)} s.")

    def running(self) -> bool:
        return self.reused or (self.proc is not None and self.proc.poll() is None)

    async def alive(self) -> bool:
        """Czy serwer naprawdę odpowiada: nasz proces żyje albo (serwer cudzy / po starcie) odpowiada na /health."""
        if self.proc is not None and self.proc.poll() is None:
            return True
        return await probe(self.cfg.llamacpp_url, timeout_s=1.5) is not None

    async def revive(self) -> bool:
        """Ponowny start po zniknięciu serwera (zabity proces, awaria sterownika). False = się nie udało."""
        if await self.alive():
            return True
        log.warning("llama-server przestał działać - uruchamiam go ponownie")
        self.proc, self.reused = None, False
        try:
            log.info("llama-server: %s", await self.ensure())
            return True
        except Exception as e:   # noqa: BLE001
            log.error("Ponowny start llama-server nie powiódł się: %s", e)
            return False

    def stop(self) -> None:
        p, self.proc = self.proc, None
        if p is None or p.poll() is not None:
            return
        log.info("Zatrzymuję llama-server (pid %d)", p.pid)
        p.terminate()
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            p.kill()
