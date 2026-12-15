"""LLM: asynchroniczny klient Ollama (stream, JSON Schema, think on/off, kolejka GPU, warmup)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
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
    def __init__(self, cfg: LlmCfg):
        self.cfg = cfg
        self._client = httpx.AsyncClient(base_url=cfg.ollama_url, timeout=httpx.Timeout(cfg.timeout_s, connect=5.0))
        self._gpu_lock = asyncio.Lock()  # jedno zapytanie do GPU naraz
        self.waiting = 0
        self.warm = False
        self.warmup_ms: Optional[int] = None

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
