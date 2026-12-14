"""Smoke test + benchmark ai-game-hub na żywo.

Uruchom Huba (start_hub.bat albo ai-game-hub.exe), potem:
    python tests/smoke_test.py [--url http://127.0.0.1:8000] [--runs 3]

Test nie potrzebuje mikrofonu: najpierw generuje polskie zdanie przez TTS,
a potem używa tego nagrania jako "głosu gracza" dla STT i /ws/voice-turn.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time

import httpx
import websockets

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

SCHEMA = {
    "type": "object",
    "properties": {
        "reakcja_npc": {"type": "string"},
        "emocja": {"type": "string", "enum": ["zła", "rozbawiona", "znudzona", "zaskoczona"]},
        "przekonany": {"type": "boolean"},
        "notatka_do_kroniki": {"type": "string"},
    },
    "required": ["reakcja_npc", "emocja", "przekonany", "notatka_do_kroniki"],
}
SYSTEM = ("Jesteś Grażyną, zrzędliwą kontrolerką biletów w tramwaju. Odpowiadasz krótko (1-2 zdania), "
          "potocznie i z humorem, po polsku. W notatce_do_kroniki zapisz jednym zdaniem, co się stało.")
PLAYER = "Dzień dobry, pani kontroler, ja naprawdę miałem bilet, ale zjadł mi go pies."

results: list[tuple[str, bool, str]] = []


def report(name: str, ok: bool, info: str = "") -> None:
    results.append((name, ok, info))
    print(f"  [{'OK' if ok else 'FAIL'}] {name}  {info}")


def stats(xs: list[float]) -> str:
    xs = [x for x in xs if x is not None]
    if not xs:
        return "-"
    return f"mediana {statistics.median(xs):.0f} ms (min {min(xs):.0f}, max {max(xs):.0f})"


async def ws_turn(url: str, path: str, start: dict, audio: bytes | None = None) -> dict:
    events: list[dict] = []
    audio_bytes = 0
    t0 = time.perf_counter()
    first_audio_client = None
    async with websockets.connect(url.replace("http", "ws", 1) + path, max_size=None) as ws:
        await ws.send(json.dumps({"type": "start", **start}))
        if audio is not None:
            for i in range(0, len(audio), 16000):
                await ws.send(audio[i:i + 16000])
            t0 = time.perf_counter()
            await ws.send(json.dumps({"type": "end"}))
        while True:
            msg = await asyncio.wait_for(ws.recv(), timeout=120)
            if isinstance(msg, bytes):
                audio_bytes += len(msg)
                if first_audio_client is None:
                    first_audio_client = (time.perf_counter() - t0) * 1000
                continue
            ev = json.loads(msg)
            events.append(ev)
            if ev["event"] in ("tts_done", "error", "aborted"):
                break
            if ev["event"] == "llm_result" and start.get("tts") is False:
                break
    by = {}
    for e in events:
        by.setdefault(e["event"], e)
    return {"events": events, "by": by, "audio_bytes": audio_bytes, "first_audio_client_ms": first_audio_client}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--voice", default="M3")
    args = ap.parse_args()
    url = args.url.rstrip("/")
    game, session = "smoke", f"s{int(time.time())}"

    async with httpx.AsyncClient(base_url=url, timeout=180) as c:
        print("\n== /health ==")
        h = (await c.get("/health")).json()
        report("health", h["status"] == "ok", f"status={h['status']}")
        g = h["resources"].get("gpu") or {}
        loaded = h["ollama"].get("loaded") or []
        print(f"     VRAM {g.get('vram_used_mb')}/{g.get('vram_total_mb')} MB | Hub RAM {h['resources']['hub_ram_mb']} MB | "
              f"głosy: {', '.join(v['id'] for v in h['voices'])}")
        for m in loaded:
            print(f"     Ollama: {m['name']} -> {m['vram_gb']} GB VRAM ({m.get('on_gpu_percent')}% na GPU), ctx {m['context']}")
        if h["status"] != "ok":
            print("Hub nie jest gotowy:", h.get("errors"))
            return 1

        print("\n== TTS (Supertonic) ==")
        tts_ms = []
        wav = b""
        for i in range(args.runs):
            r = await c.post("/api/tts", json={"text": PLAYER, "voice_id": args.voice, "audio_format": "wav"})
            tts_ms.append(float(r.headers["X-TTS-ms"]))
            wav = r.content
        report("tts wav", r.status_code == 200 and len(wav) > 10000,
               f"{stats(tts_ms)}, audio {r.headers.get('X-Audio-Duration-ms')} ms")
        for fmt in ("ogg", "mp3"):
            r = await c.post("/api/tts", json={"text": "Bilet do kontroli.", "voice_id": "F2", "audio_format": fmt})
            report(f"tts {fmt}", r.status_code == 200 and len(r.content) > 500, f"{len(r.content)} B, {r.headers['X-TTS-ms']} ms")
        piper = [v["id"] for v in (await c.get("/api/voices")).json()["voices"] if v["engine"] == "piper"]
        if piper:
            r = await c.post("/api/tts", json={"text": "Dzień dobry.", "voice_id": piper[0]})
            report("tts piper", r.status_code == 200, f"{r.headers.get('X-TTS-ms')} ms")
        else:
            print("  [--] tts piper  pominięty (Piper opcjonalny, nie zainstalowany)")

        print("\n== STT (Parakeet) ==")
        stt_ms = []
        text = ""
        for i in range(args.runs):
            r = await c.post("/api/stt", content=wav, headers={"Content-Type": "audio/wav"})
            d = r.json()
            stt_ms.append(d.get("ms"))
            text = d.get("text", "")
        # nagranie testowe pochodzi z TTS (za każdym razem trochę inne), więc sprawdzamy zgodność słów, nie dokładny tekst
        norm = lambda s: {w.strip(".,!?„”").lower() for w in s.split()}
        overlap = len(norm(text) & norm(PLAYER)) / len(norm(PLAYER))
        report("stt", overlap >= 0.6, f"{stats(stt_ms)} | zgodność słów {overlap:.0%} | „{text}”")
        silence = (await c.post("/api/tts", json={"text": "", "voice_id": "M1"})).content
        r = await c.post("/api/stt", content=silence, headers={"Content-Type": "audio/wav"})
        report("stt pusta cisza -> 422/400", r.status_code in (400, 422), f"HTTP {r.status_code}")

        print("\n== LLM JSON (think=false) + Kronika ==")
        llm_ms = []
        d = {}
        for i in range(args.runs):
            r = await c.post("/api/npc/turn", json={
                "game_id": game, "session_id": session, "npc_id": "grazyna", "turn_id": f"t{i}",
                "system_prompt": SYSTEM, "user_text": PLAYER, "json_schema": SCHEMA, "think": False})
            d = r.json()
            llm_ms.append(d.get("llm_ms"))
        ok = isinstance(d.get("json_data"), dict) and "reakcja_npc" in d["json_data"] and not d.get("thinking")
        report("npc/turn json", ok, f"{stats(llm_ms)} | {d.get('tokens_per_s')} tok/s")
        print(f"     {json.dumps(d.get('json_data'), ensure_ascii=False)}")
        mem = (await c.get(f"/api/memory/{game}/{session}")).json()
        report("kronika auto (notatka_do_kroniki)", len(mem["chronicle"]) >= 1, f"{len(mem['chronicle'])} wpisów")
        r = await c.post(f"/api/memory/{game}/{session}/chronicle", json={"text": "Gracz Ania użyła zakazanego słowa."})
        report("kronika ręczna", r.status_code == 200)

        print("\n== LLM think=true (porównanie) ==")
        r = await c.post("/api/npc/turn", json={"game_id": game, "session_id": session, "memory_mode": "none",
                                                "system_prompt": SYSTEM, "user_text": PLAYER, "think": True})
        d = r.json()
        report("think=true", r.status_code == 200 and bool(d.get("thinking")),
               f"{d.get('llm_ms')} ms, myślenie {len(d.get('thinking') or '')} znaków")

    print("\n== WS /ws/text-turn (tekst -> LLM -> strumień TTS) ==")
    firsts, totals = [], []
    for i in range(args.runs):
        res = await ws_turn(url, "/ws/text-turn", {
            "game_id": game, "session_id": session, "turn_id": f"ws{i}", "system_prompt": SYSTEM,
            "user_text": PLAYER, "voice_id": args.voice, "memory_mode": "session_chronicle"})
        done = res["by"].get("tts_done", {})
        firsts.append(done.get("first_audio_ms"))
        totals.append(done.get("total_ms"))
    report("text-turn", bool(done) and res["audio_bytes"] > 0,
           f"pierwszy dźwięk {stats(firsts)}; całość {stats(totals)}")

    print("\n== WS /ws/text-turn JSON (pole reakcja_npc czytane w locie) ==")
    firsts = []
    for i in range(args.runs):
        res = await ws_turn(url, "/ws/text-turn", {
            "game_id": game, "session_id": session, "turn_id": f"wsj{i}", "system_prompt": SYSTEM,
            "user_text": PLAYER, "voice_id": args.voice, "json_schema": SCHEMA, "audio_format": "ogg"})
        firsts.append(res["by"].get("tts_done", {}).get("first_audio_ms"))
    report("text-turn json+ogg", res["audio_bytes"] > 0 and res["by"].get("llm_result", {}).get("json_data") is not None,
           f"pierwszy dźwięk {stats(firsts)}")

    print("\n== WS /ws/voice-turn (głos -> STT -> LLM -> TTS) - główny benchmark ==")
    stt_l, first_l, total_l, client_l = [], [], [], []
    for i in range(args.runs):
        res = await ws_turn(url, "/ws/voice-turn", {
            "game_id": game, "session_id": session, "turn_id": f"v{i}", "system_prompt": SYSTEM,
            "voice_id": args.voice}, audio=wav)
        by = res["by"]
        stt_l.append(by.get("transcript", {}).get("stt_ms"))
        first_l.append(by.get("tts_done", {}).get("first_audio_ms"))
        total_l.append(by.get("tts_done", {}).get("total_ms"))
        client_l.append(res["first_audio_client_ms"])
    report("voice-turn", bool(by.get("tts_done")), "")
    print(f"     STT:                     {stats(stt_l)}")
    print(f"     koniec mowy -> 1. dźwięk: {stats(first_l)}   (cel < 1000 ms)")
    print(f"     to samo mierzone u klienta: {stats(client_l)}")
    print(f"     cała tura:               {stats(total_l)}")

    print("\n== voice-turn z przerwaniem po STT (zakazane słowa) ==")
    async with websockets.connect(url.replace("http", "ws", 1) + "/ws/voice-turn", max_size=None) as ws:
        await ws.send(json.dumps({"type": "start", "pause_after_transcript": True, "system_prompt": SYSTEM}))
        await ws.send(wav)
        await ws.send(json.dumps({"type": "end"}))
        evs = []
        while True:
            ev = json.loads(await asyncio.wait_for(ws.recv(), 60))
            evs.append(ev["event"])
            if ev["event"] == "awaiting_decision":
                await ws.send(json.dumps({"type": "abort"}))
            if ev["event"] in ("aborted", "error"):
                break
    report("pause_after_transcript + abort", evs[-1] == "aborted", " -> ".join(evs))

    async with httpx.AsyncClient(base_url=url, timeout=30) as c:
        r = await c.delete(f"/api/memory/{game}/{session}")
        report("reset pamięci", r.status_code == 200, json.dumps(r.json()["deleted"]))
        h = (await c.get("/health")).json()
        g = h["resources"].get("gpu") or {}
        print(f"\nVRAM po teście: {g.get('vram_used_mb')}/{g.get('vram_total_mb')} MB | Hub RAM {h['resources']['hub_ram_mb']} MB")

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} testów OK")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
