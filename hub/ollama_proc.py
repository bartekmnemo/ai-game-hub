"""Pomocnik do automatycznego uruchamiania i zatrzymywania lokalnej Ollamy."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import httpx

from .config import base_dir


def find_ollama_exe() -> Optional[str]:
    found = shutil.which("ollama")
    if found:
        return found
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        if local.exists():
            return str(local)
    return None


def is_ollama_reachable(ollama_url: str = "http://127.0.0.1:11434", timeout_s: float = 0.8) -> bool:
    try:
        r = httpx.get(ollama_url.rstrip("/") + "/api/version", timeout=timeout_s)
        return r.status_code == 200
    except Exception:
        return False


def start_ollama(ollama_url: str = "http://127.0.0.1:11434", wait_s: float = 10.0) -> tuple[bool, Optional[subprocess.Popen], str]:
    """Uruchamia `ollama serve` (z Flash Attention + KV cache q8_0), jeśli jeszcze nie działa."""
    if is_ollama_reachable(ollama_url):
        return True, None, "Ollama już działa."
    exe = find_ollama_exe()
    if not exe:
        return False, None, "Nie znaleziono ollama.exe. Zainstaluj Ollamę z https://ollama.com."

    log_dir = base_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_f = open(log_dir / "ollama.log", "a", encoding="utf-8", errors="replace")

    env = dict(os.environ)
    env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        [exe, "serve"],
        stdout=log_f,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=flags,
    )
    log_f.close()

    deadline = time.perf_counter() + wait_s
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            return False, None, f"Ollama zakończyła działanie przed startem (kod {proc.returncode})."
        if is_ollama_reachable(ollama_url):
            return True, proc, "Uruchomiono Ollamę (Flash Attention + q8_0)."
        time.sleep(0.35)

    return is_ollama_reachable(ollama_url), proc, "Ollama startuje w tle..."


def stop_ollama(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
