"""Kreator modeli: /api/setup (stan, sprzęt, rekomendacje) i pobieranie brakujących modeli. Tylko z tego komputera."""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..config import save_local_settings
from ..modelsetup import (PARAKEET, SILERO, SUPERTONIC, WHISPER_TURBO, ModelSetup, free_gb, hardware,
                          hf_cache_dir, llm_choices, ollama_models_dir, recommend_llm, recommend_stt)
from ..ollama_proc import find_ollama_exe, is_ollama_reachable, start_ollama
from ..security import is_external

router = APIRouter()
_HW: dict[str, Any] = {}


def _local_only(request: Request) -> None:
    if is_external(request.client.host if request.client else None, request.headers):
        raise HTTPException(403, "Dostępne tylko na komputerze z Hubem.")


def _setup(request: Request) -> ModelSetup:
    h = request.app.state.hub
    if getattr(h, "setup", None) is None:
        h.setup = ModelSetup(h.settings.llm.ollama_url)
    return h.setup


def _hw() -> dict[str, Any]:
    if not _HW:
        _HW.update(hardware())
    return _HW


def _same_model(a: str, b: str) -> bool:
    norm = lambda n: n if ":" in n else f"{n}:latest"   # noqa: E731
    return norm(a) == norm(b)


async def _ollama_models(h) -> Optional[list[dict]]:
    try:
        return await h.llm.list_models(timeout_s=3.0)
    except Exception:
        return None


@router.get("/api/setup")
async def setup_state(request: Request) -> dict[str, Any]:
    _local_only(request)
    h = request.app.state.hub
    hw = await asyncio.to_thread(_hw)
    st = _setup(request)
    m = h.models
    models = await _ollama_models(h)
    reachable = models is not None
    installed = [x["name"] for x in (models or [])]
    exe = find_ollama_exe()
    cur = h.settings.llm.model
    rec_name, rec_size, rec_why = recommend_llm(hw)

    if not reachable:
        llm_status = "ollama_off" if exe else "no_ollama"
    else:
        llm_status = "ok" if any(_same_model(cur, n) for n in installed) else "missing"
    choices = llm_choices(hw)
    for c in choices:
        c["installed"] = any(_same_model(c["name"], n) for n in installed)
        c["recommended"] = c["name"] == rec_name
    others = [{"name": n, "size_gb": round(next((x.get("size", 0) for x in models or [] if x["name"] == n), 0) / 1e9, 1),
               "label": "Masz już ten model w Ollamie", "installed": True, "fits": True, "recommended": False}
              for n in installed if not any(_same_model(n, c["name"]) for c in choices)]

    stt_ok = bool(h.stt and h.stt.ready) or m["whisper"].ok or m["parakeet"].ok
    stt_rec = recommend_stt(hw)
    components = [
        {"id": "llm", "title": "Model językowy", "what": "Myśli i mówi za postacie, ocenia odpowiedzi.",
         "status": llm_status, "current": cur if llm_status == "ok" else None,
         "recommended": {"name": rec_name, "size_gb": rec_size, "label": rec_why},
         "choices": choices + others, "optional": False},
        {"id": "stt", "title": "Rozpoznawanie mowy", "what": "Zamienia to, co mówisz do mikrofonu, na tekst.",
         "status": "ok" if stt_ok else "missing",
         "current": (h.stt.name if h.stt else None) or (m["whisper"].path if m["whisper"].ok else m["parakeet"].path),
         "recommended": {"name": stt_rec.repo, "size_gb": stt_rec.size_gb, "label": stt_rec.label}, "optional": False},
        {"id": "tts", "title": "Głosy postaci", "what": "Czyta odpowiedzi postaci na głos.",
         "status": "ok" if (m["supertonic"].ok or m["piper"].ok) else "missing",
         "current": m["supertonic"].path if m["supertonic"].ok else m["piper"].path,
         "recommended": {"name": SUPERTONIC.repo, "size_gb": SUPERTONIC.size_gb, "label": SUPERTONIC.label}, "optional": False},
        {"id": "vad", "title": "Wykrywanie mowy", "what": "Odcina ciszę z nagrania - szybsze i dokładniejsze rozpoznawanie.",
         "status": "ok" if m["silero_vad"].ok else "missing", "current": m["silero_vad"].path,
         "recommended": {"name": SILERO.repo, "size_gb": SILERO.size_gb, "label": SILERO.label}, "optional": True},
    ]
    hf_dir, ol_dir = hf_cache_dir(), ollama_models_dir()
    return {
        "hardware": hw,
        "places": {"hf_cache": str(hf_dir), "hf_free_gb": free_gb(hf_dir),
                   "ollama_models": str(ol_dir), "ollama_free_gb": free_gb(ol_dir)},
        "ollama": {"installed": bool(exe), "running": reachable, "models": installed},
        "components": components,
        "ready": all(c["status"] == "ok" for c in components if not c["optional"]),
        "jobs": st.public_jobs(),
        "model_scan": h.model_scan,
    }


