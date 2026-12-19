"""Samoaktualizacja AI Game Hub z wydań (Releases) na GitHubie.

- Sprawdzanie: publiczne API GitHuba, najnowsze wydanie repozytorium Huba (update.repo). Tag „vX.Y.Z”, a w nim plik
  instalatora „AI-Game-Hub-Setup-X.Y.Z.exe”. Bez logowania i bez pobierania plików.
- Pobieranie: tylko ten plik, tylko z github.com/<repo>/releases/download/…, do świeżego folderu w %TEMP%.
- Weryfikacja: suma SHA-256 pliku musi się zgadzać z tą, którą GitHub podaje przy pliku wydania (pole „digest”).
  Wydanie bez sumy jest odrzucane - nic się nie instaluje.
- Instalacja: tylko wersja zainstalowana instalatorem (nie przenośna, nie tryb deweloperski). Instalator rusza w trybie
  cichym (Windows raz pyta o zgodę administratora), Hub się zamyka, a instalator uruchamia nową wersję.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import httpx

from .config import is_portable
from .version import __version__

log = logging.getLogger("hub.selfupdate")

REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,99})/[A-Za-z0-9](?:[A-Za-z0-9._-]{0,99})$")
TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
ASSET_RE = re.compile(r"^AI-Game-Hub-Setup-(\d+\.\d+\.\d+)\.exe$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
MAX_BYTES = 600 * 1024**2
INTERVAL = 3600       # jedno zapytanie do API GitHuba na godzinę (limit bez logowania: 60 na godzinę)
FRESH = 15 * 60       # powrót do okna Huba sprawdza ponownie, jeśli ostatnie sprawdzenie jest starsze


def parse_version(text: str) -> Optional[tuple[int, int, int]]:
    m = TAG_RE.match(str(text or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def is_newer(remote: str, local: str = __version__) -> bool:
    r, l_ = parse_version(remote), parse_version(local)
    return bool(r and l_ and r > l_)


def install_mode() -> tuple[bool, str]:
    """(czy Hub może sam się zainstalować, powód gdy nie)."""
    if sys.platform != "win32":
        return False, "Samoaktualizacja działa tylko w Windows."
    if not getattr(sys, "frozen", False):
        return False, "Tryb deweloperski: zaktualizuj kod przez git pull."
    if is_portable():
        return False, "Wersja przenośna: pobierz nową wersję ze strony wydania."
    return True, ""


def pick_release(rel: dict, repo: str) -> dict:
    """Z odpowiedzi API (najnowsze wydanie) wybiera instalator. Zwraca opis albo rzuca ValueError z powodem."""
    tag = str(rel.get("tag_name") or "")
    ver = parse_version(tag)
    if not ver or rel.get("draft") or rel.get("prerelease"):
        raise ValueError(f"Wydanie „{tag}” nie jest zwykłą wersją X.Y.Z.")
    version = ".".join(map(str, ver))
    if not is_newer(version):
        return {"version": version, "tag": tag}   # starsze albo to samo wydanie: plików nie sprawdzamy
    for a in rel.get("assets") or []:
        name = str(a.get("name") or "")
        m = ASSET_RE.match(name)
        if not m or m.group(1) != version:
            continue
        d = DIGEST_RE.match(str(a.get("digest") or "").lower())
        if not d:
            raise ValueError("Plik instalatora w wydaniu nie ma sumy kontrolnej SHA-256 - pomijam to wydanie.")
        size = int(a.get("size") or 0)
        if not 0 < size <= MAX_BYTES:
            raise ValueError("Plik instalatora ma nieprawidłowy rozmiar.")
        return {"version": version, "tag": tag, "name": name, "size": size, "sha256": d.group(1),
                "url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
                "page": f"https://github.com/{repo}/releases/tag/{tag}",
                "notes": str(rel.get("body") or "").strip()[:2000],
                "published_at": rel.get("published_at")}
    raise ValueError(f"W wydaniu {tag} nie ma pliku AI-Game-Hub-Setup-{version}.exe.")


def fetch_latest(repo: str, timeout: float = 15.0) -> dict:
    """Najnowsze wydanie z GitHuba (bez logowania). Rzuca ValueError z komunikatem dla użytkownika."""
    if not REPO_RE.match(repo or ""):
        raise ValueError("Nieprawidłowe repozytorium aktualizacji (update.repo).")
    try:
        r = httpx.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=timeout,
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "ai-game-hub"})
    except httpx.HTTPError:
        raise ValueError("Brak połączenia z GitHubem.") from None
    if r.status_code == 404:
        raise ValueError("Repozytorium nie ma jeszcze żadnego wydania.")
    if r.status_code != 200:
        raise ValueError(f"GitHub odpowiedział kodem {r.status_code}.")
    return pick_release(r.json(), repo)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download_dir() -> Path:
    return Path(tempfile.gettempdir()) / "AI Game Hub - aktualizacja"


@dataclass
class SelfUpdater:
    repo: str
    fetch: Callable[[str], dict] = fetch_latest
    status: str = "idle"          # idle | checking | downloading | ready | installing | error
    message: str = ""
    percent: Optional[float] = None
    latest: Optional[dict] = None   # opis najnowszego wydania, gdy jest nowsze niż ta wersja
    checked_at: float = 0.0
    installer: Optional[Path] = None
    failed: bool = False          # ostatnie sprawdzenie się nie udało (sieć, limit GitHuba) - spróbuj wkrótce ponownie
    quit: Optional[Callable[[], None]] = None   # zamyka Huba (okno albo serwer) po uruchomieniu instalatora
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def public(self) -> dict:
        can, why = install_mode()
        lt = self.latest or {}
        return {"current": __version__, "available": bool(self.latest), "latest": lt.get("version"),
                "notes": lt.get("notes", ""), "page": lt.get("page"), "size": lt.get("size"),
                "status": self.status, "message": self.message, "percent": self.percent,
                "checked_at": self.checked_at, "failed": self.failed, "can_install": can, "reason": why}

    # -- sprawdzanie
    def check(self) -> dict:
        if self.status in ("downloading", "installing"):
            return self.public()
        self.status, self.message = "checking", "Sprawdzam…"
        self.failed = False
        try:
            rel = self.fetch(self.repo)
            self.latest = rel if is_newer(rel["version"]) else None
            self.status = "idle"
            self.message = (f"Jest nowa wersja {rel['version']}." if self.latest
                            else f"Masz najnowszą wersję ({__version__}).")
            if self.latest:
                log.info("Samoaktualizacja: dostępna wersja %s (masz %s)", rel["version"], __version__)
        except ValueError as e:
            self.status, self.message = "idle", str(e)   # brak wydania / sieci to nie błąd aplikacji
            self.failed = True
            log.warning("Sprawdzanie wersji Huba: %s", e)
        except Exception as e:   # noqa: BLE001
            log.exception("Sprawdzanie aktualizacji Huba nie powiodło się")
            self.status, self.message = "idle", f"Nie udało się sprawdzić ({type(e).__name__})."
            self.failed = True
        self.checked_at = time.time()
        return self.public()

    # -- pobieranie i instalacja
    def start_install(self) -> dict:
        can, why = install_mode()
        if not can:
            raise ValueError(why)
        if not self.latest:
            raise ValueError("Brak nowszej wersji do zainstalowania.")
        if not self._lock.acquire(blocking=False):
            raise ValueError("Aktualizacja już trwa.")
        self.status, self.message, self.percent = "downloading", "Pobieram nową wersję…", 0.0
        threading.Thread(target=self._run, name="hub-selfupdate", daemon=True).start()
        return self.public()

    def _run(self) -> None:
        try:
            path = self._download(self.latest)
            self.status, self.message, self.percent = "installing", "Uruchamiam instalator - potwierdź okienko Windows…", 100.0
            ok, msg = launch_installer(path)
            if not ok:
                self.status, self.message = "error", msg
                return
            self.message = "Instaluję nową wersję - Hub zaraz się zamknie i uruchomi ponownie."
            log.info("Samoaktualizacja: instalator %s uruchomiony, zamykam Huba", path.name)
            if self.quit:
                time.sleep(1.5)   # okno zdąży pokazać komunikat
                self.quit()
        except ValueError as e:
            self.status, self.message = "error", str(e)
        except Exception as e:   # noqa: BLE001
            log.exception("Samoaktualizacja nie powiodła się")
            self.status, self.message = "error", f"Aktualizacja nie powiodła się ({type(e).__name__})."
        finally:
            self._lock.release()

    def _download(self, rel: dict) -> Path:
        url = rel["url"]
        if not url.startswith(f"https://github.com/{self.repo}/releases/download/"):
            raise ValueError("Nieprawidłowy adres pliku aktualizacji.")
        root = download_dir()
        shutil.rmtree(root, ignore_errors=True)   # stare pobrania: zawsze świeży, pusty folder
        root.mkdir(parents=True, exist_ok=True)
        dest = root / rel["name"]
        part = dest.with_suffix(".part")
        total = int(rel["size"])
        got = 0
        h = hashlib.sha256()
        try:
            with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(30.0, read=120.0),
                              headers={"User-Agent": "ai-game-hub"}) as r:
                if r.status_code != 200:
                    raise ValueError(f"Nie udało się pobrać instalatora (kod {r.status_code}).")
                if not str(r.url).startswith("https://"):
                    raise ValueError("Pobieranie przekierowane na niezabezpieczony adres.")
                with open(part, "wb") as f:
                    for chunk in r.iter_bytes(1 << 16):
                        got += len(chunk)
                        if got > total or got > MAX_BYTES:
                            raise ValueError("Pobrany plik jest większy, niż podaje GitHub.")
                        h.update(chunk)
                        f.write(chunk)
                        self.percent = round(95 * got / total, 1)
                        self.message = f"Pobieram nową wersję… {got / 1e6:.0f} z {total / 1e6:.0f} MB"
        except httpx.HTTPError:
            raise ValueError("Pobieranie przerwane - sprawdź internet i spróbuj ponownie.") from None
        if got != total:
            raise ValueError("Pobrany plik jest niekompletny.")
        if h.hexdigest() != rel["sha256"]:
            part.unlink(missing_ok=True)
            raise ValueError("Suma kontrolna pobranego pliku się nie zgadza - nie instaluję go.")
        os.replace(part, dest)
        self.installer = dest
        return dest


def launch_installer(path: Path) -> tuple[bool, str]:
    """Uruchamia instalator w trybie cichym. Instalator wymaga administratora, więc Windows pokaże okienko UAC."""
    if sys.platform != "win32":
        return False, "Instalator działa tylko w Windows."
    import ctypes

    params = "/SILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /SP-"
    rc = ctypes.windll.shell32.ShellExecuteW(None, "open", str(path), params, str(path.parent), 1)
    if rc <= 32:
        if rc == 5:   # SE_ERR_ACCESSDENIED - kliknięto „Nie” w okienku UAC
            return False, "Anulowano - Hub nie został zaktualizowany."
        return False, f"Nie udało się uruchomić instalatora (kod {rc})."
    return True, ""
