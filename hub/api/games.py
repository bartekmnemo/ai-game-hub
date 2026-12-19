"""Gry serwowane przez Hub: / i /games (biblioteka gier), /games/<id>/... (pliki gry), /api/games (lista)."""
from __future__ import annotations

import asyncio
import time
import sys
import threading
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel

from ..config import Settings, resource_dir
from ..gameinstall import (GameInstaller, InstallError, UpdateChecker, allowed_repos, availability, find_git, games_dir,
                           install_git, load_sources, source_for)
from ..games import Game, GameRegistry, media_type, qr_rows
from ..selfupdate import FRESH as SELF_FRESH, SelfUpdater
from ..security import is_external
from ..tls import detect_lan_ipv4, phone_base_url

router = APIRouter()
NO_CACHE = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def registry(request: Request) -> GameRegistry:
    return request.app.state.hub.games


def _scheme(settings: Settings) -> str:
    return "https" if settings.server.tls else "http"


def connection_info(request: Request, path: str) -> dict[str, Any]:
    """Adresy i kod QR dla podanej ścieżki (np. /games/moja-gra/). Hasło Wi-Fi trafia do linku tylko dla tego PC."""
    h = request.app.state.hub
    s: Settings = h.settings
    local = not is_external(request.client.host if request.client else None, request.headers)
    # IP jest wykrywane przy każdym wywołaniu, więc link i kod QR nadążają za zmianą adresu przez router
    base = phone_base_url(s, h.phones_active)
    plain = f"{base}{path}" if base else None
    phone_url, key_included = plain, False
    if plain and local and s.security.api_key:
        phone_url = f"{plain}?api_key={quote(s.security.api_key, safe='')}"
        key_included = True
    status = "starting" if h.loading else ("degraded" if h.errors else "ok")
    return {
        "lan_ip": base.split("://", 1)[1].rsplit(":", 1)[0] if base else None,
        "hub_port": s.server.port,
        "local_url": f"{_scheme(s)}://127.0.0.1:{s.server.port}{path}",
        "phone_url": phone_url if local else None,
        "phone_url_plain": plain if local else None,
        "key_included": key_included,
        "phone_mic_ok": bool(base) and base.startswith("https://"),   # mikrofon na telefonie wymaga HTTPS
        "qr": qr_rows(phone_url) if (phone_url and local) else None,
        "viewer_local": local,
        # "https" = gra działa też na telefonach (Przekonaj AI pokazuje wtedy kod QR bez ostrzeżenia)
        "hub": {"running": True, "scheme": "https" if (h.phones_active or s.server.tls) else "http", "status": status},
    }


@router.get("/api/network")
async def network(request: Request, refresh: bool = False) -> dict[str, Any]:
    """Czy telefony dotrą do Huba: typ sieci Windows i zapora. Tylko dla przeglądarki na tym komputerze."""
    if is_external(request.client.host if request.client else None, request.headers):
        raise HTTPException(403, "Dostępne tylko na komputerze z Hubem.")
    h = request.app.state.hub
    lan = detect_lan_ipv4()
    res = await asyncio.to_thread(h.net.refresh, lan, wait=True) if refresh else h.net.result
    return {**res, "lan_ip": lan, "phones_active": h.phones_active, "phone_port": h.settings.server.phone_port,
            "can_fix": sys.platform == "win32"}


@router.post("/api/models/scan", status_code=202)
async def scan_models(request: Request) -> dict[str, Any]:
    """Szuka brakujących modeli na dyskach w tle (tylko odczyt). Tylko z komputera z Hubem."""
    if is_external(request.client.host if request.client else None, request.headers):
        raise HTTPException(403, "Dostępne tylko na komputerze z Hubem.")
    h = request.app.state.hub
    if h.model_scan.get("status") != "running":
        h.scan_task = asyncio.create_task(h.rescan())
    return {"status": "running"}


@router.get("/api/games")
async def list_games(request: Request, refresh: bool = False) -> dict[str, Any]:
    """Lista wykrytych gier. Dla przeglądarki na tym PC także adres i kod QR dla telefonu."""
    games = []
    local = _is_local(request)
    h = request.app.state.hub
    for g in registry(request).scan(force=refresh).values():
        item = g.public()
        info = connection_info(request, item["url"])
        item.update(phone_url=info["phone_url"], phone_url_plain=info["phone_url_plain"], qr=info["qr"])
        src = source_for(g.folder) if local else None
        upd = h.updates.status(g.folder.name, src) if src and h.updates else {"update": False, "checked_at": None}
        item["source"] = {"repo": src["repo"], "url": src["url"], "update": upd["update"], "checked_at": upd["checked_at"]} if src else None
        games.append(item)
    lobby = connection_info(request, "/")
    return {"games": games, "lan": phone_base_url(request.app.state.hub.settings, request.app.state.hub.phones_active) is not None,
            "phone_mic_ok": lobby["phone_mic_ok"], "viewer_local": lobby["viewer_local"],
            "key_included": lobby["key_included"], "lobby_phone_url": lobby["phone_url"],
            "lobby_phone_url_plain": lobby["phone_url_plain"], "lobby_qr": lobby["qr"]}


