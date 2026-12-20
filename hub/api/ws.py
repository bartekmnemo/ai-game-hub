"""WebSockety: /ws/voice-turn (audio -> STT -> LLM -> TTS) i /ws/text-turn (tekst -> LLM -> TTS)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from ..audio import AudioDecodeError, decode_to_mono16k
from ..engines.llm import LlmError
from ..engines.stt import EmptyAudioError
from ..engines.tts import VoiceNotFound
from ..pipeline import ms_since, run_turn
from ..judge import run_judge
from ..schemas import JudgeRequest, TurnConfig
from ..security import ws_authorized
from ..state import HubState

log = logging.getLogger("hub.ws")
router = APIRouter()
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_USER_TEXT_CHARS = 8000
MAX_SYSTEM_PROMPT_CHARS = 16000


def _validate_turn_limits(cfg: TurnConfig, user_text: Optional[str] = None) -> Optional[str]:
    if user_text is not None and len(user_text) > MAX_USER_TEXT_CHARS:
        return f"Pole user_text przekracza limit {MAX_USER_TEXT_CHARS} znaków."
    if len(cfg.system_prompt) > MAX_SYSTEM_PROMPT_CHARS:
        return f"Pole system_prompt przekracza limit {MAX_SYSTEM_PROMPT_CHARS} znaków."
    return None


class Conn:
    """Połączenie: osobny odbiornik wiadomości (żeby abort działał w trakcie tury) + bezpieczne wysyłanie + kolejka FIFO."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self._front: deque[Any] = deque()
        self.send_lock = asyncio.Lock()
        self.closed = False
        self._rx = asyncio.create_task(self._receiver())

    async def get(self) -> Any:
        if self._front:
            return self._front.popleft()
        return await self.inbox.get()

    def push_front(self, msgs: list[Any]) -> None:
        if msgs:
            self._front.extendleft(reversed(msgs))

    async def _receiver(self) -> None:
        try:
            while True:
                msg = await self.ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    await self.inbox.put(msg["bytes"])
                elif msg.get("text") is not None:
                    try:
                        data = json.loads(msg["text"])
                    except json.JSONDecodeError:
                        data = {"type": "_invalid", "raw": msg["text"][:200]}
                    await self.inbox.put(data if isinstance(data, dict) else {"type": "_invalid"})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            self.closed = True
            await self.inbox.put(None)

    async def send(self, data: dict) -> None:
        if self.closed:
            return
        async with self.send_lock:
            await self.ws.send_text(json.dumps(data, ensure_ascii=False))

    async def send_audio(self, meta: dict, blob: bytes) -> None:
        if self.closed:
            return
        async with self.send_lock:
            await self.ws.send_text(json.dumps(meta, ensure_ascii=False))
            await self.ws.send_bytes(blob)

    async def error(self, code: str, message: str, **extra: Any) -> None:
        await self.send({"event": "error", "code": code, "message": message, **extra})

    def stop(self) -> None:
        self._rx.cancel()


async def _accept(ws: WebSocket) -> Optional[Conn]:
    hub: HubState = ws.app.state.hub
    err = ws_authorized(ws, hub.settings)
    await ws.accept()
    if err:
        await ws.send_text(json.dumps({"event": "error", "code": "unauthorized", "message": err}))
        await ws.close(code=4401)
        return None
    return Conn(ws)


def _parse_start(msg: dict) -> TurnConfig:
    data = {k: v for k, v in msg.items() if k != "type"}
    return TurnConfig.model_validate(data)


async def _run_cancellable(conn: Conn, coro) -> str:
    """Uruchamia turę; 'abort' od klienta albo rozłączenie anuluje ją. Zwraca 'done' | 'aborted' | 'closed'."""
    task = asyncio.create_task(coro)
    pending_msgs: list[Any] = []
    try:
        while not task.done():
            getter = asyncio.create_task(conn.get())
            done, _ = await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                msg = getter.result()
                if msg is None:
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                    pending_msgs.append(None)
                    return "closed"
                if isinstance(msg, dict) and msg.get("type") == "abort":
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                    await conn.send({"event": "aborted"})
                    return "aborted"
                pending_msgs.append(msg)  # inne wiadomości w trakcie tury - zostawiamy w kolejności FIFO
            else:
                getter.cancel()
                try:
                    await getter
                except asyncio.CancelledError:
                    pass
        task.result()
        return "done"
    finally:
        conn.push_front(pending_msgs)


