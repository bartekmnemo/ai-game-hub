"""Rejestr gier: wykrywa gry w folderach i podaje ich pliki pod /games/<id>/.

Hub nie zna logiki żadnej gry - serwuje tylko jej statyczne pliki (HTML/JS/CSS), dzięki czemu gra
i API Huba mają jeden adres, jeden port i jeden certyfikat. Wyłącznie odczyt: niczego nie zmienia w folderach gier.

Gra to folder z plikiem game.json:
    {"id": "moja-gra", "name": "Moja gra", "description": "...", "icon": "🎲", "web_root": "web", "entry": "index.html",
     "thumbnail": "thumbnail.jpg"}
thumbnail to obrazek na kafel (najlepiej 16:9), ścieżka względem web_root.
Bez game.json folder też jest wykrywany, jeśli ma web/index.html albo index.html.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import Settings, base_dir, home_dir

log = logging.getLogger("hub.games")

MANIFEST = "game.json"
SCAN_TTL_S = 5.0
# Pliki, których Hub nigdy nie poda, nawet gdy leżą w folderze gry (skrypty startowe, klucze, konfiguracja).
DENIED_SUFFIXES = {".py", ".pyc", ".bat", ".cmd", ".ps1", ".sh", ".exe", ".dll", ".pem", ".key", ".crt",
                   ".yaml", ".yml", ".env", ".sqlite", ".db", ".log", ".bundle"}
THUMB_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".svg", ".gif"}
THUMB_NAMES = ("thumbnail.jpg", "thumbnail.png", "thumbnail.webp", "thumbnail.svg")
MIME = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json", ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".avif": "image/avif", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
    ".mp4": "video/mp4", ".webm": "video/webm",
    ".wasm": "application/wasm", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".bin": "application/octet-stream",
    ".hdr": "application/octet-stream", ".ktx2": "image/ktx2",
}


@dataclass(frozen=True)
class Game:
    id: str
    name: str
    description: str
    icon: str
    folder: Path      # folder gry (tam leży game.json)
    web_root: Path    # folder podawany pod /games/<id>/
    entry: str        # plik startowy względem web_root
    version: Optional[str] = None
    thumbnail: Optional[str] = None   # obrazek na kafel, ścieżka względem web_root
    thumbnail_rev: int = 0            # czas zmiany pliku - przeglądarka pobiera nową miniaturkę po podmianie

    def public(self) -> dict:
        thumb = f"/games/{self.id}/{self.thumbnail}?v={self.thumbnail_rev}" if self.thumbnail else None
        return {"id": self.id, "name": self.name, "description": self.description, "icon": self.icon,
                "version": self.version, "url": f"/games/{self.id}/", "thumbnail": thumb}


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return s[:48]


def game_roots(settings: Settings) -> list[Path]:
    """Folder games/ użytkownika, games/ obok Huba oraz foldery z games.dirs w configu."""
    roots = [home_dir() / "games", base_dir() / "games"]
    for d in settings.games.dirs:
        p = Path(d)
        roots.append(p if p.is_absolute() else home_dir() / p)
    out: list[Path] = []
    for r in roots:
        if r.is_dir() and r not in out:
            out.append(r)
    return out


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def load_game(folder: Path) -> Optional[Game]:
    """Czyta game.json albo rozpoznaje grę po index.html. Zwraca None, gdy folder nie jest grą."""
    meta: dict = {}
    mf = folder / MANIFEST
    if mf.is_file():
        try:
            raw = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                meta = raw
        except (OSError, ValueError) as e:
            log.warning("Gra %s: nie da się odczytać %s (%s)", folder.name, MANIFEST, e)
            return None

    def text(key: str, default: str, limit: int) -> str:
        v = meta.get(key)
        return v.strip()[:limit] if isinstance(v, str) and v.strip() else default

    web_rel = text("web_root", "", 200)
    if not web_rel:
        if not meta and not ((folder / "web" / "index.html").is_file() or (folder / "index.html").is_file()):
            return None
        web_rel = "web" if (folder / "web" / "index.html").is_file() else "."
    folder_res = folder.resolve()
    web_root = (folder_res / web_rel).resolve()
    if not _inside(web_root, folder_res) or not web_root.is_dir():
        log.warning("Gra %s: web_root '%s' nie istnieje albo wychodzi poza folder gry", folder.name, web_rel)
        return None
    entry = text("entry", "index.html", 200).replace("\\", "/").lstrip("/")
    if not (web_root / entry).is_file():
        log.warning("Gra %s: brak pliku startowego %s", folder.name, entry)
        return None
    gid = slugify(text("id", folder.name, 64)) or slugify(folder.name)
    if not gid:
        return None
    thumb, thumb_rev = text("thumbnail", "", 200).replace("\\", "/").lstrip("/"), 0
    if not thumb:   # bez wpisu w game.json: plik o umownej nazwie
        thumb = next((n for n in THUMB_NAMES if (web_root / n).is_file()), "")
    if thumb:
        tf = (web_root / thumb).resolve()
        if (_inside(tf, web_root) and tf.is_file() and tf.suffix.lower() in THUMB_SUFFIXES
                and not any(p.startswith(".") for p in thumb.split("/"))):
            thumb_rev = int(tf.stat().st_mtime)
        else:
            thumb = ""
    return Game(id=gid, name=text("name", folder.name.replace("_", " "), 80),
                description=text("description", "", 300), icon=text("icon", "🎮", 8),
                folder=folder_res, web_root=web_root, entry=entry, version=text("version", "", 32) or None,
                thumbnail=thumb or None, thumbnail_rev=thumb_rev)


class GameRegistry:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._games: dict[str, Game] = {}
        self._scanned_at = 0.0

    def scan(self, force: bool = False) -> dict[str, Game]:
        """Lista gier; foldery są czytane od nowa najwyżej co kilka sekund, więc nowa gra pojawia się bez restartu."""
        now = time.monotonic()
        if not force and self._scanned_at and now - self._scanned_at < SCAN_TTL_S:
            return self._games
        found: dict[str, Game] = {}
        if self.settings.games.enabled:
            for root in game_roots(self.settings):
                try:
                    folders = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
                except OSError:
                    continue
                for folder in folders:
                    try:
                        g = load_game(folder)
                    except OSError:
                        g = None
                    if g is None:
                        continue
                    if g.id in found:
                        log.warning("Gra %s: identyfikator '%s' jest już zajęty przez %s - pomijam", folder, g.id,
                                    found[g.id].folder)
                        continue
                    found[g.id] = g
        self._games, self._scanned_at = found, now
        return found

    def get(self, game_id: str) -> Optional[Game]:
        return self.scan().get(game_id)

    def resolve_file(self, game: Game, rel: str) -> Optional[Path]:
        """Bezpieczna ścieżka pliku gry albo None (poza folderem, ukryty, zakazany typ, brak pliku)."""
        rel = rel.replace("\\", "/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if any(p == ".." or p.startswith(".") or ":" in p for p in parts):
            return None
        target = game.web_root.joinpath(*parts) if parts else game.web_root
        if target.is_dir():
            target = target / (game.entry if not parts else "index.html")
        try:
            target = target.resolve()
        except OSError:
            return None
        if not _inside(target, game.web_root) or not target.is_file():
            return None
        if target.suffix.lower() in DENIED_SUFFIXES or target.name == MANIFEST:
            return None
        return target


def media_type(path: Path) -> str:
    return MIME.get(path.suffix.lower(), "application/octet-stream")


def qr_rows(text: str) -> Optional[list[str]]:
    """Kod QR jako wiersze '0'/'1' (strona sama rysuje z nich SVG). None, gdy brak biblioteki segno."""
    try:
        import segno
    except ImportError:
        return None
    try:
        return ["".join("1" if v else "0" for v in row) for row in segno.make(text, error="m").matrix]
    except Exception:
        return None