# ---------------------------------------------------------------- gry z GitHuba (tylko z tego komputera)
def _is_local(request: Request) -> bool:
    return not is_external(request.client.host if request.client else None, request.headers)


_LOCAL_NAMES = {"127.0.0.1", "localhost", "[::1]"}


def _own_page(request: Request) -> bool:
    """Żądanie z własnej strony Huba: Host to adres tego komputera (nie obca domena wskazująca na 127.0.0.1),
    a Origin - jeśli przeglądarka go wysłała - to ten sam adres. Inaczej każda strona otwarta w przeglądarce
    mogłaby w tle kliknąć za użytkownika „Zainstaluj”."""
    host = request.headers.get("host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    if name.lower() not in _LOCAL_NAMES:
        return False
    origin = request.headers.get("origin")
    return origin is None or origin.lower() == f"{request.url.scheme}://{host}".lower()


def _local_only(request: Request) -> None:
    if not _is_local(request) or not _own_page(request):
        raise HTTPException(403, "Dostępne tylko na komputerze z Hubem.")


def _installer(request: Request) -> GameInstaller:
    h = request.app.state.hub
    if getattr(h, "installer", None) is None:
        reg = registry(request)
        h.installer = GameInstaller(lambda: {g.id: g.folder for g in reg.scan(force=True).values()},
                                    lambda: allowed_repos(h.settings.games.github))
    return h.installer


_GIT_JOB: dict[str, Any] = {"status": "idle", "message": ""}


class InstallReq(BaseModel):
    repo: str   # „autor/repo” z listy games.github


@router.get("/api/games/installs")
async def install_jobs(request: Request) -> dict[str, Any]:
    _local_only(request)
    h = request.app.state.hub
    allowed = allowed_repos(h.settings.games.github)
    avail = await asyncio.to_thread(availability, allowed, registry(request).scan())
    src = load_sources()
    for a in avail:
        d = a.pop("dir", None)
        a["update"] = bool(d and h.updates and d in src and h.updates.status(d, src[d])["update"])
    return {"jobs": _installer(request).public_jobs(), "git": bool(find_git()), "git_install": dict(_GIT_JOB),
            "games_dir": str(games_dir()), "available": avail,
            "updates_checking": bool(h.updates and h.updates.checking), "updates_checked_at": h.updates.last if h.updates else 0}


@router.post("/api/games/check-updates")
async def check_updates(request: Request) -> dict[str, Any]:
    """Sprawdź teraz, czy zainstalowane gry mają nowe wersje na GitHubie (bez pobierania)."""
    _local_only(request)
    h = request.app.state.hub
    if h.updates is None:
        h.updates = UpdateChecker()
    if h.updates.checking:
        raise HTTPException(409, "Sprawdzanie już trwa.")
    n = await asyncio.to_thread(h.updates.check_all)
    return {"updates": n, "checked_at": h.updates.last}


@router.post("/api/updates/refresh", status_code=202)
async def refresh_updates(request: Request) -> dict[str, Any]:
    """Okno Huba wróciło na wierzch: w tle sprawdź gry i Huba, jeśli ostatnie sprawdzenie jest nieświeże.
    Odpowiada od razu; wynik pojawia się w /api/games i /api/app/update. Nic nie pobiera."""
    _local_only(request)
    h = request.app.state.hub
    now = time.time()
    started = []
    if h.settings.games.check_updates:
        if h.updates is None:
            h.updates = UpdateChecker()
        if not h.updates.checking and now - h.updates.last > UpdateChecker.FRESH:
            started.append("games")
            asyncio.get_running_loop().run_in_executor(None, h.updates.check_all)
    if h.settings.update.check:
        su = _selfupdate(request)
        if su.status not in ("checking", "downloading", "installing") and now - su.checked_at > SELF_FRESH:
            started.append("hub")
            asyncio.get_running_loop().run_in_executor(None, su.check)
    return {"started": started}


# ---------------------------------------------------------------- nowa wersja samego Huba (tylko z tego komputera)
def _selfupdate(request: Request) -> SelfUpdater:
    h = request.app.state.hub
    if h.selfupdate is None:
        h.selfupdate = SelfUpdater(h.settings.update.repo)
        h.selfupdate.quit = lambda: h.quit() if h.quit else None
    return h.selfupdate


@router.get("/api/app/update")
async def app_update_status(request: Request) -> dict[str, Any]:
    """Wersja Huba i stan aktualizacji: current, available, latest, notes, status, percent, can_install, reason."""
    _local_only(request)
    return _selfupdate(request).public()


@router.post("/api/app/update/check")
async def app_update_check(request: Request) -> dict[str, Any]:
    _local_only(request)
    return await asyncio.to_thread(_selfupdate(request).check)


@router.post("/api/app/update/install", status_code=202)
async def app_update_install(request: Request) -> dict[str, Any]:
    """Pobiera instalator nowej wersji, sprawdza sumę SHA-256 i uruchamia go (okienko UAC); Hub potem się zamyka."""
    _local_only(request)
    try:
        return _selfupdate(request).start_install()
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.post("/api/games/install", status_code=202)
async def install_game(req: InstallReq, request: Request) -> dict[str, Any]:
    _local_only(request)
    try:
        job = _installer(request).install(req.repo[:300])
    except InstallError as e:
        raise HTTPException(400, str(e)) from e
    return job.public()


def _installed_game(request: Request, game_id: str) -> Game:
    g = registry(request).scan(force=True).get(game_id)
    if g is None:
        raise HTTPException(404, "Nie ma takiej gry.")
    return g


@router.post("/api/games/{game_id}/update", status_code=202)
async def update_game(game_id: str, request: Request) -> dict[str, Any]:
    _local_only(request)
    g = _installed_game(request, game_id)
    try:
        job = _installer(request).update(g.folder)
    except InstallError as e:
        raise HTTPException(400, str(e)) from e
    return job.public()


@router.delete("/api/games/{game_id}")
async def remove_game(game_id: str, request: Request) -> dict[str, Any]:
    _local_only(request)
    g = _installed_game(request, game_id)
    try:
        await asyncio.to_thread(_installer(request).remove, g.folder)
    except InstallError as e:
        raise HTTPException(400, str(e)) from e
    registry(request).scan(force=True)
    return {"status": "done", "message": f"Usunięto „{g.name}”."}


@router.post("/api/games/git/install", status_code=202)
async def git_install(request: Request) -> dict[str, Any]:
    """Instaluje Git (oficjalny pakiet winget Git.Git) - potrzebny do prywatnych gier."""
    _local_only(request)
    if find_git():
        return {"status": "done", "message": "Git jest już zainstalowany."}
    if _GIT_JOB["status"] == "running":
        return dict(_GIT_JOB)
    _GIT_JOB.update(status="running", message="Instaluję Git…")

    def run() -> None:
        try:
            install_git(lambda m: _GIT_JOB.update(message=m))
            _GIT_JOB["status"] = "done"
        except Exception as e:   # noqa: BLE001
            _GIT_JOB.update(status="error", message=str(e)[:300])

    threading.Thread(target=run, name="git-install", daemon=True).start()
    return dict(_GIT_JOB)


@router.get("/api/games/{game_id}/info")
async def game_info(game_id: str, request: Request) -> dict[str, Any]:
    """Dane połączenia dla gry podawanej przez Hub: adres dla telefonu, kod QR, stan Huba."""
    g = registry(request).get(game_id)
    if g is None:
        raise HTTPException(404, "Nie ma takiej gry.")
    return {**g.public(), **connection_info(request, f"/games/{g.id}/")}


@router.get("/", include_in_schema=False)
@router.get("/games", include_in_schema=False)
async def library_page() -> FileResponse:
    """Biblioteka gier - ekran główny aplikacji (w oknie Huba, w przeglądarce i na telefonie)."""
    return FileResponse(resource_dir() / "hub" / "static" / "app.html", media_type="text/html", headers=NO_CACHE)


def _game_or_404(request: Request, game_id: str) -> Game:
    g = registry(request).get(game_id)
    if g is None:
        raise HTTPException(404, "Nie ma takiej gry.")
    return g


@router.get("/games/{game_id}", include_in_schema=False)
async def game_redirect(game_id: str, request: Request) -> RedirectResponse:
    """Bez końcowego ukośnika względne ścieżki gry (css/, js/) wskazywałyby poziom wyżej."""
    g = _game_or_404(request, game_id)
    q = request.url.query
    return RedirectResponse(f"/games/{g.id}/" + (f"?{q}" if q else ""), status_code=307)


@router.get("/games/{game_id}/{path:path}", include_in_schema=False)
async def game_file(game_id: str, path: str, request: Request) -> FileResponse:
    g = _game_or_404(request, game_id)
    f = registry(request).resolve_file(g, path)
    if f is None:
        raise HTTPException(404, "Nie ma takiego pliku.")
    return FileResponse(f, media_type=media_type(f), headers=NO_CACHE)