async def _judge(conn: Conn, hub: HubState, msg: dict) -> None:
    """WS {type: judge, ...JudgeRequest} - ocena na koniec dialogu z napięciem (judging -> score_update)."""
    try:
        req = JudgeRequest.model_validate({k: v for k, v in msg.items() if k != "type"})
    except ValidationError as e:
        await conn.error("bad_request", "Niepoprawna konfiguracja sędziego.", details=json.loads(e.json()))
        return
    try:
        await run_judge(hub, req, game_id=req.game_id, session_id=req.session_id, npc_id=req.npc_id, turn_id=req.turn_id,
                        memory_mode=req.memory_mode, transcript=req.transcript, emit=conn.send)
    except (LlmError, ValueError) as e:
        await conn.error("judge_error", str(e))


async def _turn(conn: Conn, hub: HubState, cfg: TurnConfig, user_text: str, t0: float) -> None:
    try:
        await run_turn(hub, cfg, user_text, t0, conn.send, conn.send_audio)
    except LlmError as e:
        await conn.error("llm_error", str(e))
    except VoiceNotFound as e:
        await conn.error("bad_voice", str(e))
    except ValueError as e:
        await conn.error("bad_request", str(e))


@router.websocket("/ws/text-turn")
async def text_turn(ws: WebSocket) -> None:
    conn = await _accept(ws)
    if conn is None:
        return
    hub: HubState = ws.app.state.hub
    try:
        while True:
            msg = await conn.get()
            if msg is None:
                break
            if not isinstance(msg, dict) or msg.get("type") != "start":
                if isinstance(msg, dict) and msg.get("type") == "ping":
                    await conn.send({"event": "pong"})
                    continue
                if isinstance(msg, dict) and msg.get("type") == "judge":
                    if await _run_cancellable(conn, _judge(conn, hub, msg)) == "closed":
                        break
                    continue
                await conn.error("bad_request", "Oczekiwano {\"type\": \"start\", \"user_text\": ...}.")
                continue
            try:
                cfg = _parse_start(msg)
            except ValidationError as e:
                await conn.error("bad_request", "Niepoprawna konfiguracja tury.", details=json.loads(e.json()))
                continue
            if not cfg.user_text or not cfg.user_text.strip():
                await conn.error("bad_request", "Pole user_text jest wymagane.")
                continue
            limit_err = _validate_turn_limits(cfg, cfg.user_text)
            if limit_err:
                await conn.error("bad_request", limit_err)
                continue
            t0 = time.perf_counter()
            await conn.send({"event": "started"})
            if await _run_cancellable(conn, _turn(conn, hub, cfg, cfg.user_text.strip(), t0)) == "closed":
                break
    finally:
        conn.stop()


