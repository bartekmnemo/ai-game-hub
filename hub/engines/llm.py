"""LLM: asynchroniczni klienci Ollamy i llama-server (stream, JSON Schema, myślenie, kolejka GPU, warmup)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Union

import httpx

from ..config import LlmCfg, ThinkValue

log = logging.getLogger("hub.llm")


class LlmError(RuntimeError):
    pass


@dataclass
class LlmEvent:
    kind: str  # "thinking" | "token" | "done"
    text: str = ""
    stats: dict = field(default_factory=dict)


class OllamaClient:
    backend = "ollama"

    def __init__(self, cfg: LlmCfg):
        self.cfg = cfg
        self._client = httpx.AsyncClient(base_url=cfg.ollama_url, timeout=httpx.Timeout(cfg.timeout_s, connect=5.0))
        self._gpu_lock = asyncio.Lock()  # jedno zapytanie do GPU naraz
        self.waiting = 0
        self.warm = False
        self.warmup_ms: Optional[int] = None

    @property
    def model_name(self) -> str:
        return self.cfg.model

    async def close(self) -> None:
        await self._client.aclose()

    # ---------- info ----------
    async def list_models(self, timeout_s: float = 5.0) -> list[dict]:
        r = await self._client.get("/api/tags", timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 1.5)))
        r.raise_for_status()
        return [{"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 2)} for m in r.json().get("models", [])]

    async def loaded_models(self, timeout_s: float = 5.0) -> list[dict]:
        r = await self._client.get("/api/ps", timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 1.5)))
        r.raise_for_status()
        return [
            {"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 2), "vram_gb": round(m.get("size_vram", 0) / 1e9, 2),
             "on_gpu_percent": round(100 * m.get("size_vram", 0) / m["size"]) if m.get("size") else None,
             "context": m.get("context_length"), "expires_at": m.get("expires_at")}
            for m in r.json().get("models", [])
        ]

    async def version(self, *, strict: bool = False, timeout_s: float = 1.5) -> Optional[str]:
        try:
            r = await self._client.get("/api/version", timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 1.0)))
            r.raise_for_status()
            return r.json().get("version")
        except Exception:
            if strict:
                raise
            return None

    # ---------- parametry ----------
    def resolve_model(self, requested: Optional[str]) -> str:
        if requested and requested != self.cfg.model:
            if not self.cfg.allow_runtime_model_switch:
                raise LlmError("Zmiana modelu w trakcie działania jest wyłączona (allow_runtime_model_switch: false).")
            return requested
        return self.cfg.model

    def options(self, overrides: Optional[dict] = None) -> dict:
        o: dict[str, Any] = {
            "num_ctx": self.cfg.num_ctx, "temperature": self.cfg.temperature, "top_p": self.cfg.top_p,
            "top_k": self.cfg.top_k, "num_predict": self.cfg.num_predict,
        }
        if self.cfg.min_p is not None:
            o["min_p"] = self.cfg.min_p
        if self.cfg.repeat_penalty is not None:
            o["repeat_penalty"] = self.cfg.repeat_penalty
        if overrides:
            o.update({k: v for k, v in overrides.items() if v is not None and k != "num_ctx"})
        return o

    async def unload(self) -> None:
        """Wyładowuje model z VRAM (keep_alive 0) - np. przed przejściem na Muse. Sama Ollama działa dalej."""
        await self._client.post("/api/generate", json={"model": self.cfg.model, "keep_alive": 0}, timeout=30.0)
        self.warm = False

    # ---------- warmup ----------
    async def warmup(self) -> None:
        t = time.perf_counter()
        payload = {"model": self.cfg.model, "messages": [{"role": "user", "content": "Hej"}], "stream": False,
                   "think": False, "keep_alive": self.cfg.keep_alive, "options": self.options({"num_predict": 1})}
        async with self._gpu_lock:
            r = await self._client.post("/api/chat", json=payload, timeout=300.0)
        if r.status_code != 200:
            raise LlmError(f"Warmup Ollama nie powiódł się: {r.status_code} {r.text[:200]}")
        self.warm = True
        self.warmup_ms = int((time.perf_counter() - t) * 1000)
        log.info("LLM %s rozgrzany w %d ms", self.cfg.model, self.warmup_ms)

    # ---------- czat ----------
    async def chat_stream(
        self,
        messages: list[dict],
        *,
        json_schema: Optional[dict] = None,
        think: Optional[ThinkValue] = None,
        model: Optional[str] = None,
        options: Optional[dict] = None,
    ) -> AsyncIterator[LlmEvent]:
        payload: dict[str, Any] = {
            "model": self.resolve_model(model),
            "messages": messages,
            "stream": True,
            "think": self.cfg.think if think is None else think,
            "keep_alive": self.cfg.keep_alive,
            "options": self.options(options),
        }
        if json_schema:
            payload["format"] = json_schema
        self.waiting += 1
        acquired = False
        try:
            async with self._gpu_lock:
                self.waiting -= 1
                acquired = True
                t0 = time.perf_counter()
                first_token_ms = None
                try:
                    async with self._client.stream("POST", "/api/chat", json=payload) as r:
                        if r.status_code != 200:
                            body = (await r.aread()).decode("utf-8", "replace")
                            raise LlmError(f"Ollama zwróciła {r.status_code}: {body[:300]}")
                        async for line in r.aiter_lines():
                            if not line:
                                continue
                            data = json.loads(line)
                            if data.get("error"):
                                raise LlmError(f"Ollama: {data['error']}")
                            msg = data.get("message") or {}
                            if msg.get("thinking"):
                                yield LlmEvent("thinking", msg["thinking"])
                            if msg.get("content"):
                                if first_token_ms is None:
                                    first_token_ms = int((time.perf_counter() - t0) * 1000)
                                yield LlmEvent("token", msg["content"])
                            if data.get("done"):
                                ev = data.get("eval_count") or 0
                                ed = (data.get("eval_duration") or 0) / 1e9
                                yield LlmEvent("done", stats={
                                    "first_token_ms": first_token_ms,
                                    "llm_ms": int((time.perf_counter() - t0) * 1000),
                                    "prompt_tokens": data.get("prompt_eval_count"),
                                    "output_tokens": ev,
                                    "tokens_per_s": round(ev / ed, 1) if ed else None,
                                    "load_ms": int((data.get("load_duration") or 0) / 1e6),
                                    "done_reason": data.get("done_reason"),
                                })
                except httpx.ConnectError as e:
                    raise LlmError(f"Brak połączenia z Ollama pod {self.cfg.ollama_url}. Czy Ollama działa?") from e
                except httpx.TimeoutException as e:
                    raise LlmError("Przekroczono czas oczekiwania na Ollama.") from e
        finally:
            if not acquired:
                self.waiting -= 1

    async def chat(self, messages: list[dict], **kw: Any) -> tuple[str, str, dict]:
        """Wersja bez strumienia: (content, thinking, stats)."""
        content, thinking, stats = [], [], {}
        async for ev in self.chat_stream(messages, **kw):
            if ev.kind == "token":
                content.append(ev.text)
            elif ev.kind == "thinking":
                thinking.append(ev.text)
            else:
                stats = ev.stats
        return "".join(content), "".join(thinking), stats


class LlamaCppClient:
    """Klient llama-server (OpenAI /v1/chat/completions) o tym samym interfejsie co OllamaClient.

    Muse Glimmer zawsze rozumuje przed odpowiedzią. Poziom rozumowania idzie w każdym żądaniu
    (chat_template_kwargs.reasoning_effort), bo szablon czatu bez niego bierze najwyższy (xhigh).
    Treść rozumowania trafia do zdarzeń "thinking" tylko wtedy, gdy wołający poprosił o myślenie.
    """

    backend = "llamacpp"
    LEVELS = ("low", "medium", "high", "xhigh")

    def __init__(self, cfg: LlmCfg, server: Any = None):
        self.cfg = cfg
        self.server = server            # LlamaServer (start/stop procesu) albo None
        self._client = httpx.AsyncClient(base_url=cfg.llamacpp_url, timeout=httpx.Timeout(cfg.timeout_s, connect=5.0))
        self._gpu_lock = asyncio.Lock()
        self.waiting = 0
        self.warm = False
        self.warmup_ms: Optional[int] = None

    @property
    def model_name(self) -> str:
        return self.cfg.gguf_alias

    @property
    def vision(self) -> bool:
        """Czy model przyjmuje obrazki w turze (llama-server z projektorem mmproj)."""
        return bool(getattr(self.server, "vision", False))

    async def close(self) -> None:
        await self._client.aclose()

    # ---------- info ----------
    async def _props(self, timeout_s: float) -> dict:
        r = await self._client.get("/props", timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 1.5)))
        r.raise_for_status()
        return r.json()

    def _file_gb(self) -> float:
        p = getattr(self.server, "model_path", None)
        try:
            return round(p.stat().st_size / 1e9, 2) if p else 0.0
        except OSError:
            return 0.0

    async def list_models(self, timeout_s: float = 5.0) -> list[dict]:
        r = await self._client.get("/v1/models", timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 1.5)))
        r.raise_for_status()
        return [{"name": m.get("id", ""), "size_gb": self._file_gb()} for m in r.json().get("data", [])]

    async def loaded_models(self, timeout_s: float = 5.0) -> list[dict]:
        props = await self._props(timeout_s)
        ctx = (props.get("default_generation_settings") or {}).get("n_ctx")
        return [{"name": self.model_name, "size_gb": self._file_gb(), "vram_gb": None, "on_gpu_percent": None,
                 "context": ctx, "expires_at": None}]

    async def version(self, *, strict: bool = False, timeout_s: float = 1.5) -> Optional[str]:
        try:
            props = await self._props(timeout_s)
            return "llama.cpp " + str(props.get("build_info") or "?")
        except Exception:
            if strict:
                raise
            return None

    # ---------- parametry ----------
    def resolve_model(self, requested: Optional[str]) -> str:
        if requested and requested != self.model_name:
            raise LlmError(f"Ten Hub działa na modelu {self.model_name} (llama-server); zmiana modelu w żądaniu nie jest możliwa.")
        return self.model_name

    def options(self, overrides: Optional[dict] = None) -> dict:
        o: dict[str, Any] = {"temperature": self.cfg.temperature, "top_p": self.cfg.top_p, "top_k": self.cfg.top_k,
                             "num_predict": self.cfg.num_predict}
        if self.cfg.min_p is not None:
            o["min_p"] = self.cfg.min_p
        if self.cfg.repeat_penalty is not None:
            o["repeat_penalty"] = self.cfg.repeat_penalty
        if overrides:
            o.update({k: v for k, v in overrides.items() if v is not None and k != "num_ctx"})
        return o

    def effort(self, think: Optional[ThinkValue]) -> tuple[str, bool]:
        """(poziom rozumowania, czy oddawać myślenie wołającemu)."""
        t = self.cfg.think if think is None else think
        if t is False or t is None:
            return self.cfg.reasoning_effort, False
        if t is True:
            return "high", True
        return (t if t in self.LEVELS else self.cfg.reasoning_effort), True

    def build_request(self, messages: list[dict], *, json_schema: Optional[dict], think: Optional[ThinkValue],
                      options: Optional[dict]) -> tuple[dict, bool]:
        o = self.options(options)
        effort, show = self.effort(think)
        req: dict[str, Any] = {
            "model": self.model_name, "messages": messages, "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": o.get("temperature"), "top_p": o.get("top_p"), "top_k": o.get("top_k"),
            # num_predict w Ollamie liczy samą odpowiedź; tu rozumowanie zjada te same tokeny
            "max_tokens": int(o.get("num_predict") or self.cfg.num_predict) + max(0, self.cfg.reasoning_reserve),
            "reasoning_effort": effort, "chat_template_kwargs": {"reasoning_effort": effort},
        }
        for k in ("min_p", "seed", "stop", "presence_penalty", "frequency_penalty"):
            if o.get(k) is not None:
                req[k] = o[k]
        if o.get("repeat_penalty") is not None:
            req["repeat_penalty"] = o["repeat_penalty"]
        if json_schema:
            req["response_format"] = {"type": "json_schema", "json_schema": {"name": "odpowiedz", "schema": json_schema}}
        return req, show

    # ---------- warmup ----------
    async def warmup(self) -> None:
        t = time.perf_counter()
        req, _ = self.build_request([{"role": "user", "content": "Hej"}], json_schema=None, think=False,
                                    options={"num_predict": 1})
        req.update({"stream": False, "max_tokens": 16})
        req.pop("stream_options", None)
        async with self._gpu_lock:
            r = await self._client.post("/v1/chat/completions", json=req, timeout=300.0)
        if r.status_code != 200:
            raise LlmError(f"Warmup llama-server nie powiódł się: {r.status_code} {r.text[:200]}")
        self.warm = True
        self.warmup_ms = int((time.perf_counter() - t) * 1000)
        log.info("LLM %s (llama-server) rozgrzany w %d ms", self.model_name, self.warmup_ms)

    # ---------- czat ----------
    async def chat_stream(
        self,
        messages: list[dict],
        *,
        json_schema: Optional[dict] = None,
        think: Optional[ThinkValue] = None,
        model: Optional[str] = None,
        options: Optional[dict] = None,
    ) -> AsyncIterator[LlmEvent]:
        self.resolve_model(model)
        req, show_thinking = self.build_request(messages, json_schema=json_schema, think=think, options=options)
        self.waiting += 1
        acquired = False
        try:
            async with self._gpu_lock:
                self.waiting -= 1
                acquired = True
                if self.server is not None and not await self.server.revive():   # serwer zniknął: wstaje przed turą
                    raise LlmError("llama-server nie działa i nie udało się go uruchomić ponownie (logs/llama-server.log).")
                t0 = time.perf_counter()
                first_token_ms = None
                reasoning_chars = 0
                timings: dict = {}
                usage: dict = {}
                finish = None
                guard = SymbolLoopGuard()
                sent: list[str] = []
                # jak w Ollamie: num_predict ogranicza samą odpowiedź (max_tokens obejmuje też rozumowanie)
                answer_cap = max(1, req["max_tokens"] - max(0, self.cfg.reasoning_reserve))
                answer_chunks = 0
                capped = False
                try:
                    async with self._client.stream("POST", "/v1/chat/completions", json=req) as r:
                        if r.status_code != 200:
                            body = (await r.aread()).decode("utf-8", "replace")
                            raise LlmError(f"llama-server zwrócił {r.status_code}: {body[:300]}")
                        async for line in r.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            d = json.loads(data)
                            if d.get("error"):
                                raise LlmError(f"llama-server: {d['error']}")
                            timings = d.get("timings") or timings
                            usage = d.get("usage") or usage
                            for ch in d.get("choices") or []:
                                delta = ch.get("delta") or {}
                                rc = delta.get("reasoning_content")
                                if rc:
                                    reasoning_chars += len(rc)
                                    if show_thinking:
                                        yield LlmEvent("thinking", rc)
                                if delta.get("content"):
                                    if first_token_ms is None:
                                        first_token_ms = int((time.perf_counter() - t0) * 1000)
                                    answer_chunks += 1   # jeden fragment strumienia = jeden token
                                    text = guard.feed(delta["content"])
                                    if text:
                                        sent.append(text)
                                        yield LlmEvent("token", text)
                                    if answer_chunks >= answer_cap and not ch.get("finish_reason"):
                                        capped = True
                                if ch.get("finish_reason"):
                                    finish = ch["finish_reason"]
                            if guard.tripped or capped:
                                break   # zamknięcie strumienia przerywa generowanie w llama-server
                    if guard.tripped or capped:
                        finish = "loop" if guard.tripped else "length"
                        tail = close_json("".join(sent)) if json_schema else ""
                        log.warning("LLM: %s po %d znakach odpowiedzi%s.",
                                    "przerwano pętlę emoji" if guard.tripped else f"odpowiedź doszła do num_predict ({answer_cap})",
                                    sum(map(len, sent)), ", domknięto JSON" if tail else "")
                        if tail:
                            yield LlmEvent("token", tail)
                    else:
                        rest = guard.flush()
                        if rest:
                            yield LlmEvent("token", rest)
                except httpx.ConnectError as e:
                    raise LlmError(f"Brak połączenia z llama-server pod {self.cfg.llamacpp_url}. Czy działa?") from e
                except httpx.TimeoutException as e:
                    raise LlmError("Przekroczono czas oczekiwania na llama-server.") from e
                out = timings.get("predicted_n") or usage.get("completion_tokens") or 0
                yield LlmEvent("done", stats={
                    "first_token_ms": first_token_ms,
                    "llm_ms": int((time.perf_counter() - t0) * 1000),
                    "prompt_tokens": timings.get("prompt_n") or usage.get("prompt_tokens"),
                    "output_tokens": out,
                    "tokens_per_s": round(timings["predicted_per_second"], 1) if timings.get("predicted_per_second") else None,
                    "load_ms": 0,
                    "done_reason": finish if finish in ("length", "loop") else ("stop" if finish else None),
                    "reasoning_effort": req["reasoning_effort"],
                    "reasoning_chars": reasoning_chars,
                })
        finally:
            if not acquired:
                self.waiting -= 1

    async def chat(self, messages: list[dict], **kw: Any) -> tuple[str, str, dict]:
        """Wersja bez strumienia: (content, thinking, stats)."""
        content, thinking, stats = [], [], {}
        async for ev in self.chat_stream(messages, **kw):
            if ev.kind == "token":
                content.append(ev.text)
            elif ev.kind == "thinking":
                thinking.append(ev.text)
            else:
                stats = ev.stats
        return "".join(content), "".join(thinking), stats


class SymbolLoopGuard:
    """Muse potrafi utknąć w pętli emoji („🎉🕺💃…” albo „😉😉😉…”) aż do limitu tokenów.
    Strażnik wstrzymuje ciągi symboli; za długi ciąg = pętla: odrzuca go i każe przerwać generowanie."""

    LIMIT = 10  # tyle emoji pod rząd przepuszcza (normalnie model daje 1-4)
    _JOINERS = "\u200d\ufe0e\ufe0f\u20e3"

    def __init__(self) -> None:
        self.held = ""
        self.count = 0
        self.tripped = False

    @classmethod
    def _symbol(cls, ch: str) -> bool:
        return unicodedata.category(ch) in ("So", "Sk", "Cs") or ch in cls._JOINERS

    def feed(self, text: str) -> str:
        out = []
        for ch in text:
            if self.tripped:
                break
            if self._symbol(ch):
                # jedno widoczne emoji: łączniki, warianty, odcienie skóry i znak po ZWJ nie liczą się osobno
                joined = self.held.endswith("\u200d")
                self.held += ch
                if not (joined or ch in self._JOINERS or unicodedata.category(ch) == "Sk"):
                    self.count += 1
                if self.count > self.LIMIT:
                    self.tripped, self.held = True, ""
            elif ch in " \u00a0" and self.held:
                self.held += ch          # „😉 😉 😉” to też pętla
            else:
                out.append(self.held + ch)
                self.held, self.count = "", 0
        return "".join(out)

    def flush(self) -> str:
        held, self.held, self.count = self.held, "", 0
        return held


def close_json(prefix: str) -> str:
    """Końcówka domykająca urwany JSON (otwarty napis, tablice, obiekty); "" gdy nie da się albo nie trzeba."""
    stack, in_str, esc = [], False, False
    for ch in prefix:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if not stack:
        return ""
    return ('"' if in_str else "") + "".join(reversed(stack))


LlmClient = Union[OllamaClient, LlamaCppClient]
