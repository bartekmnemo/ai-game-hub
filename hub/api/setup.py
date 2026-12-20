"""Kreator modeli: /api/setup (stan, sprzęt, rekomendacje) i pobieranie brakujących modeli. Tylko z tego komputera."""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..config import save_local_settings
from ..engines.llm import OllamaClient
from ..modelsetup import (GB, MUSE, MUSE_VISION, PARAKEET, SILERO, SUPERTONIC, WHISPER_TURBO, ModelSetup, free_gb, hardware,
                          hf_cache_dir, llama_cpp_dir, llama_cpp_size, llm_choices, muse_fits, ollama_models_dir,
                          recommend_llm, recommend_stt)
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


def _on_ollama(h) -> bool:
    """Czy Hub właśnie pracuje na modelu z Ollamy (backend ollama albo zapas po nieudanym starcie llama-server)."""
    return getattr(h.llm, "backend", "ollama") == "ollama"


async def _ollama_models(h) -> Optional[list[dict]]:
    """Modele w Ollamie - zawsze pytamy Ollamę, także gdy Hub pracuje na llama-server (Ollama trzyma model zapasowy)."""
    try:
        if _on_ollama(h):
            return await h.llm.list_models(timeout_s=3.0)
        tmp = OllamaClient(h.settings.llm)
        try:
            return await tmp.list_models(timeout_s=3.0)
        finally:
            await tmp.close()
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
    llama_active = not _on_ollama(h)
    muse_mode = h.settings.llm.backend == "llamacpp" and muse_fits(hw)   # Muse jest głównym modelem tej karty
    if llama_active and not muse_mode:   # Muse działa mimo słabszej karty: model językowy gotowy niezależnie od Ollamy
        llm_status, cur = "ok", f"{h.llm.model_name} (llama-server; zapasowy w Ollamie: {cur})"
    choices = llm_choices(hw)
    for c in choices:
        c["installed"] = any(_same_model(c["name"], n) for n in installed)
        c["recommended"] = c["name"] == rec_name
    others = [{"name": n, "size_gb": round(next((x.get("size", 0) for x in models or [] if x["name"] == n), 0) / 1e9, 1),
               "label": "Masz już ten model w Ollamie", "installed": True, "fits": True, "recommended": False}
              for n in installed if not any(_same_model(n, c["name"]) for c in choices)]

    stt_rec = recommend_stt(hw, getattr(h.llm, "backend", h.settings.llm.backend))
    if stt_rec.key == "parakeet" and h.settings.stt.engine == "parakeet":
        stt_ok = m["parakeet"].ok   # przy Muse Whisper działa tylko jako wolny zapas na CPU: Parakeet jest potrzebny
    elif stt_rec is WHISPER_TURBO and getattr(h.llm, "backend", "") == "llamacpp":
        stt_ok = m["whisper"].ok and "turbo" in (m["whisper"].path or "").lower()   # pełny large-v3 obok Muse = CPU, za wolno
    else:
        stt_ok = bool(h.stt and h.stt.ready) or m["whisper"].ok or m["parakeet"].ok
    ollama_row = {"id": "llm", "kind": "ollama", "job": "llm", "title": "Model językowy", "what": "Myśli i mówi za postacie, ocenia odpowiedzi.",
                  "status": llm_status, "current": cur if llm_status == "ok" else None,
                  "recommended": {"name": rec_name, "size_gb": rec_size, "label": rec_why},
                  "choices": choices + others, "optional": False}
    llm_rows = [ollama_row]
    if muse_mode:
        have_model, have_server = m["llm_gguf"].ok, m["llama_server"].ok
        need = (0 if have_server else llama_cpp_size(hw)) + (0 if have_model else MUSE.size_bytes)
        mstatus = "ok" if llama_active else ("failed" if have_model and have_server else "missing")
        ollama_row.update(id="llm_backup", title="Model zapasowy (Ollama)", optional=True,
                          what="Odpowiada, gdyby Muse nie wystartowała (np. karta zajęta przez inny program).")
        llm_rows = [{"id": "llm", "kind": "muse", "job": "muse", "title": "Model językowy",
                     "what": "Myśli i mówi za postacie, ocenia odpowiedzi.", "status": mstatus,
                     "current": f"{h.llm.model_name} (llama-server)" if llama_active else None,
                     "error": h.llm_fallback if mstatus == "failed" else None,
                     "recommended": {"name": "muse", "size_gb": round(need / GB, 2), "label": MUSE.label},
                     "parts": {"model": have_model, "server": have_server}, "optional": False},
                    ollama_row]
    components = [
        *llm_rows,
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
        "places": {"hf_cache": str(hf_dir), "hf_free_gb": free_gb(hf_dir), "llama_cpp": str(llama_cpp_dir()),
                   "ollama_models": str(ol_dir), "ollama_free_gb": free_gb(ol_dir)},
        "ollama": {"installed": bool(exe), "running": reachable, "models": installed},
        "components": components,
        "ready": all(c["status"] == "ok" for c in components if not c["optional"]),
        "jobs": st.public_jobs(),
        "model_scan": h.model_scan,
    }


