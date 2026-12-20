"""Modele żądań API (Pydantic v2)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from .config import ThinkValue
from .memory.store import MemoryMode


class JudgeConfig(BaseModel):
    """Sędzia: osobne wywołanie LLM (zwykle z myśleniem), które przyznaje/odbiera punkty graczom.
    Hub nie zna zasad żadnej gry - dostaje je w `rules`."""

    rules: str = Field(..., description="Zasady punktacji tej gry (prompt sędziego)")
    players: Optional[list[str]] = Field(None, description="Kogo wolno oceniać; null = gracze z tablicy + bieżący gracz")
    scope: Literal["turn", "dialog"] = Field("turn", description="turn: ostatnia wymiana, dialog: cała rozmowa (turn_id / npc_id)")
    context_messages: int = Field(10, ge=0, le=60, description="scope=turn: ile wcześniejszych wiadomości sędzia widzi jako kontekst "
                                                              "(powtórki, nawiązania); 0 = tylko ostatnia wymiana")
    think: ThinkValue = "low"
    think_budget_ms: Optional[int] = Field(5000, ge=0, description="Limit myślenia sędziego; po nim werdykt od razu (0/null = bez limitu)")
    min_delta: int = -5
    max_delta: int = 5
    show_scores: bool = Field(True, description="Sędzia widzi aktualną tablicę wyników (punktacja zależna)")
    extra_properties: Optional[dict[str, Any]] = Field(
        None, description="Dodatkowe pola JSON od sędziego, np. {\"przekonany\": {\"type\": \"boolean\"}}")
    apply: bool = Field(True, description="false = tylko propozycja, bez zapisu punktów")
    options: Optional[dict[str, Any]] = None
    stream_thinking: bool = False


class TurnConfig(BaseModel):
    """Wspólna konfiguracja tury NPC (REST /api/npc/turn, WS /ws/text-turn, WS /ws/voice-turn)."""

    game_id: str = "default"
    session_id: str = "default"
    npc_id: Optional[str] = None
    turn_id: Optional[str] = Field(None, description="session_chronicle: ta sama rozmowa = ten sam turn_id")
    player_id: Optional[str] = Field(None, description="Kto mówi (gry wieloosobowe); trafia do historii i tablicy wyników")
    player_name: Optional[str] = Field(None, description="Imię gracza widoczne dla NPC i sędziego")
    show_scores_to_npc: bool = Field(False, description="NPC widzi aktualną punktację graczy w kontekście")
    state_fields: Optional[list[str]] = Field(
        None, description="Pola JSON zapamiętywane jako stan NPC wobec gracza (np. ['zlosc', 'przekonany']) "
                          "i podawane NPC w kolejnej turze")
    judge: Optional[JudgeConfig] = Field(None, description="Ocena punktowa po odpowiedzi NPC (zdarzenia judging/score_update)")
    system_prompt: str = ""
    user_text: Optional[str] = None
    memory_mode: MemoryMode = "session_chronicle"
    world_context: Optional[str] = None
    save_memory: bool = True

    # LLM
    json_schema: Optional[dict[str, Any]] = None
    speech_field: Optional[str] = Field(None, description="Pole JSON czytane na głos (domyślnie wykrywane)")
    chronicle_field: str = "notatka_do_kroniki"
    think: Optional[ThinkValue] = Field(None, description="Myślenie modelu: true/false/low/medium/high; null = domyślne z config.yaml")
    model: Optional[str] = None
    options: Optional[dict[str, Any]] = Field(None, description="Nadpisanie temperature, top_p, top_k, min_p, num_predict...")
    stream_tokens: bool = False
    stream_thinking: bool = False

    # TTS
    tts: bool = True
    voice_id: Optional[str] = Field(None, description="F1..F5, M1..M5, mieszanka 'F2:0.7+F4:0.3', 'piper:gosia' albo preset z config.yaml")
    speed: Optional[float] = None
    pitch: Optional[float] = Field(None, ge=0.7, le=1.4, description="<1 niższy/starszy, >1 wyższy/młodszy")
    tts_steps: Optional[int] = Field(None, ge=1, le=32)
    audio_format: Optional[Literal["wav", "ogg", "mp3"]] = None

    # Voice-turn
    input_format: Literal["auto", "pcm16"] = "auto"
    input_sample_rate: int = 16000
    pause_after_transcript: bool = Field(False, description="Hub czeka na {type: continue|abort} po transkrypcji")
    image: Optional[str] = Field(None, max_length=3_000_000, description=(
        "Obrazek do tej tury (JPEG/PNG jako data URL albo czysty base64), np. zrzut ekranu gry. Działa tylko, gdy "
        "/health -> engines.llm.vision = true; inaczej Hub go pomija. Nie trafia do pamięci rozmowy. Zalecane ~384 px szerokości."))
    stt_hint: Optional[str] = Field(None, max_length=400,
                                    description="Słowa z gry ułatwiające rozpoznanie mowy: imiona postaci, nazwy miejsc, "
                                                "zakazane słowa (tylko Whisper)")


class JudgeRequest(JudgeConfig):
    """Ocena na żądanie, np. na koniec dialogu: POST /api/judge albo WS {type: judge}."""

    game_id: str = "default"
    session_id: str = "default"
    npc_id: Optional[str] = None
    turn_id: Optional[str] = None
    memory_mode: MemoryMode = "session_chronicle"
    scope: Literal["turn", "dialog"] = "dialog"
    transcript: Optional[str] = Field(None, description="Własny zapis rozmowy zamiast historii z pamięci Huba")


class MoodUpdate(BaseModel):
    values: dict[str, Any]
    replace: bool = False


class ScoreChange(BaseModel):
    player_id: str
    delta: int
    reason: Optional[str] = None


class ScoreChanges(BaseModel):
    changes: list[ScoreChange]
    npc_id: Optional[str] = None
    turn_id: Optional[str] = None


class PlayerUpdate(BaseModel):
    name: Optional[str] = None
    score: Optional[int] = None
    reason: Optional[str] = None


class TtsRequest(BaseModel):
    text: str
    voice_id: Optional[str] = None
    speed: Optional[float] = None
    pitch: Optional[float] = Field(None, ge=0.7, le=1.4)
    steps: Optional[int] = Field(None, ge=1, le=32)
    audio_format: Optional[Literal["wav", "ogg", "mp3"]] = None


class ChronicleEntry(BaseModel):
    text: str
    npc_id: Optional[str] = None
    turn_id: Optional[str] = None
    source: str = "game"


class NpcStateUpdate(BaseModel):
    summary: Optional[str] = None
    world_context: Optional[str] = None
