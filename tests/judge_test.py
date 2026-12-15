"""Test punktacji wieloosobowej i sędziego (Hub musi działać).

  .venv\\Scripts\\python.exe tests\\judge_test.py [--url http://127.0.0.1:8000]

Sprawdza: tablicę wyników, zmiany od gry, sędziego po turze (REST i WS: judging -> score_update),
sędziego na koniec dialogu, punktację zależną od tablicy, extra_properties, reset.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

import httpx
import websockets

sys.stdout.reconfigure(encoding="utf-8")
ok_count = fail_count = 0


def check(name: str, cond: bool, info: str = "") -> None:
    global ok_count, fail_count
    ok_count += cond
    fail_count += not cond
    print(f"  [{'OK' if cond else 'BŁĄD'}] {name}  {info}")


NPC = ("Jesteś Zenonem, zrzędliwym selekcjonerem (ochroniarzem na bramce) w nocnym klubie 'Pod Kogutem'. Gracze próbują Cię przekonać, żebyś ich wpuścił. "
       "Odpowiadasz jednym, maksymalnie dwoma zdaniami, po polsku, z charakterem.")
RULES = ("Gracze próbują przekonać Zenona, selekcjonera nocnego klubu, żeby wpuścił ich na imprezę. Zenon lubi bezczelny humor i pewność siebie, "
         "nie znosi błagania i nudnych wymówek. Za wypowiedź, która mu się spodoba: od +1 do +3. "
         "Za błaganie, nudę albo obrażanie jego klubu: od -1 do -3. Zwykła, obojętna wypowiedź: 0.")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    a = ap.parse_args()
    g, s = "judgetest", f"s{int(time.time())}"
    base = dict(game_id=g, session_id=s, npc_id="zenon", turn_id="bramka", system_prompt=NPC,
                memory_mode="session_chronicle", options={"num_predict": 80})

    async with httpx.AsyncClient(base_url=a.url, timeout=180) as c:
        # 1) rejestracja graczy i zmiana od gry
        for pid, name in (("p1", "Ania"), ("p2", "Bartek"), ("p3", "Celina")):
            r = await c.put(f"/api/scores/{g}/{s}/{pid}", json={"name": name})
        r = await c.post(f"/api/scores/{g}/{s}", json={"changes": [{"player_id": "p3", "delta": 5, "reason": "premia startowa"}]})
        pl = {p["player_id"]: p for p in r.json()["players"]}
        check("tablica + zmiana od gry", r.status_code == 200 and pl["p3"]["score"] == 5 and pl["p1"]["name"] == "Ania",
              str([(p["name"], p["score"]) for p in r.json()["players"]]))

        # 2) sędzia po turze (REST): ostatnia wymiana, z myśleniem
        t = time.perf_counter()
        r = await c.post("/api/npc/turn", json=base | {
            "player_id": "p1", "player_name": "Ania", "user_text": "Wpuść mnie, Zenek, bo i tak jestem najlepszą tancerką w tym mieście, a twój klub tego potrzebuje.",
            "judge": {"rules": RULES, "players": ["p1", "p2", "p3"]}})
        d = r.json()
        j = d.get("judge") or {}
        check("sędzia po turze (REST)", r.status_code == 200 and "changes" in j and j.get("comment") is not None,
              f"NPC: {d.get('text', '')[:70]!r} | sędzia {j.get('judge_ms')} ms, "
              f"zmiany {[(x['player_id'], x['delta']) for x in j.get('changes', [])]} | {str(j.get('comment'))[:70]!r}")
        check("sędzia ocenia tylko mówiącego / znanych", all(x["player_id"] in ("p1", "p2", "p3") for x in j.get("changes", [])))
        check("sędzia myślał", bool(j.get("thinking")), f"{len(j.get('thinking') or '')} znaków myślenia")

        # 3) WS: odpowiedź -> judging -> score_update (kolejność zdarzeń i napięcie)
        ws_url = a.url.replace("http", "ws") + "/ws/text-turn"
        async with websockets.connect(ws_url, max_size=None) as ws:
            await ws.send(json.dumps({"type": "start", **base, "player_id": "p2", "player_name": "Bartek",
                                      "user_text": "Proszę, proszę, błagam, wpuść mnie, mama mi kazała wrócić przed północą...",
                                      "voice_id": "M2", "judge": {"rules": RULES, "players": ["p1", "p2", "p3"]}}))
            order, t0, at = [], time.perf_counter(), {}
            upd = None
            while True:
                m = await asyncio.wait_for(ws.recv(), 180)
                if isinstance(m, bytes):
                    continue
                ev = json.loads(m)
                e = ev["event"]
                if e in ("llm_result", "tts_done", "judging", "score_update", "error"):
                    order.append(e)
                    at[e] = int((time.perf_counter() - t0) * 1000)
                if e == "score_update":
                    upd = ev
                    break
                if e == "error":
                    break
        check("WS: llm_result -> tts_done -> judging -> score_update",
              order == ["llm_result", "tts_done", "judging", "score_update"],
              f"{order} | napięcie (judging->wynik) {at.get('score_update', 0) - at.get('judging', 0)} ms")
        if upd:
            print(f"       werdykt: {[(x['player_id'], x['delta'], x.get('reason')) for x in upd['changes']]} | {upd.get('comment')!r}")

        # 4) sędzia na koniec dialogu + punktacja zależna + extra_properties
        r = await c.post("/api/judge", json={
            "game_id": g, "session_id": s, "turn_id": "bramka", "scope": "dialog", "players": ["p1", "p2", "p3"],
            "rules": RULES + " NA KONIEC DIALOGU: lider tablicy traci 2 punkty za pychę, a gracz, który najbardziej rozbawił "
                             "Zenona, dostaje +2. Ustal też, kogo Zenon ostatecznie wpuszcza.",
            "extra_properties": {"wpuszczeni": {"type": "array", "items": {"type": "string"}}}})
        j = r.json()
        check("sędzia na koniec dialogu", r.status_code == 200 and "wpuszczeni" in (j.get("json_data") or {}),
              f"{j.get('judge_ms')} ms | zmiany {[(x['player_id'], x['delta']) for x in j.get('changes', [])]} | "
              f"wpuszczeni {(j.get('json_data') or {}).get('wpuszczeni')}")

        # 5) NPC widzi punktację + historia z imionami
        r = await c.get(f"/api/scores/{g}/{s}")
        sc = r.json()
        check("historia punktów", len(sc["history"]) >= 1, " | ".join(f"{p['name']}: {p['score']}" for p in sc["players"]))
        mem = (await c.get(f"/api/memory/{g}/{s}")).json()
        first = mem["turns"]["bramka"][0]["content"]
        check("wypowiedź z imieniem gracza w pamięci", first.startswith("[Ania (p1)]"), repr(first[:40]))

        # 6) błędy: brak graczy / brak dialogu
        r = await c.post("/api/judge", json={"game_id": g, "session_id": "pusta", "rules": "x", "scope": "dialog"})
        check("sędzia bez graczy -> 400", r.status_code == 400, r.json().get("detail", "")[:60])

        # 7) reset czyści punkty
        r = await c.delete(f"/api/memory/{g}/{s}")
        check("reset czyści punkty", r.json()["deleted"].get("players") == 3, str(r.json()["deleted"]))

    print(f"\n{ok_count}/{ok_count + fail_count} testów OK")
    sys.exit(1 if fail_count else 0)


if __name__ == "__main__":
    asyncio.run(main())
