"""Gry serwowane przez Hub: /games (kafle + QR), /games/<id>/... (pliki gry), /api/games (lista)."""
from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from ..config import Settings, resource_dir
from ..games import Game, GameRegistry, media_type, qr_rows
from ..security import is_external
from ..tls import detect_lan_ipv4

router = APIRouter()
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
NO_CACHE = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def registry(request: Request) -> GameRegistry:
    return request.app.state.hub.games


def _scheme(settings: Settings) -> str:
    return "https" if settings.server.tls else "http"


def lan_base(settings: Settings) -> Optional[str]:
    """Adres Huba dla telefonu w Wi-Fi albo None, gdy Hub słucha tylko na tym komputerze.

    IP jest wykrywane przy każdym wywołaniu, więc link i kod QR nadążają za zmianą adresu przez router.
    """
    host = settings.server.host
    if host in LOOPBACK_HOSTS:
        return None
    ip = detect_lan_ipv4() if host in ("0.0.0.0", "", "::") else host
    if not ip or ip.startswith("127."):
        return None
    return f"{_scheme(settings)}://{ip}:{settings.server.port}"


def connection_info(request: Request, path: str) -> dict[str, Any]:
    """Adresy i kod QR dla podanej ścieżki (np. /games/moja-gra/). Hasło Wi-Fi trafia do linku tylko dla tego PC."""
    h = request.app.state.hub
    s: Settings = h.settings
    local = not is_external(request.client.host if request.client else None, request.headers)
    base = lan_base(s)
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
        "phone_mic_ok": bool(base) and s.server.tls,   # mikrofon na telefonie wymaga HTTPS
        "qr": qr_rows(phone_url) if (phone_url and local) else None,
        "hub": {"running": True, "scheme": _scheme(s), "status": status},
    }


@router.get("/api/games")
async def list_games(request: Request) -> dict[str, Any]:
    """Lista wykrytych gier. Dla przeglądarki na tym PC także adres i kod QR dla telefonu."""
    games = []
    for g in registry(request).scan().values():
        item = g.public()
        info = connection_info(request, item["url"])
        item.update(phone_url=info["phone_url"], phone_url_plain=info["phone_url_plain"], qr=info["qr"])
        games.append(item)
    lobby = connection_info(request, "/games")
    return {"games": games, "lan": lobby["phone_url_plain"] is not None, "phone_mic_ok": lobby["phone_mic_ok"],
            "key_included": lobby["key_included"], "lobby_phone_url": lobby["phone_url"],
            "lobby_phone_url_plain": lobby["phone_url_plain"], "lobby_qr": lobby["qr"]}


@router.get("/api/games/{game_id}/info")
async def game_info(game_id: str, request: Request) -> dict[str, Any]:
    """Dane połączenia dla gry podawanej przez Hub: adres dla telefonu, kod QR, stan Huba."""
    g = registry(request).get(game_id)
    if g is None:
        raise HTTPException(404, "Nie ma takiej gry.")
    return {**g.public(), **connection_info(request, f"/games/{g.id}/")}


@router.get("/games", include_in_schema=False)
async def games_page() -> FileResponse:
    return FileResponse(resource_dir() / "hub" / "static" / "games.html", media_type="text/html", headers=NO_CACHE)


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
