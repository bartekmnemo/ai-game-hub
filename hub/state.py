"""Stan aplikacji: ustawienia, silniki, pamięć."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

from .config import Settings
from .discovery import ModelInfo

if TYPE_CHECKING:
    from .engines.llm import LlmClient
    from .engines.stt import SttEngine
    from .engines.tts import TtsEngine
    from .memory.store import MemoryStore
    from .tunnel import Tunnel


@dataclass
class HubState:
    settings: Settings
    models: dict[str, ModelInfo]
    memory: "MemoryStore"
    llm: "LlmClient"         # OllamaClient albo LlamaCppClient (llm.backend)
    stt: Optional["SttEngine"] = None
    tts: Optional["TtsEngine"] = None
    tunnel: Optional["Tunnel"] = None
    games: Any = None   # GameRegistry (gry serwowane pod /games/<id>/)
    net: Any = None     # NetMonitor (typ sieci Windows i zapora - czy telefony dotrą do Huba)
    model_scan: dict = field(default_factory=lambda: {"status": "idle"})   # szukanie modeli na dyskach
    rescan: Any = None  # async () -> None: szuka brakujących modeli i uruchamia brakujące silniki
    restart_llm: Any = None      # async () -> str: ponowny start llama-server z bieżącymi ustawieniami (wizja)
    switch_to_muse: Any = None   # async () -> None: po pobraniu Muse w kreatorze przełącza z Ollamy na llama-server
    refresh_models: Any = None   # async () -> None: to samo bez skanu dysków (np. po pobraniu w kreatorze)
    setup: Any = None   # ModelSetup (kreator modeli: pobieranie w tle)
    installer: Any = None   # GameInstaller (gry z GitHuba)
    updates: Any = None     # UpdateChecker (nowe wersje gier z GitHuba)
    selfupdate: Any = None  # SelfUpdater (nowa wersja samego Huba)
    quit: Any = None        # () -> None: zamyka Huba (okno aplikacji albo serwer w trybie konsoli)
    loading: bool = True
    errors: dict[str, str] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    server: Any = None  # uvicorn.Server (do /admin/shutdown)
    phones_active: bool = False          # działa nasłuch HTTPS dla telefonów (server.phone_port)
    phones_error: Optional[str] = None
    llm_fallback_kind: Optional[str] = None   # failed | missing (Muse niepobrana) | too_small (karta < 16 GB)
    llm_fallback: Optional[str] = None   # powód, gdy llama-server nie wystartował i działa model z Ollamy
