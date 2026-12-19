"""Aplikacja FastAPI: start silników w tle, CORS, routery."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api import games as games_api
from .api import rest, ws
from .api import setup as setup_api
from .config import Settings, home_dir, save_model_paths
from .discovery import SPECS, discover
from .engines.llm import OllamaClient
from .engines.stt import SttEngine
from .engines.tts import TtsEngine
from .gameinstall import UpdateChecker
from .selfupdate import INTERVAL as HUB_UPDATE_INTERVAL, SelfUpdater
from .version import __version__
from .games import GameRegistry
from .memory.store import MemoryStore
from .netcheck import NetMonitor
from .security import external_docs_blocked, is_private_or_loopback
from .state import HubState
from .tls import detect_lan_ipv4, phone_base_url
from .tunnel import Tunnel

log = logging.getLogger("hub")


async def _load_stt(state: HubState) -> None:
    s, m = state.settings, state.models
    whisper = m["whisper"].path if m["whisper"].ok else None
    if not m["parakeet"].ok and not whisper:
        state.errors["stt"] = "Nie znaleziono modelu rozpoznawania mowy (Whisper ani Parakeet)."
        return
    eng = SttEngine(s.stt, m["parakeet"].path if m["parakeet"].ok else None,
                    m["silero_vad"].path if m["silero_vad"].ok else None, whisper)
    try:
        await asyncio.to_thread(eng.load)
        state.stt = eng
        state.errors.pop("stt", None)
    except Exception as e:
        log.exception("STT nie wystartował")
        state.errors["stt"] = str(e)


async def _load_tts(state: HubState) -> None:
    s, m = state.settings, state.models
    if not m["supertonic"].ok and not m["piper"].ok:
        state.errors["tts"] = "Nie znaleziono modelu głosów (Supertonic ani Piper)."
        return
    eng = TtsEngine(s.tts, m["supertonic"].path if m["supertonic"].ok else None,
                    m["piper"].path if m["piper"].ok else None)
    try:
        await asyncio.to_thread(eng.load)
        state.tts = eng
        state.errors.pop("tts", None)
    except Exception as e:
        log.exception("TTS nie wystartował")
        state.errors["tts"] = str(e)


def _scan_marker():
    return home_dir() / "data" / "model_scan.json"


async def _check_game_updates(state: HubState) -> None:
    """W tle: zaraz po starcie, potem co 30 minut pyta GitHuba o nowe wersje zainstalowanych gier."""
    await asyncio.sleep(5)   # chwila na start okna; samo zapytanie nie obciąża silników
    while True:
        try:
            n = await asyncio.to_thread(state.updates.check_all)
            if n:
                log.info("Gry z GitHuba: %d z nową wersją", n)
        except Exception:   # noqa: BLE001 - sprawdzanie aktualizacji nie może położyć Huba
            log.exception("Sprawdzanie aktualizacji gier nie powiodło się")
        await asyncio.sleep(UpdateChecker.INTERVAL)


async def _check_hub_update(state: HubState) -> None:
    """W tle: zaraz po starcie, potem co godzinę sprawdza, czy na GitHubie jest nowa wersja Huba.
    Nieudane sprawdzenie (np. Wi-Fi jeszcze się łączy) powtarza po minucie, a nie dopiero po godzinie."""
    await asyncio.sleep(2)
    retries = 0
    while True:
        try:
            await asyncio.to_thread(state.selfupdate.check)
        except Exception:   # noqa: BLE001 - sprawdzanie aktualizacji nie może położyć Huba
            log.exception("Sprawdzanie wersji Huba nie powiodło się")
        failed = bool(getattr(state.selfupdate, "failed", False))
        retries = retries + 1 if failed else 0
        await asyncio.sleep(60 if failed and retries <= 10 else HUB_UPDATE_INTERVAL)


async def _rescan_models(state: HubState, deep: bool = True) -> None:
    """Przeszukuje dyski (tylko odczyt) w poszukiwaniu brakujących modeli, zapisuje ich ścieżki
    w config.local.yaml i uruchamia silniki, które wcześniej nie wystartowały. Niczego nie kopiuje."""
    if state.model_scan.get("status") == "running":
        return
    t0 = time.time()
    state.model_scan = {"status": "running", "started_at": t0}
    log.info("Szukam brakujących modeli%s (tylko odczyt)…", " na dyskach" if deep else "")
    try:
        res = await asyncio.to_thread(discover, state.settings, deep)
        new = {k: v for k, v in res.items() if v.ok and not state.models[k].ok}
        if new:
            await asyncio.to_thread(save_model_paths, {SPECS[k][1]: v.path for k, v in new.items()})
            state.models.update(new)
            for k, v in new.items():
                log.info("Znaleziono model %-10s %s", k, v.path)
        if state.stt is None and (state.models["whisper"].ok or state.models["parakeet"].ok):
            await _load_stt(state)
        if state.tts is None and (state.models["supertonic"].ok or state.models["piper"].ok):
            await _load_tts(state)
        missing = [k for k, v in state.models.items() if not v.ok]
        state.model_scan = {"status": "done", "found": sorted(new), "missing": missing,
                            "seconds": round(time.time() - t0, 1)}
    except Exception as e:
        log.exception("Szukanie modeli nie powiodło się")
        state.model_scan = {"status": "error", "error": str(e)}
    if not deep:
        return
    try:
        p = _scan_marker()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({**state.model_scan, "at": time.time()}), encoding="utf-8")
    except OSError:
        pass
    log.info("Szukanie modeli zakończone w %.0f s: %s", time.time() - t0, state.model_scan)


async def _load_engines(state: HubState) -> None:
    s = state.settings

    async def load_stt() -> None:
        await _load_stt(state)

    async def load_tts() -> None:
        await _load_tts(state)

    async def warm_llm() -> None:
        if not s.llm.warmup:
            return
        try:
            await state.llm.warmup()
        except Exception as e:
            msg = str(e) or type(e).__name__
            log.warning("Ollama: warmup nieudany (%s). Hub działa dalej, spróbuje przy pierwszym zapytaniu.", msg)
            state.errors["llm"] = msg

    await asyncio.gather(load_stt(), load_tts(), warm_llm())
    state.loading = False
    # Pierwsze uruchomienie (np. po instalacji): brak modeli mowy/głosu -> raz przeszukaj dyski w tle.
    if (state.stt is None or state.tts is None) and not _scan_marker().exists():
        state.scan_task = asyncio.create_task(_rescan_models(state))   # referencja: zadanie nie zniknie w GC
    scheme = "https" if s.server.tls else "http"
    phone = phone_base_url(s, state.phones_active)
    log.info("Hub gotowy. Na tym PC: %s://127.0.0.1:%d/%s", scheme, s.server.port,
             f" | Telefony w Wi-Fi: {phone}/" if phone else " | Telefony: wyłączone")


def create_app(settings: Settings, tunnel: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        models = await asyncio.to_thread(discover, settings)
        for k, v in models.items():
            log.info("Model %-10s %s %s", k, "OK " if v.ok else "BRAK", v.path or v.error)
        memory = MemoryStore(settings.db_file(), settings.memory.chronicle_limit,
                             settings.memory.npc_history_limit, settings.memory.turn_history_limit)
        await memory.open()
        state = HubState(settings=settings, models=models, memory=memory, llm=OllamaClient(settings.llm))
        state.server = getattr(app.state, "server", None)
        state.games = GameRegistry(settings)
        state.net = NetMonitor()
        state.net.refresh(detect_lan_ipv4())   # w tle: typ sieci i zapora (telefony)
        found = await asyncio.to_thread(state.games.scan, True)
        log.info("Gry: %d wykrytych%s", len(found), (" (" + ", ".join(found) + ")") if found else "")
        state.rescan = lambda: _rescan_models(state)
        state.refresh_models = lambda: _rescan_models(state, deep=False)
        app.state.hub = state
        loader = asyncio.create_task(_load_engines(state))
        state.updates = UpdateChecker()
        updater = asyncio.create_task(_check_game_updates(state)) if settings.games.check_updates else None
        state.selfupdate = SelfUpdater(settings.update.repo)
        if state.server is not None:   # tryb konsoli: zamknięcie = zatrzymanie serwera (okno aplikacji podmienia to na swoje)
            state.quit = lambda: setattr(state.server, "should_exit", True)
        state.selfupdate.quit = lambda: state.quit() if state.quit else None
        hub_updater = asyncio.create_task(_check_hub_update(state)) if settings.update.check else None
        if tunnel or settings.tunnel.enabled:
            state.tunnel = Tunnel(settings.tunnel, settings.server.port)
            await state.tunnel.start()
        try:
            yield
        finally:
            loader.cancel()
            if updater is not None:
                updater.cancel()
            if hub_updater is not None:
                hub_updater.cancel()
            if state.setup is not None and getattr(state.setup, "ollama_proc", None) is not None:
                from .ollama_proc import stop_ollama
                stop_ollama(state.setup.ollama_proc)   # Ollama uruchomiona przez kreator
            if state.tunnel:
                await state.tunnel.stop()
            await state.llm.close()
            await memory.close()

    app = FastAPI(title="ai-game-hub", version=__version__, lifespan=lifespan,
                  description="Lokalny serwer AI (STT + LLM + pamięć + TTS) dla gier. Zobacz API_CONTRACT.md.")
    sec = settings.security
    _protected_docs_paths = {"/playground", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}

    @app.middleware("http")
    async def guard_external_docs(request: Request, call_next):
        host = request.client.host if request.client else None
        if sec.lan_only and not is_private_or_loopback(host, request.headers):
            return JSONResponse(status_code=403, content={"detail": "Dostęp dozwolony wyłącznie z sieci lokalnej."})
        if request.url.path in _protected_docs_paths:
            if external_docs_blocked(settings, host, request.headers, request.query_params.get("api_key")):
                return JSONResponse(status_code=401, content={"detail": "Wymagany klucz API (X-API-Key lub ?api_key=)."})
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware, allow_origins=sec.cors_origins, allow_origin_regex=sec.cors_origin_regex,
        allow_methods=["*"], allow_headers=["*"],
        expose_headers=["X-TTS-ms", "X-Sample-Rate", "X-Voice-Id", "X-Audio-Duration-ms"])
    app.include_router(rest.router)
    app.include_router(games_api.router)
    app.include_router(setup_api.router)
    app.include_router(rest.api)
    app.include_router(ws.router)
    return app
