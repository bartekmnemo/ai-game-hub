"""Aplikacja FastAPI: start silników w tle, CORS, routery."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api import games as games_api
from .api import rest, ws
from .config import Settings
from .discovery import discover
from .engines.llm import OllamaClient
from .engines.stt import SttEngine
from .engines.tts import TtsEngine
from .games import GameRegistry
from .memory.store import MemoryStore
from .netcheck import NetMonitor
from .security import external_docs_blocked, is_private_or_loopback
from .state import HubState
from .tls import detect_lan_ipv4, phone_base_url
from .tunnel import Tunnel

log = logging.getLogger("hub")


async def _load_engines(state: HubState) -> None:
    s, m = state.settings, state.models

    async def load_stt() -> None:
        whisper = m["whisper"].path if m["whisper"].ok else None
        if not m["parakeet"].ok and not whisper:
            state.errors["stt"] = m["parakeet"].error or "Brak modelu Parakeet."
            return
        eng = SttEngine(s.stt, m["parakeet"].path if m["parakeet"].ok else None,
                        m["silero_vad"].path if m["silero_vad"].ok else None, whisper)
        try:
            await asyncio.to_thread(eng.load)
            state.stt = eng
        except Exception as e:
            log.exception("STT nie wystartował")
            state.errors["stt"] = str(e)

    async def load_tts() -> None:
        eng = TtsEngine(s.tts, m["supertonic"].path if m["supertonic"].ok else None,
                        m["piper"].path if m["piper"].ok else None)
        try:
            await asyncio.to_thread(eng.load)
            state.tts = eng
        except Exception as e:
            log.exception("TTS nie wystartował")
            state.errors["tts"] = str(e)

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
        app.state.hub = state
        loader = asyncio.create_task(_load_engines(state))
        if tunnel or settings.tunnel.enabled:
            state.tunnel = Tunnel(settings.tunnel, settings.server.port)
            await state.tunnel.start()
        try:
            yield
        finally:
            loader.cancel()
            if state.tunnel:
                await state.tunnel.stop()
            await state.llm.close()
            await memory.close()

    app = FastAPI(title="ai-game-hub", version="1.0.0", lifespan=lifespan,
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
    app.include_router(rest.api)
    app.include_router(ws.router)
    return app
