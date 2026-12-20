"""Konfiguracja Huba: config.yaml -> modele Pydantic."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field

ThinkValue = Union[bool, Literal["low", "medium", "high"]]


def base_dir() -> Path:
    """Folder aplikacji: obok exe (PyInstaller) albo korzeń projektu."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_DIR_NAME = "AI Game Hub"


def is_portable() -> bool:
    """Wersja przenośna trzyma dane obok exe: plik portable.txt albo folder data/ z wcześniejszych wersji."""
    root = base_dir()
    return (root / "portable.txt").exists() or (root / "data").is_dir()


def home_dir() -> Path:
    """Folder na pliki tego użytkownika: data/, logs/, config.local.yaml i games/.

    - AIGH_HOME (zmienna środowiskowa) - wymuszony folder (testy, kilka profili),
    - tryb deweloperski i wersja przenośna - folder aplikacji (jak dotąd),
    - wersja zainstalowana (np. w Program Files) - %LOCALAPPDATA%\\AI Game Hub.
    """
    forced = os.environ.get("AIGH_HOME")
    if forced:
        p = Path(forced)
    elif not getattr(sys, "frozen", False) or is_portable():
        p = base_dir()
    else:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        p = Path(local) / APP_DIR_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def resource_dir() -> Path:
    """Folder z plikami wbudowanymi w paczkę (static/)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", base_dir()))
    return Path(__file__).resolve().parent.parent


class AdminCfg(BaseModel):
    enabled: bool = False
    admin_key: Optional[str] = None


class ServerCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "info"
    tls: bool = False
    tls_certfile: Optional[str] = None
    tls_keyfile: Optional[str] = None
    phones: bool = True       # drugi nasłuch HTTPS w sieci Wi-Fi dla telefonów (mikrofon wymaga HTTPS)
    phone_port: int = 8001


class SecurityCfg(BaseModel):
    api_key: Optional[str] = None
    require_key_for_localhost: bool = False
    restrict_docs_and_playground_externally: bool = True
    redact_external_health: bool = True
    lan_only: bool = False
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost", "http://127.0.0.1"])
    cors_origin_regex: Optional[str] = None
    admin: AdminCfg = Field(default_factory=AdminCfg)


class ModelsCfg(BaseModel):
    parakeet_dir: Optional[str] = None
    silero_vad_dir: Optional[str] = None
    supertonic_dir: Optional[str] = None
    piper_dir: Optional[str] = None
    whisper_dir: Optional[str] = None
    llm_gguf_dir: Optional[str] = None       # folder z plikiem GGUF modelu (llm.gguf_pattern), czytany na miejscu
    llama_server_dir: Optional[str] = None   # folder z llama-server.exe (llama.cpp z CUDA)
    extra_search_roots: list[str] = Field(default_factory=list)


class SttCfg(BaseModel):
    engine: Literal["parakeet", "whisper"] = "parakeet"
    fallback: Optional[Literal["parakeet", "whisper"]] = "whisper"  # ładowany dopiero przy awarii
    whisper_device: Literal["auto", "cpu", "cuda"] = "auto"
    whisper_compute_type: Optional[str] = None  # domyślnie int8 (cpu) / float16 (cuda)
    whisper_language: str = "pl"
    threads: int = 8
    cpu_affinity: Optional[str] = None
    use_vad: bool = True
    min_speech_ms: int = 250
    # Podpowiedź dla Whispera: słownictwo, jakiego ma się spodziewać (przekleństwa pisane bez gwiazdek -
    # inaczej Whisper „grzecznie” je pomija albo zmienia). Lista, nie zdania: na szumie Whisper potrafi
    # powtórzyć podpowiedź, a listę filtr zmyśleń rozpozna bez ryzyka wycięcia prawdziwej wypowiedzi.
    whisper_prompt: Optional[str] = (
        "Potoczna rozmowa w grze, przekleństwa pisane wprost: kurwa, chuj, pierdolić, spierdalaj, "
        "jebać, zajebisty, wkurwiać, skurwysyn, pizda, gówno, dupa, cholera.")
    hallucination_filter: bool = True   # wyrzuca „Dziękuję za obejrzenie”, „Napisy wykonane przez…” itp.


class VoicePreset(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True)  # "age: 50" w YAML też jest OK

    voice: str                      # 'F2' | 'F2:0.7+F4:0.3' | 'piper:gosia'
    pitch: Optional[float] = None   # <1 niższy/starszy, >1 wyższy/młodszy (0.7-1.4)
    speed: Optional[float] = None
    gender: Optional[str] = None
    age: Optional[str] = None
    description: Optional[str] = None


class TtsCfg(BaseModel):
    engine: Literal["supertonic", "piper"] = "supertonic"
    fallback: Optional[Literal["piper"]] = "piper"
    default_voice: str = "M1"
    lang: str = "pl"
    steps: int = 5
    speed: float = 1.05
    threads: int = 8
    cpu_affinity: Optional[str] = None
    default_format: Literal["wav", "ogg", "mp3"] = "wav"
    presets: dict[str, VoicePreset] = Field(default_factory=dict)


class LlmCfg(BaseModel):
    # llamacpp: Hub sam uruchamia llama-server z plikiem GGUF (domyślnie Muse Glimmer 1.5 30B);
    # ollama: model z Ollamy (`model`). Gdy llama-server nie wystartuje, Hub przechodzi na Ollamę.
    backend: Literal["llamacpp", "ollama"] = "llamacpp"
    fallback_to_ollama: bool = True
    gguf_pattern: str = "Muse-Glimmer-1.5-30B*.gguf"   # plik modelu (pliki mmproj-* są pomijane)
    gguf_alias: str = "muse-glimmer-1.5-30b"
    llamacpp_url: str = "http://127.0.0.1:8090"
    kv_cache_type: str = "q8_0"
    # Muse zawsze rozumuje przed odpowiedzią; szablon czatu domyślnie bierze najwyższy poziom (xhigh),
    # dlatego Hub wysyła go jawnie. think=false -> ten poziom, think=true -> "high".
    reasoning_effort: Literal["low", "medium", "high", "xhigh"] = "low"
    reasoning_reserve: int = 1024     # tyle tokenów ponad num_predict zostaje na rozumowanie
    llamacpp_args: list[str] = Field(default_factory=list)   # dodatkowe argumenty llama-server
    # Wizja (opcja, domyślnie wyłączona): llama-server ładuje projektor obrazu (mmproj) na procesor, więc nie zabiera
    # VRAM; gra może wtedy dołączyć do tury obrazek (TurnConfig.image). Koszt: ok. 4 s na turę z obrazkiem 384 px.
    vision: bool = False
    mmproj_pattern: str = "mmproj-Muse-Glimmer-1.5-30B*.gguf"
    load_timeout_s: float = 240
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "baytout3/gemma4-12b-qat-uncensored-hauhaucs-balanced:q4_k_m"   # model Ollamy (zapasowy)
    allow_runtime_model_switch: bool = False
    think: ThinkValue = False
    num_ctx: int = 16384
    keep_alive: Union[int, str] = -1
    warmup: bool = True
    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 64
    min_p: Optional[float] = None
    repeat_penalty: Optional[float] = None
    num_predict: int = 400
    timeout_s: float = 120


class MemoryCfg(BaseModel):
    db_path: str = "data/hub.sqlite"
    chronicle_limit: int = 30
    npc_history_limit: int = 12
    turn_history_limit: int = 12
    npc_auto_summary: bool = True     # starsze wymiany z NPC są streszczane przez LLM do pola summary
    npc_summary_batch: int = 6        # ile wymian ponad limit uzbierać przed streszczeniem


class TunnelCfg(BaseModel):
    enabled: bool = False
    cloudflared_path: Optional[str] = None
    webhook_url: Optional[str] = None
    webhook_secret: Optional[str] = None


class GamesCfg(BaseModel):
    enabled: bool = True
    dirs: list[str] = Field(default_factory=list)   # dodatkowe foldery z grami (poza games/ obok Huba)
    # repozytoria GitHub („autor/repo”), które Hub może zainstalować; tylko te - żadnych innych linków
    github: list[str] = Field(default_factory=list)
    check_updates: bool = True   # przy starcie, co 30 min i po powrocie do okna pytaj GitHuba o nowe wersje gier (bez pobierania)


class UpdateCfg(BaseModel):
    check: bool = True   # przy starcie, co godzinę i po powrocie do okna pytaj GitHuba o nową wersję Huba (bez pobierania)
    repo: str = "bartekmnemo/ai-game-hub"   # wydania (Releases) z instalatorem AI-Game-Hub-Setup-X.Y.Z.exe


class Settings(BaseModel):
    server: ServerCfg = Field(default_factory=ServerCfg)
    security: SecurityCfg = Field(default_factory=SecurityCfg)
    models: ModelsCfg = Field(default_factory=ModelsCfg)
    stt: SttCfg = Field(default_factory=SttCfg)
    tts: TtsCfg = Field(default_factory=TtsCfg)
    llm: LlmCfg = Field(default_factory=LlmCfg)
    memory: MemoryCfg = Field(default_factory=MemoryCfg)
    tunnel: TunnelCfg = Field(default_factory=TunnelCfg)
    games: GamesCfg = Field(default_factory=GamesCfg)
    update: UpdateCfg = Field(default_factory=UpdateCfg)

    def db_file(self) -> Path:
        p = Path(self.memory.db_path)
        return p if p.is_absolute() else home_dir() / p


def config_path() -> Path:
    return base_dir() / "config.yaml"


def local_config_path() -> Path:
    """Nadpisania dla tego komputera (ścieżki modeli, rdzenie CPU...). Nie trafia do repozytorium."""
    return home_dir() / "config.local.yaml"


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_settings(path: Optional[Path] = None) -> Settings:
    p = path or config_path()
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    local = p.with_name("config.local.yaml") if path else local_config_path()
    if local.exists():
        data = _deep_merge(data, yaml.safe_load(local.read_text(encoding="utf-8")) or {})
    return Settings.model_validate(data)


def save_local_settings(patch: dict, path: Optional[Path] = None) -> Path:
    """Scala `patch` z config.local.yaml (np. {"server": {"phones": False}}) i zapisuje plik."""
    p = path or local_config_path()
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    data = _deep_merge(data, patch)
    p.write_text("# Ustawienia tylko dla tego komputera - nadpisują config.yaml, nie trafiają do repozytorium.\n"
                 + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return p


def save_model_paths(paths: dict[str, Optional[str]], path: Optional[Path] = None) -> Path:
    """Wpisuje wykryte ścieżki modeli do config.local.yaml (config.yaml zostaje uniwersalny)."""
    p = path or local_config_path()
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    models = data.setdefault("models", {})
    models.update({k: v for k, v in paths.items() if v})
    p.write_text("# Ustawienia tylko dla tego komputera - nadpisują config.yaml, nie trafiają do repozytorium.\n"
                 + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return p


DEFAULT_LAN_CORS_REGEX = (
    r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+)(:\d+)?$"
    r"|^https://([a-z0-9-]+\.)*pages\.dev$"
    r"|^https://([a-z0-9-]+\.)*workers\.dev$"
)


def save_security_settings(
    *,
    api_key: Optional[str],
    lan_only: bool = True,
    cors_origin_regex: Optional[str] = None,
    path: Optional[Path] = None,
) -> Path:
    """Zapisuje ustawienia bezpieczeństwa (api_key, lan_only) do config.local.yaml bez nadpisywania reszty pliku."""
    p = path or local_config_path()
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    sec = data.setdefault("security", {})
    sec["api_key"] = api_key
    sec["lan_only"] = bool(lan_only)
    if cors_origin_regex is not None:
        sec["cors_origin_regex"] = cors_origin_regex
    elif "cors_origin_regex" not in sec:
        sec["cors_origin_regex"] = DEFAULT_LAN_CORS_REGEX
    admin = sec.setdefault("admin", {})
    admin.setdefault("enabled", False)
    p.write_text("# Ustawienia tylko dla tego komputera - nadpisują config.yaml, nie trafiają do repozytorium.\n"
                 + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return p
