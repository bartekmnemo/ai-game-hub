"""Endpointy REST."""
from __future__ import annotations

import asyncio
import base64
import os
import time
from typing import Any, Optional

import psutil
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from ..audio import MIME, AudioDecodeError, decode_to_mono16k, encode
from ..config import resource_dir
from ..version import __version__
from ..engines.llm import LlmError
from ..engines.splitter import SentenceSplitter
from ..engines.stt import EmptyAudioError
from ..engines.tts import VoiceNotFound
from ..pipeline import ms_since, run_turn
from ..judge import run_judge
from ..schemas import (ChronicleEntry, JudgeRequest, MoodUpdate, NpcStateUpdate, PlayerUpdate, ScoreChanges, TtsRequest,
                       TurnConfig)
from ..security import has_valid_api_key, is_external, is_private_or_loopback, require_admin, require_api_key
from ..state import HubState
from ..tls import ensure_tls_cert, phone_base_url, resolve_tls_files

MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_TTS_TEXT_CHARS = 4000
MAX_USER_TEXT_CHARS = 8000
MAX_SYSTEM_PROMPT_CHARS = 16000
MAX_CHRONICLE_TEXT_CHARS = 2000

router = APIRouter()
api = APIRouter(dependencies=[Depends(require_api_key)])


def hub(request: Request) -> HubState:
    return request.app.state.hub