class DownloadReq(BaseModel):
    component: str                  # llm | stt | tts | vad
    model: Optional[str] = None     # dla llm: nazwa modelu Ollamy


@router.post("/api/setup/download", status_code=202)
async def setup_download(req: DownloadReq, request: Request) -> dict[str, Any]:
    _local_only(request)
    h = request.app.state.hub
    st = _setup(request)
    loop = asyncio.get_running_loop()
    hw = await asyncio.to_thread(_hw)

    def refresh_models() -> None:
        asyncio.run_coroutine_threadsafe(h.refresh_models(), loop)

    if req.component == "llm":
        name = (req.model or recommend_llm(hw)[0]).strip()
        if not name or len(name) > 120 or any(ch.isspace() for ch in name):
            raise HTTPException(400, "Niepoprawna nazwa modelu.")
        models = await _ollama_models(h)
        if models is None:
            raise HTTPException(409, "Ollama nie działa - najpierw ją uruchom albo zainstaluj.")
        size = next((c["size_gb"] for c in llm_choices(hw) if c["name"] == name), 8.0)
        already = any(_same_model(name, x["name"]) for x in models)

        def use_model() -> None:
            h.settings.llm.model = name          # ten sam obiekt czyta klient Ollamy
            save_local_settings({"llm": {"model": name}})
            h.llm.warm = False
            h.errors.pop("llm", None)
            asyncio.run_coroutine_threadsafe(h.llm.warmup(), loop)

        if already:   # model jest już w Ollamie: tylko przełącz, nic nie pobieraj
            await asyncio.to_thread(use_model)
            return {"status": "done", "message": f"Używam modelu {name}."}
        _need_space(ollama_models_dir(), size)
        if not st.pull_ollama(name, size, on_done=use_model):
            raise HTTPException(409, "To pobieranie już trwa.")
        return {"status": "running"}

    target = {"stt": recommend_stt(hw), "tts": SUPERTONIC, "vad": SILERO}.get(req.component)
    if target is None:
        raise HTTPException(400, "Nieznany składnik.")
    if h.models[target.key].ok or (req.component == "stt" and (h.models["whisper"].ok or h.models["parakeet"].ok)):
        return {"status": "done", "message": "Ten model już jest na dysku - nic nie pobieram."}
    _need_space(hf_cache_dir(), target.size_gb)
    if not st.download_hf(req.component, target, on_done=refresh_models):
        raise HTTPException(409, "To pobieranie już trwa.")
    return {"status": "running"}


class OllamaReq(BaseModel):
    action: str   # start | install


@router.post("/api/setup/ollama", status_code=202)
async def setup_ollama(req: OllamaReq, request: Request) -> dict[str, Any]:
    _local_only(request)
    h = request.app.state.hub
    st = _setup(request)
    url = h.settings.llm.ollama_url
    loop = asyncio.get_running_loop()

    def start_and_warm() -> None:
        ok, proc, msg = start_ollama(url)
        if proc is not None:
            st.ollama_proc = proc
        if ok:
            asyncio.run_coroutine_threadsafe(h.llm.warmup(), loop)

    if req.action == "start":
        if await asyncio.to_thread(is_ollama_reachable, url):
            return {"status": "done", "message": "Ollama już działa."}
        if not find_ollama_exe():
            raise HTTPException(409, "Ollama nie jest zainstalowana.")
        await asyncio.to_thread(start_and_warm)
        ok = await asyncio.to_thread(is_ollama_reachable, url)
        return {"status": "done" if ok else "error", "message": "Ollama działa." if ok else "Nie udało się uruchomić Ollamy."}
    if req.action == "install":
        if find_ollama_exe():
            return {"status": "done", "message": "Ollama jest już zainstalowana."}
        if not st.install_ollama(on_done=start_and_warm):
            raise HTTPException(409, "Instalacja już trwa.")
        return {"status": "running"}
    raise HTTPException(400, "Nieznana akcja.")


def _need_space(where, size_gb: float) -> None:
    free = free_gb(where)
    if free is not None and free < size_gb * 1.15 + 0.5:
        raise HTTPException(507, f"Za mało miejsca na dysku ({free} GB wolne, potrzeba ok. {size_gb * 1.15 + 0.5:.1f} GB) w {where}.")


__all__ = ["router", "PARAKEET", "WHISPER_TURBO"]
