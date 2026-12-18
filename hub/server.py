"""Uruchamianie Huba: nasłuch dla tego komputera + osobny nasłuch HTTPS dla telefonów w Wi-Fi.

- główny nasłuch: server.host:server.port (domyślnie http://127.0.0.1:8000) - okno aplikacji i gry na tym PC;
  mikrofon działa tu bez certyfikatu, bo przeglądarka ufa adresowi 127.0.0.1;
- nasłuch dla telefonów: https://0.0.0.0:server.phone_port (domyślnie 8001) z lokalnym certyfikatem,
  bo przeglądarka telefonu daje dostęp do mikrofonu tylko przez HTTPS.

Oba nasłuchy obsługuje ta sama aplikacja i ten sam stan (modele ładują się raz).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import threading
from typing import Optional

import uvicorn

from .app import create_app
from .config import Settings
from .tls import ensure_tls_cert, resolve_tls_files

log = logging.getLogger("hub")


def port_busy(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.5)
        return sk.connect_ex(("127.0.0.1" if host in ("0.0.0.0", "", "::") else host, port)) == 0


class _QuietServer(uvicorn.Server):
    """Drugi serwer nie przejmuje Ctrl+C - zatrzymuje go HubServers razem z głównym."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class HubServers:
    def __init__(self, settings: Settings, tunnel: bool = False) -> None:
        self.settings = settings
        self.app = create_app(settings, tunnel=tunnel)
        self.main: Optional[uvicorn.Server] = None
        self.phone: Optional[uvicorn.Server] = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.ready = threading.Event()      # główny nasłuch przyjmuje połączenia
        self.stopped = threading.Event()
        self.phone_error: Optional[str] = None
        self._phone_task: Optional[asyncio.Task] = None

    # ---------------- konfiguracja nasłuchów
    def _uvicorn_kw(self) -> dict:
        s = self.settings.server
        return dict(log_level=s.log_level, log_config=None, ws_max_size=32 * 1024 * 1024)

    def _main_config(self) -> uvicorn.Config:
        s = self.settings.server
        kw = self._uvicorn_kw()
        tls = resolve_tls_files(self.settings)
        if tls:
            kw.update(ssl_certfile=str(tls[0]), ssl_keyfile=str(tls[1]))
        return uvicorn.Config(self.app, host=s.host, port=s.port, **kw)

    def _phone_config(self) -> uvicorn.Config:
        cert, key = ensure_tls_cert()
        return uvicorn.Config(self.app, host="0.0.0.0", port=self.settings.server.phone_port, lifespan="off",
                              ssl_certfile=str(cert), ssl_keyfile=str(key), **self._uvicorn_kw())

    @property
    def phones_active(self) -> bool:
        return bool(self.phone and self.phone.started and not self.phone.should_exit)

    def _hub_state(self):
        return getattr(self.app.state, "hub", None)

    def _sync_state(self) -> None:
        st = self._hub_state()
        if st is not None:
            st.phones_active = self.phones_active
            st.phones_error = self.phone_error

    # ---------------- telefony (włączanie i wyłączanie w trakcie pracy)
    async def _start_phones(self) -> None:
        if self.phones_active:
            return
        port = self.settings.server.phone_port
        if port == self.settings.server.port or port_busy(port):
            self.phone_error = f"Port {port} dla telefonów jest zajęty przez inny program."
            log.warning(self.phone_error)
            self._sync_state()
            return
        try:
            cfg = await asyncio.to_thread(self._phone_config)
        except Exception as e:  # brak pakietu cryptography albo błąd zapisu certyfikatu
            self.phone_error = f"Nie udało się przygotować certyfikatu HTTPS: {e}"
            log.exception("Telefony: certyfikat")
            self._sync_state()
            return
        self.phone_error = None
        self.phone = _QuietServer(cfg)
        self._phone_task = asyncio.create_task(self.phone.serve())
        for _ in range(100):
            if self.phone.started or self._phone_task.done():
                break
            await asyncio.sleep(0.05)
        if not self.phone.started:
            self.phone_error = f"Nie udało się otworzyć portu {port} dla telefonów."
            log.warning(self.phone_error)
        else:
            log.info("Telefony w Wi-Fi: nasłuch HTTPS na porcie %d", port)
        self._sync_state()

    async def _stop_phones(self) -> None:
        if self.phone is not None:
            self.phone.should_exit = True
            if self._phone_task:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._phone_task, timeout=5)
        self.phone, self._phone_task = None, None
        self._sync_state()
        log.info("Telefony w Wi-Fi: wyłączone")

    def set_phones(self, enabled: bool, timeout: float = 15.0) -> bool:
        """Wywoływane z innego wątku (okno aplikacji). Zwraca, czy nasłuch dla telefonów działa."""
        self.settings.server.phones = enabled
        if self.loop is None:
            return False
        fut = asyncio.run_coroutine_threadsafe(self._start_phones() if enabled else self._stop_phones(), self.loop)
        with contextlib.suppress(Exception):
            fut.result(timeout)
        return self.phones_active

    # ---------------- cykl życia
    async def serve(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.main = uvicorn.Server(self._main_config())
        self.app.state.server = self.main
        main_task = asyncio.create_task(self.main.serve())
        while not self.main.started and not main_task.done():
            await asyncio.sleep(0.05)
        if self.main.started:
            self.ready.set()
            # Telefony dopiero po starcie głównego nasłuchu: wtedy stan Huba (app.state.hub) już istnieje.
            if self.settings.server.phones:
                await self._start_phones()
            self._sync_state()
        try:
            await main_task
        finally:
            if self.phone is not None:
                await self._stop_phones()
            self.stopped.set()

    def run(self) -> None:
        """Blokuje bieżący wątek do zatrzymania Huba (Ctrl+C w konsoli albo stop())."""
        try:
            asyncio.run(self.serve())
        finally:
            self.ready.set()
            self.stopped.set()

    def start_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="hub-server", daemon=True)
        t.start()
        return t

    def stop(self, timeout: float = 10.0) -> None:
        if self.main is not None:
            self.main.should_exit = True
        if self.phone is not None:
            self.phone.should_exit = True
        self.stopped.wait(timeout)