class DownloadReq(BaseModel):
    component: str                  # llm | llm_backup | stt | tts | vad
    model: Optional[str] = None     # dla llm: "muse" albo nazwa modelu Ollamy


@router.post("/api/setup/download", status_code=202)
async def setup_download(req: DownloadReq, request: Request) -> dict[str, Any]:
    _local_only(request)
    h = request.app.state.hub
    st = _setup(request)
    loop = asyncio.get_running_loop()
    hw = await asyncio.to_thread(_hw)

    def refresh_models() -> None:
        asyncio.run_coroutine_threadsafe(h.refresh_models(), loop)

    if req.component == "llm" and req.model == "muse":
        if not muse_fits(hw):
            raise HTTPException(400, "Muse wymaga karty NVIDIA z 16 GB VRAM.")
        if st.busy("muse"):
            raise HTTPException(409, "To pobieranie już trwa.")
        need_server, need_model = not h.models["llama_server"].ok, not h.models["llm_gguf"].ok

        def switch() -> None:
            asyncio.run_coroutine_threadsafe(h.switch_to_muse(), loop)

        if not need_server and not need_model:   # wszystko jest na dysku: tylko (ponownie) uruchom Muse
            await h.switch_to_muse()
            ok = not _on_ollama(h)
            return {"status": "done" if ok else "error",
                    "message": "Muse działa." if ok else f"Muse nie wystartowała: {h.llm_fallback}"}
        if need_model:
            _need_space(hf_cache_dir(), MUSE.size_gb)
        if need_server:
            _need_space(llama_cpp_dir().parent, llama_cpp_size(hw) * 2.2 / GB)   # paczki zip + rozpakowane pliki
        st.download_muse(hw, need_server, need_model, on_done=switch)
        return {"status": "running"}

    if req.component in ("llm", "llm_backup"):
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
            if not _on_ollama(h):   # Hub pracuje na llama-server: to tylko nowy model zapasowy, nie ładujemy go do VRAM
                return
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

    target = {"stt": recommend_stt(hw, getattr(h.llm, "backend", h.settings.llm.backend)), "tts": SUPERTONIC, "vad": SILERO}.get(req.component)
    if target is None:
        raise HTTPException(400, "Nieznany składnik.")
    stt_any = h.models["whisper"].ok or h.models["parakeet"].ok
    have_turbo = h.models["whisper"].ok and "turbo" in (h.models["whisper"].path or "").lower()
    stt_done = have_turbo if target is WHISPER_TURBO and getattr(h.llm, "backend", "") == "llamacpp" else stt_any
    if (req.component != "stt" and h.models[target.key].ok) or (req.component == "stt" and target.key != "parakeet" and stt_done) \
            or (req.component == "stt" and target.key == "parakeet" and h.models["parakeet"].ok):
        return {"status": "done", "message": "Ten model już jest na dysku - nic nie pobieram."}
    _need_space(hf_cache_dir(), target.size_gb)
    if not st.download_hf(req.component, target, on_done=refresh_models):
        raise HTTPException(409, "To pobieranie już trwa.")
    return {"status": "running"}


def _vision_state(h, st: ModelSetup) -> dict[str, Any]:
    server = getattr(h.llm, "server", None)
    return {"supported": not _on_ollama(h) and server is not None, "enabled": h.settings.llm.vision,
            "active": bool(getattr(h.llm, "vision", False)), "file": bool(server and server.mmproj_path),
            "external": bool(server and server.reused), "size_gb": MUSE_VISION.size_gb,
            "job": st.public_jobs().get("vision")}


@router.get("/api/vision")
async def vision_state(request: Request) -> dict[str, Any]:
    """Opcja „postacie widzą obraz z gry”: stan dla Ustawień."""
    _local_only(request)
    return _vision_state(request.app.state.hub, _setup(request))


class VisionReq(BaseModel):
    enabled: bool


@router.post("/api/vision", status_code=202)
async def vision_set(req: VisionReq, request: Request) -> dict[str, Any]:
    """Włącza/wyłącza wizję: zapis ustawienia, pobranie projektora (na kliknięcie, gdy go brak), ponowny start Muse."""
    _local_only(request)
    h = request.app.state.hub
    st = _setup(request)
    vs = _vision_state(h, st)
    if not vs["supported"]:
        raise HTTPException(409, "Wizja działa tylko z modelem Muse (llama-server).")
    if st.busy("vision"):
        raise HTTPException(409, "Pobieranie wizji już trwa.")
    h.settings.llm.vision = req.enabled
    await asyncio.to_thread(save_local_settings, {"llm": {"vision": req.enabled}})
    loop = asyncio.get_running_loop()
    if req.enabled and not vs["file"]:
        _need_space(hf_cache_dir(), MUSE_VISION.size_gb)
        st.download_vision(on_done=lambda: asyncio.run_coroutine_threadsafe(h.restart_llm(), loop))
        return {"status": "running"}
    msg = await h.restart_llm()
    return {"status": "done", "message": msg, **_vision_state(h, st)}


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
        if ok and _on_ollama(h):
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
