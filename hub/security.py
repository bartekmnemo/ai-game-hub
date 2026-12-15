"""Autoryzacja: X-API-Key dla ruchu z zewnątrz (tunel / LAN), X-Admin-Key dla /admin."""
from __future__ import annotations

import hmac
import ipaddress
from typing import Optional

from fastapi import HTTPException, Request, WebSocket

from .config import Settings

LOOPBACK = {"127.0.0.1", "::1", "localhost"}
# cloudflared łączy się z Hubem z localhosta, więc ruch z tunelu rozpoznajemy po nagłówkach
PROXY_HEADERS = ("cf-connecting-ip", "cf-ray", "x-forwarded-for")


def is_external(host: Optional[str], headers) -> bool:
    if host not in LOOPBACK:
        return True
    return any(h in headers for h in PROXY_HEADERS)


def is_private_or_loopback(host: Optional[str], headers) -> bool:
    if any(h in headers for h in PROXY_HEADERS):
        return False
    if host in LOOPBACK:
        return True
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _key_ok(given: Optional[str], expected: Optional[str]) -> bool:
    return bool(given) and bool(expected) and hmac.compare_digest(given, expected)


def has_valid_api_key(settings: Settings, headers, query_key: Optional[str] = None) -> bool:
    given = headers.get("x-api-key") or query_key
    return _key_ok(given, settings.security.api_key)


def check_api_key(settings: Settings, host: Optional[str], headers, query_key: Optional[str]) -> None:
    sec = settings.security
    if sec.lan_only and not is_private_or_loopback(host, headers):
        raise HTTPException(403, "Dostęp dozwolony wyłącznie z sieci lokalnej (lan_only: true).")
    external = is_external(host, headers)
    need = external or sec.require_key_for_localhost
    if not need:
        return
    if not sec.api_key:
        if external:
            raise HTTPException(403, "Połączenia z zewnątrz wymagają ustawienia security.api_key w config.yaml.")
        return
    if not has_valid_api_key(settings, headers, query_key):
        raise HTTPException(401, "Brak lub zły X-API-Key.")


def external_docs_blocked(settings: Settings, host: Optional[str], headers, query_key: Optional[str]) -> bool:
    """Blokuje /, /playground, /docs i /openapi.json z zewnątrz bez klucza, gdy ustawiono api_key."""
    sec = settings.security
    if not (sec.restrict_docs_and_playground_externally and sec.api_key):
        return False
    if not is_external(host, headers):
        return False
    return not has_valid_api_key(settings, headers, query_key)


async def require_api_key(request: Request) -> None:
    settings: Settings = request.app.state.hub.settings
    check_api_key(settings, request.client.host if request.client else None, request.headers,
                  request.query_params.get("api_key"))


def ws_authorized(ws: WebSocket, settings: Settings) -> Optional[str]:
    """Zwraca komunikat błędu albo None. Przeglądarki nie wysyłają nagłówków w WS, więc akceptujemy też ?api_key=."""
    try:
        check_api_key(settings, ws.client.host if ws.client else None, ws.headers, ws.query_params.get("api_key"))
        return None
    except HTTPException as e:
        return str(e.detail)


def require_admin(request: Request) -> None:
    adm = request.app.state.hub.settings.security.admin
    if not adm.enabled:
        raise HTTPException(404, "Not found")
    if not _key_ok(request.headers.get("x-admin-key"), adm.admin_key):
        raise HTTPException(401, "Brak lub zły X-Admin-Key.")