@router.websocket("/ws/voice-turn")
async def voice_turn(ws: WebSocket) -> None:
    conn = await _accept(ws)
    if conn is None:
        return
    hub: HubState = ws.app.state.hub
    cfg: Optional[TurnConfig] = None
    audio = bytearray()
    warned_orphan_audio = False
    try:
        while True:
            msg = await conn.get()
            if msg is None:
                break
            if isinstance(msg, (bytes, bytearray)):
                if cfg is None:
                    if not warned_orphan_audio:  # jeden komunikat zamiast zalewu przy każdym fragmencie
                        warned_orphan_audio = True
                        await conn.error("bad_request", "Audio bez aktywnej tury - najpierw wyślij {\"type\": \"start\", ...}. "
                                                        "Kolejne takie fragmenty będą ignorowane.")
                    continue
                if len(audio) + len(msg) > MAX_AUDIO_BYTES:
                    audio.clear()
                    cfg = None
                    await conn.error("audio_too_large", "Nagranie przekracza 25 MB.")
                    continue
                audio.extend(msg)
                continue
            mtype = msg.get("type")
            if mtype == "ping":
                await conn.send({"event": "pong"})
            elif mtype == "judge":
                if await _run_cancellable(conn, _judge(conn, hub, msg)) == "closed":
                    break
            elif mtype == "start":
                try:
                    cfg = _parse_start(msg)
                except ValidationError as e:
                    cfg = None
                    await conn.error("bad_request", "Niepoprawna konfiguracja tury.", details=json.loads(e.json()))
                    continue
                limit_err = _validate_turn_limits(cfg, cfg.user_text)
                if limit_err:
                    cfg = None
                    await conn.error("bad_request", limit_err)
                    continue
                audio.clear()
                warned_orphan_audio = False
                await conn.send({"event": "started"})
            elif mtype == "abort":
                cfg = None
                audio.clear()
                await conn.send({"event": "aborted"})
            elif mtype == "end":
                if cfg is None:
                    await conn.error("bad_request", "Brak aktywnej tury (start).")
                    continue
                turn_cfg, blob = cfg, bytes(audio)
                cfg = None
                audio.clear()
                if await _voice_process(conn, hub, turn_cfg, blob) == "closed":
                    break
            else:
                await conn.error("bad_request", f"Nieznany typ wiadomości: {mtype}")
    finally:
        conn.stop()


async def _voice_process(conn: Conn, hub: HubState, cfg: TurnConfig, blob: bytes) -> str:
    t0 = time.perf_counter()  # koniec mowy gracza
    if not (hub.stt and hub.stt.ready):
        await conn.error("stt_not_ready", "STT nie jest gotowy.")
        return "done"
    if len(blob) > MAX_AUDIO_BYTES:
        await conn.error("audio_too_large", "Nagranie przekracza 25 MB.")
        return "done"

    stt_res: dict[str, Any] = {}

    async def _run_stt() -> None:
        try:
            pcm_rate = cfg.input_sample_rate if cfg.input_format == "pcm16" else None
            x = await asyncio.to_thread(decode_to_mono16k, blob, pcm_rate)
            text = await asyncio.to_thread(hub.stt.transcribe, x, None, cfg.stt_hint)
            stt_res["text"] = text
            stt_res["audio_s"] = round(x.size / 16000, 2)
        except AudioDecodeError as e:
            stt_res["err"] = ("bad_audio", str(e))
        except EmptyAudioError as e:
            stt_res["err"] = ("empty_audio", str(e))

    status = await _run_cancellable(conn, _run_stt())
    if status != "done":
        return status
    if "err" in stt_res:
        code, message = stt_res["err"]
        await conn.error(code, message, stt_ms=ms_since(t0))
        return "done"
    text = stt_res["text"]
    await conn.send({"event": "transcript", "text": text, "stt_ms": ms_since(t0), "audio_s": stt_res["audio_s"]})

    user_text = text
    if cfg.pause_after_transcript:
        await conn.send({"event": "awaiting_decision", "hint": "Wyślij {\"type\":\"continue\"} (opcjonalnie z user_text) albo {\"type\":\"abort\"}."})
        pending: list[Any] = []
        try:
            while True:
                msg = await conn.get()
                if msg is None:
                    pending.append(None)
                    return "closed"
                if isinstance(msg, dict) and msg.get("type") == "ping":
                    await conn.send({"event": "pong"})
                    continue
                if isinstance(msg, dict) and msg.get("type") == "abort":
                    await conn.send({"event": "aborted"})
                    return "aborted"
                if isinstance(msg, dict) and msg.get("type") == "continue":
                    user_text = (msg.get("user_text") or text).strip()
                    break
                pending.append(msg)
        finally:
            conn.push_front(pending)
    limit_err = _validate_turn_limits(cfg, user_text)
    if limit_err:
        await conn.error("bad_request", limit_err)
        return "done"
    return await _run_cancellable(conn, _turn(conn, hub, cfg, user_text, t0))