def gpu_info() -> Optional[dict]:
    try:
        import pynvml

        pynvml.nvmlInit()
        h = pynvml.nvmlDeviceGetHandleByIndex(0)
        mem = pynvml.nvmlDeviceGetMemoryInfo(h)
        name = pynvml.nvmlDeviceGetName(h)
        return {"name": name if isinstance(name, str) else name.decode(),
                "vram_used_mb": mem.used // 1_048_576, "vram_total_mb": mem.total // 1_048_576,
                "vram_free_mb": mem.free // 1_048_576}
    except Exception:
        return None


_OLLAMA_HINTS: dict = {"at": 0.0, "value": None}


def _ollama_env_hints() -> dict:
    """Stan przyspieszenia Ollamy; liczony najwyżej raz na 30 s (/health odpytywane jest często)."""
    if _OLLAMA_HINTS["value"] is None or time.time() - _OLLAMA_HINTS["at"] > 30:
        _OLLAMA_HINTS["value"], _OLLAMA_HINTS["at"] = _ollama_env_now(), time.time()
    return _OLLAMA_HINTS["value"]


def _ollama_env_now() -> dict:
    def env(name: str) -> Optional[str]:
        v = os.environ.get(name)
        if v is None:
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                    v = str(winreg.QueryValueEx(k, name)[0])
            except Exception:
                v = None
        return v

    def good(fa: Optional[str], kv: Optional[str]) -> bool:
        return str(fa).lower() in ("1", "true") and kv == "q8_0"

    fa, kv = env("OLLAMA_FLASH_ATTENTION"), env("OLLAMA_KV_CACHE_TYPE")
    # To, z czym Ollama naprawdę działa: zmienne działającego procesu „ollama serve” (ten sam użytkownik, tylko odczyt).
    # Zapisane w Windows zmienne działają dopiero po ponownym uruchomieniu Ollamy.
    running = None
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() in ("ollama.exe", "ollama"):
            try:
                e = p.environ()
            except (psutil.Error, OSError):
                continue
            running = good(e.get("OLLAMA_FLASH_ATTENTION"), e.get("OLLAMA_KV_CACHE_TYPE"))
            if running:
                break
    saved = good(fa, kv)
    return {"OLLAMA_FLASH_ATTENTION": fa, "OLLAMA_KV_CACHE_TYPE": kv, "saved": saved, "running": running,
            "ok": running if running is not None else saved}


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    h = hub(request)
    proc = psutil.Process()
    vm = psutil.virtual_memory()
    llm_cli = h.llm
    is_llama = getattr(llm_cli, "backend", "ollama") == "llamacpp"
    ollama: dict[str, Any] = {"backend": llm_cli.backend,
                              "url": h.settings.llm.llamacpp_url if is_llama else h.settings.llm.ollama_url}
    try:
        ollama["version"] = await llm_cli.version(strict=True, timeout_s=1.2)
        models_res, loaded_res = await asyncio.gather(
            llm_cli.list_models(timeout_s=2.0),
            llm_cli.loaded_models(timeout_s=2.0),
        )
        ollama["models"] = models_res
        ollama["loaded"] = loaded_res
        ollama["reachable"] = True
    except Exception as e:
        ollama["reachable"] = False
        ollama["error"] = str(e) or type(e).__name__
    names = [m["name"] for m in ollama.get("models", [])]
    llm_ok = ollama.get("reachable") and llm_cli.model_name in names
    stt_ok = bool(h.stt and h.stt.ready)
    tts_ok = bool(h.tts and h.tts.ready)
    if stt_ok and tts_ok and llm_ok and llm_cli.warm:
        status = "ok"
    elif h.loading:
        status = "starting"
    else:
        status = "degraded"
    host = request.client.host if request.client else None
    external = is_external(host, request.headers)
    has_key = has_valid_api_key(h.settings, request.headers, request.query_params.get("api_key"))
    if h.settings.security.redact_external_health and external and not has_key:
        return {
            "status": status,
            "uptime_s": int(time.time() - h.started_at),
            "engines": {
                "stt": {"ready": stt_ok},
                "tts": {"ready": tts_ok, "default_voice": h.tts.default_voice() if tts_ok else None},
                "llm": {"ready": bool(llm_ok), "warm": llm_cli.warm},
            },
            "voices": h.tts.voices() if tts_ok else [],
            "redacted": True,
        }
    return {
        "status": status,
        "version": __version__,
        "uptime_s": int(time.time() - h.started_at),
        "engines": {
            "stt": {"ready": stt_ok, "engine": h.stt.name if h.stt else None, "vad": h.stt.vad_active if h.stt else False,
                    "fallback_uses": h.stt.fallback_uses if h.stt else 0, "load_ms": h.stt.load_ms if h.stt else None},
            "tts": {"ready": tts_ok, "engine": h.settings.tts.engine, "fallback": h.settings.tts.fallback if (tts_ok and any(v["engine"] == "piper" for v in h.tts.voices())) else None,
                    "default_voice": h.tts.default_voice() if tts_ok else None, "load_ms": h.tts.load_ms if h.tts else None},
            "llm": {"ready": bool(llm_ok), "warm": llm_cli.warm, "model": llm_cli.model_name,
                    "backend": llm_cli.backend, "fallback_reason": h.llm_fallback,
                    "fallback_kind": h.llm_fallback_kind, "vision": bool(getattr(llm_cli, "vision", False)),
                    "reasoning_effort": h.settings.llm.reasoning_effort if is_llama else None,
                    "think_default": h.settings.llm.think, "num_ctx": h.settings.llm.num_ctx,
                    "allow_runtime_model_switch": h.settings.llm.allow_runtime_model_switch and not is_llama,
                    "queue_waiting": llm_cli.waiting, "warmup_ms": llm_cli.warmup_ms},
        },
        "voices": h.tts.voices() if tts_ok else [],
        "voice_presets": h.tts.presets() if tts_ok else [],
        "models": {k: v.as_dict() for k, v in h.models.items()},
        "llm_server": ollama,
        "ollama": ollama,   # dawna nazwa pola (zgodność wstecz): opis aktywnego serwera LLM
        "ollama_env": None if is_llama else _ollama_env_hints(),
        "resources": {
            "hub_ram_mb": proc.memory_info().rss // 1_048_576,
            "system_ram_used_mb": (vm.total - vm.available) // 1_048_576,
            "system_ram_total_mb": vm.total // 1_048_576,
            "gpu": gpu_info(),
        },
        "tunnel": {"enabled": h.tunnel is not None, "url": h.tunnel.url if h.tunnel else None,
                   "error": h.tunnel.error if h.tunnel else None},
        "tls": {"enabled": bool(h.settings.server.tls)},
        "phones": {"active": h.phones_active, "url": phone_base_url(h.settings, h.phones_active), "error": h.phones_error},
        "errors": h.errors,
        "model_scan": h.model_scan,
    }


@router.get("/tls/cert.pem", include_in_schema=False)
async def tls_cert_download(request: Request) -> FileResponse:
    h = hub(request)
    host = request.client.host if request.client else None
    if not is_private_or_loopback(host, request.headers):
        raise HTTPException(403, "Certyfikat dostępny wyłącznie w sieci lokalnej.")
    files = resolve_tls_files(h.settings) or (ensure_tls_cert() if h.phones_active else None)
    if not files or not files[0].exists():
        raise HTTPException(404, "Lokalny TLS nie jest włączony.")
    return FileResponse(files[0], media_type="application/x-pem-file", filename="ai-game-hub-cert.pem")


@router.get("/playground", include_in_schema=False)
async def playground() -> FileResponse:
    return FileResponse(resource_dir() / "hub" / "static" / "playground.html", media_type="text/html")




# ---------------- STT ----------------
@api.post("/api/stt")
async def stt(request: Request, pcm_rate: Optional[int] = Query(None, description="Surowe PCM s16le mono - podaj częstotliwość"),
              engine: Optional[str] = Query(None, description="Wymuś silnik: parakeet | whisper (testy)"),
              hint: Optional[str] = Query(None, max_length=400,
                                          description="Słowa z gry: imiona, nazwy (podpowiedź dla Whispera)")) -> dict:
    h = hub(request)
    if not (h.stt and h.stt.ready):
        raise HTTPException(503, "STT nie jest gotowy.")
    clen = request.headers.get("content-length")
    if clen and clen.isdigit() and int(clen) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Nagranie przekracza 25 MB.")
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/form-data"):
        form = await request.form()
        f = next((v for v in form.values() if hasattr(v, "read")), None)
        if f is None:
            raise HTTPException(400, "Brak pliku audio w formularzu.")
        data = await f.read()
    else:
        data = await request.body()
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Nagranie przekracza 25 MB.")
    t0 = time.perf_counter()
    try:
        x = await asyncio.to_thread(decode_to_mono16k, data, pcm_rate)
        text = await asyncio.to_thread(h.stt.transcribe, x, engine, hint)
    except AudioDecodeError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except EmptyAudioError as e:
        return JSONResponse(status_code=422, content={"error": "empty_audio", "message": str(e), "ms": ms_since(t0)})
    return {"text": text, "ms": ms_since(t0), "audio_s": round(x.size / 16000, 2), "engine": engine or h.settings.stt.engine}


# ---------------- TTS ----------------
@api.post("/api/tts")
async def tts(request: Request, body: TtsRequest) -> Response:
    h = hub(request)
    if not (h.tts and h.tts.ready):
        raise HTTPException(503, "TTS nie jest gotowy.")
    if len(body.text) > MAX_TTS_TEXT_CHARS:
        raise HTTPException(400, f"Pole text przekracza limit {MAX_TTS_TEXT_CHARS} znaków.")
    fmt = body.audio_format or h.settings.tts.default_format
    t0 = time.perf_counter()
    try:
        voice = body.voice_id or h.tts.default_voice()
        h.tts.resolve_voice(voice)
        sp = SentenceSplitter(first_min_chars=40, min_chars=40, max_chars=300, first_soft_min=None)
        parts = sp.feed(body.text + " ") + sp.flush()
        import numpy as np

        chunks, rate = [], 44100
        for p in parts:
            wav, rate = await asyncio.to_thread(h.tts.synthesize, p, voice, body.speed, body.steps, body.pitch)
            chunks.append(wav)
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        data = await asyncio.to_thread(encode, audio, rate, fmt)
    except VoiceNotFound as e:
        raise HTTPException(400, str(e))
    return Response(content=data, media_type=MIME[fmt], headers={
        "X-TTS-ms": str(ms_since(t0)), "X-Sample-Rate": str(rate), "X-Voice-Id": voice,
        "X-Audio-Duration-ms": str(int(audio.size / rate * 1000)) if rate else "0",
        "Access-Control-Expose-Headers": "X-TTS-ms, X-Sample-Rate, X-Voice-Id, X-Audio-Duration-ms"})


@api.get("/api/voices")
async def voices(request: Request) -> dict:
    h = hub(request)
    if not (h.tts and h.tts.ready):
        raise HTTPException(503, "TTS nie jest gotowy.")
    return {"voices": h.tts.voices(), "presets": h.tts.presets(), "default_voice": h.tts.default_voice(),
            "syntax": {"blend": "F2:0.7+F4:0.3", "piper": "piper:gosia", "pitch_range": [0.7, 1.4]}}


# ---------------- NPC turn (bez strumienia) ----------------
@api.post("/api/npc/turn")
async def npc_turn(request: Request, cfg: TurnConfig) -> dict:
    h = hub(request)
    if not cfg.user_text or not cfg.user_text.strip():
        raise HTTPException(400, "Pole user_text jest wymagane.")
    if len(cfg.user_text) > MAX_USER_TEXT_CHARS:
        raise HTTPException(400, f"Pole user_text przekracza limit {MAX_USER_TEXT_CHARS} znaków.")
    if len(cfg.system_prompt) > MAX_SYSTEM_PROMPT_CHARS:
        raise HTTPException(400, f"Pole system_prompt przekracza limit {MAX_SYSTEM_PROMPT_CHARS} znaków.")
    want_audio = bool(cfg.voice_id) and cfg.tts and h.tts is not None and h.tts.ready
    audio_parts: list[bytes] = []
    audio_meta: list[dict] = []
    fmt = cfg.audio_format or "wav"

    async def emit(_: dict) -> None:
        return None

    async def emit_audio(meta: dict, data: bytes) -> None:
        audio_meta.append(meta)
        audio_parts.append(data)

    # przy jednym pliku wynikowym sklejamy surowe próbki, więc zbieramy WAV i kodujemy na końcu
    cfg_local = cfg.model_copy(update={"audio_format": "wav"})
    t0 = time.perf_counter()
    try:
        out = await run_turn(h, cfg_local, cfg.user_text.strip(), t0, emit, emit_audio if want_audio else None)
    except LlmError as e:
        raise HTTPException(502, str(e))
    except (VoiceNotFound, ValueError) as e:
        raise HTTPException(400, str(e))
    res = dict(out["result"])
    res.pop("event", None)
    res["total_ms"] = out["total_ms"]
    if out.get("judge"):
        res["judge"] = {k: v for k, v in out["judge"].items() if k != "event"}
    if want_audio and audio_parts:
        import io
        import wave

        import numpy as np

        pcm, rate = [], audio_meta[0]["sample_rate"]
        for blob in audio_parts:
            with wave.open(io.BytesIO(blob)) as w:
                pcm.append(np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0)
        data = await asyncio.to_thread(encode, np.concatenate(pcm), rate, fmt)
        res["audio_b64"] = base64.b64encode(data).decode()
        res["audio_format"] = fmt
        res["first_audio_ms"] = out["tts"]["first_audio_ms"]
        res["total_ms"] = ms_since(t0)
    return res


# ---------------- pamięć ----------------
@api.get("/api/memory/{game_id}/{session_id}")
async def memory_get(request: Request, game_id: str, session_id: str) -> dict:
    return await hub(request).memory.dump(game_id, session_id)


@api.delete("/api/memory/{game_id}/{session_id}")
async def memory_reset(request: Request, game_id: str, session_id: str,
                       npc_id: Optional[str] = None, turn_id: Optional[str] = None) -> dict:
    return {"deleted": await hub(request).memory.reset(game_id, session_id, npc_id, turn_id)}


@api.post("/api/memory/{game_id}/{session_id}/chronicle")
async def chronicle_add(request: Request, game_id: str, session_id: str, entry: ChronicleEntry) -> dict:
    if not entry.text.strip():
        raise HTTPException(400, "Pusty wpis kroniki.")
    if len(entry.text) > MAX_CHRONICLE_TEXT_CHARS:
        raise HTTPException(400, f"Wpis kroniki przekracza limit {MAX_CHRONICLE_TEXT_CHARS} znaków.")
    cid = await hub(request).memory.add_chronicle(game_id, session_id, entry.text, entry.source, entry.npc_id, entry.turn_id)
    return {"id": cid}


@api.put("/api/memory/{game_id}/{session_id}/npc/{npc_id}")
async def npc_state_set(request: Request, game_id: str, session_id: str, npc_id: str, body: NpcStateUpdate) -> dict:
    return await hub(request).memory.set_npc_state(game_id, session_id, npc_id, body.summary, body.world_context)


@api.put("/api/memory/{game_id}/{session_id}/npc/{npc_id}/mood")
async def npc_mood_set(request: Request, game_id: str, session_id: str, npc_id: str, body: MoodUpdate,
                       player_id: str = "") -> dict:
    """Stan NPC wobec gracza (np. złość) ustawiany przez grę; ?player_id= albo wspólny dla wszystkich."""
    return await hub(request).memory.set_mood(game_id, session_id, npc_id, player_id, body.values, body.replace)


# ---------------- punkty i sędzia ----------------
@api.get("/api/scores/{game_id}/{session_id}")
async def scores_get(request: Request, game_id: str, session_id: str, history: int = 50) -> dict:
    m = hub(request).memory
    return {"players": await m.get_players(game_id, session_id), "history": await m.score_history(game_id, session_id, history)}


@api.post("/api/scores/{game_id}/{session_id}")
async def scores_change(request: Request, game_id: str, session_id: str, body: ScoreChanges) -> dict:
    """Zmiany punktów od gry (jej własne zasady, premie, kary)."""
    m = hub(request).memory
    applied = await m.apply_score_changes(game_id, session_id, [c.model_dump() for c in body.changes], "game",
                                          body.npc_id, body.turn_id)
    return {"changes": applied, "players": await m.get_players(game_id, session_id)}


@api.put("/api/scores/{game_id}/{session_id}/{player_id}")
async def player_set(request: Request, game_id: str, session_id: str, player_id: str, body: PlayerUpdate) -> dict:
    """Rejestracja gracza (imię) albo ustawienie wyniku wprost."""
    return await hub(request).memory.set_player(game_id, session_id, player_id, body.score, body.name, body.reason)


@api.post("/api/judge")
async def judge(request: Request, body: JudgeRequest) -> dict:
    """Ocena na żądanie - najczęściej na koniec dialogu (scope=dialog)."""
    try:
        res = await run_judge(hub(request), body, game_id=body.game_id, session_id=body.session_id, npc_id=body.npc_id,
                              turn_id=body.turn_id, memory_mode=body.memory_mode, transcript=body.transcript)
    except LlmError as e:
        raise HTTPException(502, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    res.pop("event", None)
    return res


# ---------------- admin ----------------
@router.post("/admin/shutdown", dependencies=[Depends(require_admin)])
async def admin_shutdown(request: Request) -> dict:
    h = hub(request)
    if h.server is not None:
        asyncio.get_running_loop().call_later(0.3, setattr, h.server, "should_exit", True)
    return {"ok": True, "message": "Hub zostanie zamknięty."}
