# ai-game-hub — kontrakt API (v1)

To jest dokumentacja wejściowa (specyfikacja techniczna) dla projektów gier, które łączą się z Hubem.
Praktyczny poradnik krok po kroku z przykładami kodu i checklistą dla twórców gier znajdziesz w **[GAME_DEV_GUIDE.md](GAME_DEV_GUIDE.md)**.

Hub to lokalny serwer AI: **STT** (polska mowa → tekst), **LLM** (Gemma 4 12B przez Ollamę), **pamięć** (SQLite) i **TTS** (tekst → głos).
Nie zawiera żadnej logiki gier.

- Adres lokalny: `http://127.0.0.1:8000` (gry PC / Sandbox 3D; tylko ten komputer)
- Telefony w domowym Wi-Fi (auto-HTTPS): `https://<IP-PC>:8001` — działa zawsze razem z adresem lokalnym (wyłącza go `--no-phones` albo `server.phones: false`; port: `server.phone_port`). Certyfikat do pobrania z `GET /tls/cert.pem`.
- Przez internet: stały adres bramki Cloudflare Worker lub bezpośredni adres tunelu `https://<losowy>.trycloudflare.com`
- Interaktywna dokumentacja API: `GET /docs`
- Strona testowa: `GET /playground`

---

## 0. Autoryzacja, prywatność i limity

| Skąd przychodzi żądanie | Wymagany klucz |
|---|---|
| `127.0.0.1` (ta sama maszyna) | nie, chyba że `security.require_key_for_localhost: true` |
| tunel Cloudflare / LAN | `X-API-Key: <security.api_key>` (albo `?api_key=...` w URL) |

- **Kod parowania:** gdy `security.api_key` jest puste, Hub sam losuje klucz (`data/pairing_key.txt`) i używa go jako `api_key`. Kody QR z Huba zawierają go w `?api_key=`, a logi pokazują `api_key=***`.
- Bez żadnego klucza połączenia z zewnątrz dostają **403**.
- Ruch z tunelu rozpoznawany jest po nagłówkach `cf-connecting-ip`, `cf-ray` lub `x-forwarded-for`.
- Przeglądarka nie wyśle własnego nagłówka w WebSocket, więc dla WS (i opcjonalnie REST) działa `?api_key=...` w URL. Playground automatycznie przekazuje `?api_key=` z paska adresu do wszystkich żądań REST i WS.
- **Tryb tylko domowe Wi-Fi (`security.lan_only: true`):** odrzuca (`403`) wszelki ruch spoza `127.0.0.1` i sieci prywatnych LAN (`192.168.x.x`, `10.x.x.x`), a także żądania z nagłówkami proxy (`cf-connecting-ip`, `x-forwarded-for`).
- **Ochrona `/playground`, `/docs` i `/openapi.json` (`restrict_docs_and_playground_externally: true`):** gdy ustawiony jest `api_key`, strony `/playground`, `/docs` i `/openapi.json` z zewnątrz wymagają klucza (biblioteka gier `/` jest publiczna) (`?api_key=...` albo nagłówek `X-API-Key`).
- **Ochrona `/health` (`redact_external_health: true`):** z zewnątrz bez poprawnego klucza `/health` zwraca tylko minimalny status (`status`, `uptime_s`, gotowość silników, listę głosów i `redacted: true`), ukrywając ścieżki dyskowe, RAM/GPU, listę modeli Ollamy i adres tunelu. Z localhosta lub z poprawnym kluczem zwraca pełne dane.
- **CORS:** domyślnie przepuszcza `localhost`, `127.0.0.1` i `https://*.pages.dev`. W `config.local.yaml` zawęź regex wyłącznie do domeny swojej gry / Workera.
- **Bramka Cloudflare Worker:** przy dostępie przez Workera proxy gra wysyła hasło pokoju w `X-Game-Key` (REST) lub `?game_key=` (WebSocket), a Worker dokleja prawdziwy `X-API-Key` po stronie serwera.

### Limity wejścia (ochrona pamięci i GPU)

| Pole / Endpoint | Limit | Kod błędu po przekroczeniu |
|---|---|---|
| Audio w `POST /api/stt` i `WS /ws/voice-turn` | **25 MB** | `413` (REST) / `error: audio_too_large` (WS) |
| `text` w `POST /api/tts` | **4 000 znaków** | `400` |
| `user_text` w turze NPC (REST / WS) | **8 000 znaków** | `400` / `error: bad_request` |
| `system_prompt` w turze NPC (REST / WS) | **16 000 znaków** | `400` / `error: bad_request` |
| `text` w `POST /api/memory/.../chronicle` | **2 000 znaków** | `400` |
| Równoległe tury na tym samym WS | Kolejka **FIFO** (kolejność gwarantowana; `abort` przerywa natychmiast) | – |

---

## 1. Wspólny obiekt `TurnConfig`

Używany przez `POST /api/npc/turn`, `WS /ws/text-turn` i `WS /ws/voice-turn`.
Wszystkie pola są opcjonalne poza `user_text`, które jest wymagane tylko w trybach tekstowych.

```jsonc
{
  "game_id": "party",                  // identyfikator gry
  "session_id": "room-42",             // sesja / pokój / zapis gry
  "npc_id": "grazyna",                 // wymagane w memory_mode=npc_private
  "turn_id": "t7",                     // session_chronicle: ta sama rozmowa = ten sam turn_id
  "system_prompt": "Jesteś Grażyną...",
  "user_text": "Dzień dobry...",       // text-turn / npc/turn
  "memory_mode": "session_chronicle",  // session_chronicle | npc_private | none
  "world_context": "Piątek, 23:40, tramwaj 50",
  "save_memory": true,
  "player_id": "p1",                   // kto mówi (gry wieloosobowe) - patrz "Punkty graczy i sędzia"
  "player_name": "Ania",
  "show_scores_to_npc": false,         // NPC widzi aktualną punktację graczy
  "state_fields": ["zlosc"],           // pola JSON pamiętane jako stan NPC wobec gracza (emocje, relacja)
  "judge": null,                       // ocena punktowa po odpowiedzi NPC

  // LLM
  "json_schema": { ... },              // włącza Structured Output (JSON Schema)
  "speech_field": "reakcja_npc",       // które pole JSON czytać na głos (domyślnie wykrywane)
  "chronicle_field": "notatka_do_kroniki", // pole JSON dopisywane automatycznie do Kroniki
  "think": false,                      // true | false | "low" | "medium" | "high" | null (= config.yaml); patrz niżej
  "model": null,                       // ignorowane/odrzucane, gdy allow_runtime_model_switch=false
  "options": {"temperature": 0.9, "num_predict": 200}, // nadpisanie parametrów Ollamy (bez num_ctx)
  "stream_tokens": false,              // WS: wysyłaj llm_token
  "stream_thinking": false,            // WS: wysyłaj llm_thinking (gdy think włączone)

  // TTS
  "tts": true,                         // false = bez audio
  "voice_id": "babcia",                // patrz sekcja "Głosy postaci" niżej
  "pitch": 0.9,                        // 0.7..1.4; <1 starszy/niższy, >1 młodszy/wyższy; null = z presetu / 1.0
  "speed": 1.05,                       // null = z presetu / config.yaml
  "tts_steps": 5,                      // 1..32; mniej = szybciej, więcej = lepsza jakość
  "audio_format": "wav",               // wav (localhost) | ogg (Opus, ~10x mniejszy, telefony) | mp3

  // tylko voice-turn
  "input_format": "auto",              // auto (WebM/Opus, OGG, WAV, MP3...) | pcm16
  "input_sample_rate": 16000,          // dla pcm16 (s16le mono)
  "pause_after_transcript": false,     // true = Hub czeka na decyzję gry po transkrypcji
  "stt_hint": "Zenon, Grażyna, klub Pod Kogutem", // słowa z gry dla Whispera: imiona, nazwy (≤ 400 znaków); bez słów,
                                                  // za które gra daje punkty lub kary - podpowiedź zwiększa szansę, że padną
  "image": "data:image/jpeg;base64,..."           // opcjonalnie: obrazek do tej tury (np. zrzut ekranu gry), patrz niżej
}
```

### Głosy postaci (`voice_id`)

| Forma | Przykład | Opis |
|---|---|---|
| głos bazowy | `"F3"`, `"M2"` | Supertonic 3: **F1–F5 damskie**, **M1–M5 męskie** |
| mieszanka | `"F2:0.7+F4:0.3"`, `"M1+F1"` | uśrednienie stylów głosów, czyli nowa barwa. Wagi są opcjonalne |
| Piper (opcjonalny, osobna instalacja `piper-tts`, GPL-3.0) | `"piper:gosia"` (♀), `"piper:darkman"`, `"piper:mc_speech"` | zapasowy silnik; tylko gdy zainstalowany |
| **preset postaci** | `"babcia"`, `"dziadek"`, `"dziewczynka"`, `"chlopiec"`, `"nastolatka"`, `"nastolatek"`, `"mloda_kobieta"`, `"mlody_mezczyzna"`, `"kobieta"`, `"mezczyzna"`, `"grazyna"`, `"menel"`, `"kanar"` | zdefiniowane w `config.yaml → tts.presets` (głos + wysokość + tempo + płeć + wiek) |

**Wiek** odwzorowuje `pitch`: niższy głos brzmi starzej i grubiej, wyższy młodziej. Tempo mowy się przy tym nie zmienia.
Pola `pitch` / `speed` w żądaniu nadpisują wartości presetu.
Lista głosów i presetów: `GET /api/voices` (albo `/health` → `voices`, `voice_presets`).

Zalecenie dla gier: każda postać NPC ma w danych gry własny `voice_id` (preset albo mieszankę) i opcjonalnie `pitch`, dzięki czemu postacie brzmią różnie.

### Tryby pamięci

> **Otwarty świat (dziesiątki NPC):** w `npc_private` każdy NPC widzi tylko swoje rozmowy, swoje podsumowanie i swój stan wobec gracza, a do tego **wspólną Kronikę** (zdarzenia świata dodane przez grę albo przez pole `notatka_do_kroniki`). Kontekst jednego NPC nie rośnie z liczbą NPC w świecie.


| Tryb | Co trafia do promptu | Co jest zapisywane |
|---|---|---|
| `session_chronicle` (gry imprezowe) | `system_prompt` + `world_context` + **Kronika Sesji** (ostatnie 30 wpisów) + historia **tylko bieżącego `turn_id`** | wymiana w historii `turn_id`; pole `chronicle_field` z JSON-a trafia do Kroniki |
| `npc_private` (sandbox) | `system_prompt` + `world_context` (zapamiętany per NPC) + `summary` NPC + ostatnie 12 wymian z **tym** NPC | wymiana w prywatnej historii `(game_id, session_id, npc_id)` |
| `none` | `system_prompt` + `world_context` | nic |

Nowy `turn_id` daje czystą rozmowę: nowy NPC nie widzi cudzej historii, tylko Kronikę.
Brak `turn_id` w `session_chronicle` oznacza jednorazową wymianę bez historii.

---

## 2. REST

### `GET /health`
Zawsze bez klucza.

```json
{
  "status": "ok",                       // ok | starting | degraded
  "engines": {
    "stt": {"ready": true, "engine": "parakeet-tdt-0.6b-v3 (CPU int8) + zapasowy whisper"},
    "tts": {"ready": true, "engine": "supertonic", "fallback": "piper", "default_voice": "M1"},
    "llm": {"ready": true, "warm": true, "model": "muse-glimmer-1.5-30b", "backend": "llamacpp",
            "fallback_reason": null, "fallback_kind": null, "reasoning_effort": "low", "think_default": false,
            "num_ctx": 32768, "allow_runtime_model_switch": false, "queue_waiting": 0, "vision": false}
  },
  "voices": [{"id": "F1", "engine": "supertonic", "gender": "female"}, {"id": "piper:gosia", "engine": "piper"}],
  "models": {"parakeet": {"path": "...", "ok": true, "source": "hf-cache"}},
  "llm_server": {"backend": "llamacpp", "reachable": true, "version": "llama.cpp b13536-...", "models": [...],
                 "loaded": [{"name": "muse-glimmer-1.5-30b", "size_gb": 13.35, "context": 32768}]},
  "ollama": { ... },                    // to samo co llm_server (stara nazwa, zostaje dla zgodności)
  "ollama_env": null,                   // wskazówki dla Ollamy; null, gdy działa llama-server
  "resources": {"hub_ram_mb": 1250, "gpu": {"vram_used_mb": 10100, "vram_total_mb": 16303}},
  "tunnel": {"enabled": false, "url": null}
}
```

Przed pierwszą turą gra powinna poczekać na `status == "ok"`. W stanie `starting` silniki jeszcze się rozgrzewają, zwykle przez 10–30 s.

**Silnik LLM.** `engines.llm.backend` to `llamacpp` (Muse w `llama-server`, domyślnie) albo `ollama`.
Gdy `llama-server` nie wystartuje, Hub przechodzi na model zapasowy z Ollamy: wtedy `backend` = `ollama`,
a `fallback_reason` mówi dlaczego. `fallback_kind`: `missing` (Muse jeszcze niepobrana - kreator modeli),
`too_small` (karta poniżej 16 GB VRAM, Gemma jest tu właściwym modelem) albo `failed` (pliki są, ale serwer nie wstał,
np. karta zajęta przez inny program). Gra nie musi nic zmieniać: żądania i odpowiedzi są takie same.

**Wizja (opcja).** `engines.llm.vision = true`, gdy użytkownik włączył w Hubie **⚙️ Ustawienia → Postacie widzą obraz z gry**
(Muse ładuje wtedy projektor obrazu na procesor; przy braku pliku Hub pobiera go po potwierdzeniu, ok. 1,7 GB).
Gra może wtedy dołączyć do tury pole `image`: JPEG lub PNG jako data URL albo czysty base64, do 3 MB tekstu.
Obrazek trafia do ostatniej wypowiedzi gracza tylko w tej turze i nie jest zapisywany w pamięci rozmowy.
Zalecana szerokość to ok. 384 px: odpowiedź trwa wtedy ok. 4 s dłużej (512 px ok. 8 s). Gdy `vision = false`, Hub pole pomija.
Co jest na obrazku, gra opisuje sama w `world_context` (np. „to widok zza pleców gracza”). Lokalny Hub ma też
`GET/POST /api/vision` (`{"enabled": true}`) do przełącznika w Ustawieniach.

Sędzia startuje od razu po odpowiedzi NPC, równolegle z syntezą mowy; zdarzenia `judging` / `score_update` i tak przychodzą po `tts_done`.
Pola tekstowe werdyktu mają limity długości, a powtórzoną w kółko frazę Hub przycina do jednej (Muse czasem się zapętla).
`num_predict` ogranicza samą odpowiedź także przy Muse; odpowiedź ucięta przez limit albo pętlę emoji ma domknięty JSON
i `done_reason` = `length` / `loop`.

Muse **zawsze** krótko rozumuje przed odpowiedzią. Pole `think` wybiera poziom tego rozumowania:
`false`/`null` = `llm.reasoning_effort` z configu (`low`), bez zdarzeń `llm_thinking`; `true` = `high`;
`"low" | "medium" | "high"` = ten poziom. Myśli trafiają do `thinking` / `llm_thinking` tylko wtedy, gdy żądanie o nie prosi
(`think` różne od `false`). Do `num_predict` Hub dolicza `llm.reasoning_reserve` tokenów na rozumowanie,
więc limit długości dotyczy samej odpowiedzi. Z Muse pierwszy token odpowiedzi przychodzi po ~3–6 s (Gemma: ~0,3 s).

### `POST /api/stt`
Body: surowe audio (`Content-Type: audio/webm`, `audio/wav`, `audio/ogg`...) **albo** `multipart/form-data` z plikiem.
Dla surowego PCM s16le mono dodaj `?pcm_rate=16000`.
Słowa z gry (imiona postaci, nazwy miejsc) podaj w `?hint=Zenon, Grażyna` (≤ 400 znaków) - to samo co `stt_hint` w turze.

Whisper dostaje podpowiedź słownictwa (`stt.whisper_prompt`, domyślnie potoczne przekleństwa pisane wprost) i słowa z gry
na jej końcu. Rzadkie imiona rozpoznaje wtedy wyraźnie lepiej (test: błąd słów 22,6% → 12,1%). Filtr zmyśleń
(`stt.hallucination_filter`) wyrzuca typowe teksty z napisów filmowych („Dziękuję za oglądanie”, „Napisy wykonane przez…”,
„Wszelkie prawa zastrzeżone”), powtórzoną podpowiedź i fragmenty, których model sam jest bardzo niepewny.
Każde nagranie rozpoznawane jest od zera (bez kontekstu poprzedniego).

- `200` → `{"text": "Dzień dobry...", "ms": 180, "audio_s": 2.4}`
- `422` → `{"error": "empty_audio", "message": "Nie wykryto mowy..."}` (cisza / szum)
- `400` → niepoprawny plik audio

### `POST /api/tts`
```json
{"text": "Bilet do kontroli!", "voice_id": "kanar", "pitch": null, "speed": null, "steps": 5, "audio_format": "ogg"}
```
Zwraca bajty audio (`audio/wav` | `audio/ogg` | `audio/mpeg`) z nagłówkami:
`X-TTS-ms`, `X-Sample-Rate`, `X-Voice-Id`, `X-Audio-Duration-ms`.

### `GET /api/voices`
`{"voices": [{"id": "F1", "engine": "supertonic", "gender": "female"}, ...], "presets": [{"id": "babcia", "voice": "F4", "pitch": 0.9, "speed": 0.92, "gender": "female", "age": "70+", "ok": true}, ...], "default_voice": "M1"}`

### `POST /api/npc/turn`
Body: `TurnConfig` z `user_text`. Odpowiedź przychodzi w całości, bez strumienia.
Audio jest dołączane tylko wtedy, gdy podano `voice_id`.

```json
{
  "text": "No to niech pies zapłaci za przejazd!",
  "json_data": {"reakcja_npc": "...", "emocja": "zła", "przekonany": false, "notatka_do_kroniki": "..."},
  "raw": "{...}",
  "speech_field": "reakcja_npc",
  "thinking": null,
  "llm_ms": 2300, "first_token_ms": 80, "tokens_per_s": 75.1, "output_tokens": 95, "prompt_tokens": 210,
  "chronicle_id": 17,
  "total_ms": 2310,
  "audio_b64": "UklGR...", "audio_format": "wav", "first_audio_ms": 900
}
```
Błędy: `400` (zły głos, brak `npc_id` w `npc_private`), `502` (Ollama nie działa / błąd modelu).

### Pamięć
| Metoda | Ścieżka | Opis |
|---|---|---|
| `GET` | `/api/memory/{game_id}/{session_id}` | `{chronicle: [...], turns: {turn_id: [msgs]}, npcs: {npc_id: {summary, world_context, history}}}` |
| `DELETE` | `/api/memory/{game_id}/{session_id}` | reset całej sesji; `?turn_id=` albo `?npc_id=` czyści tylko jedną rozmowę / NPC |
| `POST` | `/api/memory/{game_id}/{session_id}/chronicle` | `{"text": "Gracz Ania użyła zakazanego słowa", "npc_id": null, "turn_id": null}` → `{"id": 18}` |
| `PUT` | `/api/memory/{game_id}/{session_id}/npc/{npc_id}` | `{"summary": "...", "world_context": "..."}`: podsumowanie i kontekst NPC (sandbox) |

### Punkty graczy i sędzia

Hub **nie zna zasad żadnej gry**. Daje trzy ogólne klocki, a gra składa z nich swoją mechanikę:
1. **Gracze w turze:** `player_id` i `player_name`. Wypowiedź trafia do historii jako `[Ania (p1)] ...`, więc w grze wieloosobowej NPC i sędzia wiedzą, kto mówi.
2. **Tablica wyników sesji** w SQLite: punkty każdego gracza plus historia zmian z uzasadnieniem i źródłem (`judge` | `game`).
3. **Sędzia:** osobne wywołanie LLM, które według zasad gry (`rules`) przyznaje albo odbiera punkty. Widzi tablicę wyników, więc punktacja może zależeć od innych graczy, np. „lider traci 2 punkty”.

Gra bez punktów, np. wolny świat, po prostu nie wysyła `judge`. Flaga typu „przekonany” to zwykłe pole w `json_schema` NPC albo w `judge.extra_properties`.

```jsonc
"judge": {
  "rules": "Zenon lubi bezczelny humor, nie znosi błagania. Spodobało się: +1..+3, błaganie: -1..-3.",
  "players": ["p1", "p2", "p3"],   // kogo wolno oceniać; null = gracze z tablicy
  "scope": "turn",                 // turn: ostatnia wymiana | dialog: cała rozmowa
  "context_messages": 10,          // scope=turn: sędzia widzi tyle wcześniejszych wiadomości (powtórki, nawiązania)
  "think": "low",                  // sędzia myśli (false | "low" | true)
  "think_budget_ms": 5000,         // po tym czasie Hub ucina myślenie i prosi o werdykt; 0 = bez limitu
  "min_delta": -5, "max_delta": 5, // Hub przycina zmiany do tych granic
  "show_scores": true,             // sędzia widzi aktualną punktację (punktacja zależna)
  "extra_properties": {"wpuszczeni": {"type": "array", "items": {"type": "string"}}}, // dodatkowe pola werdyktu
                                    // pole tekstowe bez enum/maxLength dostaje maxLength 300 (reason: 220, comment: 300)
  "apply": true,                   // false = tylko propozycja, punkty bez zmian
  "stream_thinking": false         // WS: zdarzenia judge_thinking
}
```

**Kto mówi:** gdy tura ma `player_id` / `player_name`, Hub dopisuje NPC do kontekstu „TERAZ MÓWI DO CIEBIE: Ania” i oznacza wypowiedzi w historii `[Ania (p1)]`. W grze turowej NPC nie myli graczy.

**Emocje i stan NPC (`state_fields`):** gra dodaje do `json_schema` np. `"zlosc": {"type": "integer", "minimum": 0, "maximum": 10}` i podaje `"state_fields": ["zlosc"]`.
- Hub zapamiętuje wartości dla pary NPC i gracz, więc Zenon może być wściekły na Bartka i spokojny wobec Ani.
- W następnej turze podaje je NPC jako „TWÓJ AKTUALNY STAN WOBEC Ania: zlosc: 7”.
- `llm_result` zawiera `npc_state` (nowy stan) i `npc_state_prev` (poprzedni).
- Gra może ustawić stan sama: `PUT /api/memory/{game}/{session}/npc/{npc_id}/mood?player_id=p1` z body `{"values": {"zlosc": 0}}`.
- Stany są widoczne w `GET /api/memory/...` w polu `moods`.

**Przebieg tury z sędzią (WS):** `llm_result` → `audio`… → `tts_done` → **`judging`** (moment napięcia, gra może pokazać „NPC ocenia…”) → **`score_update`**.
Odpowiedź NPC gracz słyszy od razu, a sędzia ocenia, gdy dźwięk już leci. Kolejna tura czeka na werdykt, bo GPU obsługuje jedno zapytanie naraz.

`score_update`:
```jsonc
{
  "event": "score_update", "applied": true,
  "changes": [{"player_id": "p2", "delta": -2, "reason": "Za dużo błagania.", "total": -4}],
  "scores": [{"player_id": "p3", "name": "Celina", "score": 5}, ...],  // posortowane malejąco
  "comment": "Mniej błagania, więcej pewności siebie!",               // werdykt do pokazania graczom
  "json_data": {...},             // pełny JSON sędziego (z extra_properties)
  "thinking": "...", "think_cut": true, "retried_without_think": true,
  "judge_ms": 7400, "rejected": null  // rejected = zmiany odrzucone (nieznany gracz)
}
```
REST `POST /api/npc/turn` z `judge` zwraca to samo w polu `judge`.

**Ocena na koniec dialogu** (zwykle co dialog, nie co turę):
- REST: `POST /api/judge`
- WS (text-turn i voice-turn): `{"type": "judge", ...}`

Pola są jak w `judge`, a do tego `game_id`, `session_id`, `turn_id` (session_chronicle) albo `npc_id` + `memory_mode: "npc_private"`. Gra może też podać własny zapis rozmowy w polu `transcript`. Domyślnie `scope: "dialog"`.

| Metoda | Ścieżka | Opis |
|---|---|---|
| `GET` | `/api/scores/{game_id}/{session_id}` | `{players: [{player_id, name, score}], history: [{player_id, delta, total, reason, source, ...}]}` |
| `POST` | `/api/scores/{game_id}/{session_id}` | zmiany od gry (jej własne premie i kary): `{"changes": [{"player_id": "p1", "delta": 3, "reason": "..."}]}` |
| `PUT` | `/api/scores/{game_id}/{session_id}/{player_id}` | rejestracja gracza i ustawienie wyniku: `{"name": "Ania", "score": 0}` |
| `POST` | `/api/judge` | ocena na żądanie (patrz wyżej) |

`DELETE /api/memory/{game_id}/{session_id}` czyści też punkty.

**Czasy sędziego** (Gemma 12B):
| Tryb | Czas oceny |
|---|---|
| `think: false` | ~2–3.5 s |
| `think: true`, `think_budget_ms: 5000` | ~7–8.5 s |
| `think: true` bez limitu | 18–45 s, Gemma myśli bardzo długo |

W testach wszystkie trzy tryby dały prawie identyczne werdykty.

### Gry podawane przez Hub

| Adres | Opis |
|---|---|
| `GET /` lub `GET /games` | Biblioteka gier z kodami QR (ta sama strona, co w oknie aplikacji). |
| `GET /games/{id}/...` | Statyczne pliki gry (tylko odczyt; bez plików ukrytych, skryptów, kluczy i konfiguracji). |
| `GET /api/games` | `{"games": [{"id", "name", "description", "icon", "version", "url", "thumbnail", "phone_url", "phone_url_plain", "qr"}], "lan", "phone_mic_ok", "key_included", ...}` |
| `GET /api/games/{id}/info` | Dane połączenia jednej gry: `local_url`, `phone_url`, `phone_url_plain`, `key_included`, `phone_mic_ok`, `qr`, `hub: {running, scheme, status}`. |

Adresy nie wymagają `X-API-Key`. Pola `phone_url`, `phone_url_plain` i `qr` są wypełnione tylko dla żądań z komputera z Hubem
i tylko wtedy, gdy działa nasłuch dla telefonów (domyślnie `https://<IP-PC>:8001`); w pozostałych przypadkach mają wartość `null`.
`GET /health` zwraca też `version` (wersja Huba, np. `"1.6.0"`) i `phones: {active, url, error}`.

`GET /api/network[?refresh=1]` (tylko z komputera z Hubem, z zewnątrz `403`): `{"status": "ok|missing|blocked|unknown|checking", "category": "Public|Private|DomainAuthenticated", "category_pl", "public", "message", "lan_ip", "phones_active", "phone_port", "can_fix"}` — czy zapora Windows wpuści telefony.

**Kreator modeli** (tylko z komputera z Hubem, z zewnątrz `403`):

| Adres | Opis |
|---|---|
| `GET /api/setup` | `hardware` (GPU, VRAM, RAM), `places` (foldery modeli i wolne miejsce), `ollama` (zainstalowana, działa, modele), `components` (`llm`/`stt`/`tts`/`vad`: `status`, `current`, `recommended`, dla `llm` także `choices`), `ready`, `jobs` (postęp pobierania), `model_scan`. |
| `POST /api/setup/download` | `{"component": "llm"\|"stt"\|"tts"\|"vad", "model"?: "gemma4:12b-it-qat"}` → `202 {"status": "running"}` albo `{"status": "done"}`, gdy model już jest (wtedy nic nie pobiera). `507` przy braku miejsca. |
| `POST /api/setup/ollama` | `{"action": "start"\|"install"}` — uruchamia albo instaluje Ollamę (winget). |
| `GET /api/games/installs` | Zadania instalacji gier (`jobs`: `repo`, `action`, `status`, `percent`, `message`), `git` (czy jest Git), `games_dir`, `available` (gry z `games.github`: `repo`, `name`, `state` = `available`/`installed`/`local`, `update` = na GitHubie jest nowsza wersja), `updates_checking`, `updates_checked_at`. |
| `GET /api/app/update` | Wersja Huba i stan samoaktualizacji: `current`, `available`, `latest`, `notes`, `page`, `size`, `status` (`idle`/`checking`/`downloading`/`installing`/`error`), `message`, `percent`, `checked_at`, `can_install`, `reason`. Tylko z tego komputera i z własnej strony Huba. |
| `POST /api/app/update/check` | Sprawdza teraz najnowsze wydanie Huba na GitHubie (bez pobierania). Zwraca to samo co `GET /api/app/update`. |
| `POST /api/app/update/install` | Pobiera instalator nowej wersji, sprawdza sumę SHA-256 i uruchamia go (okienko UAC); Hub potem się zamyka. `409`, gdy nie ma nowszej wersji albo to wersja przenośna / tryb deweloperski. |
| `POST /api/updates/refresh` | Okno Huba wróciło na wierzch: w tle sprawdza gry (gdy ostatnie sprawdzenie ma ponad 5 min) i Huba (ponad 15 min). Odpowiada od razu `202 {"started": ["games", "hub"]}`; wynik w `GET /api/games` i `GET /api/app/update`. Nic nie pobiera. Tylko z tego komputera. |
| `POST /api/games/check-updates` | Sprawdza teraz, czy zainstalowane gry mają nowszą wersję na GitHubie (bez pobierania): `{"updates": liczba, "checked_at"}`. Wynik trafia też do `GET /api/games` jako `source.update`. Tylko z tego komputera. |
| `POST /api/games/install` | `{"repo": "autor/gra"}` - tylko repozytorium z listy `games.github` → `202` zadanie. `400`: spoza listy albo już zainstalowana. |
| `POST /api/games/{id}/update` | Pobiera najnowszą wersję gry zainstalowanej z GitHuba. |
| `DELETE /api/games/{id}` | Usuwa grę zainstalowaną przez Hub (innych nie rusza). |
| `POST /api/games/git/install` | Instaluje Git przez winget (do prywatnych gier). |
| `POST /api/models/scan` | Szuka brakujących modeli na dyskach w tle (tylko odczyt). |
`qr` to lista wierszy ze znakami `0`/`1`. Przy `security.lan_only: true` adresy działają wyłącznie z sieci lokalnej.

### `POST /admin/shutdown`
Domyślnie wyłączony (`404`). Po włączeniu `security.admin.enabled: true` wymaga nagłówka `X-Admin-Key`.

---

## 3. WebSocket

Wszystkie wiadomości tekstowe to JSON. Audio idzie jako **ramki binarne**.

### Zdarzenia wysyłane przez Hub

| `event` | Pola | Kiedy |
|---|---|---|
| `started` | – | przyjęto `start` |
| `transcript` | `text`, `stt_ms`, `audio_s` | voice-turn: po STT. Gra może tu sprawdzić zakazane słowa |
| `awaiting_decision` | `hint` | voice-turn z `pause_after_transcript: true` |
| `llm_token` | `text` | gdy `stream_tokens: true` |
| `llm_thinking` | `text` | gdy model myśli i `stream_thinking: true` |
| `audio` | `seq`, `text`, `format`, `sample_rate`, `bytes`, `duration_ms`, `synth_ms`, `at_ms` | **zaraz po nim przychodzi 1 ramka binarna** z tym fragmentem audio (zdanie) |
| `llm_result` | jak w `/api/npc/turn` + `at_ms` | koniec generowania LLM |
| `tts_done` | `first_audio_ms`, `total_ms`, `chunks`, `tts_ms_sum`, `audio_bytes`, `format`, `voice_id` | koniec tury |
| `judging` | `scope`, `players` | sędzia zaczął oceniać (po `tts_done`) |
| `judge_thinking` | `text` | myśli sędziego, gdy `judge.stream_thinking: true` |
| `score_update` | patrz „Punkty graczy i sędzia” | werdykt i nowa tablica wyników |
| `aborted` | – | tura przerwana |
| `error` | `code`, `message` | `bad_request`, `bad_audio`, `empty_audio`, `stt_not_ready`, `llm_error`, `bad_voice`, `audio_too_large`, `judge_error`, `unauthorized` |
| `pong` | – | odpowiedź na `{"type":"ping"}` |

**Kolejność:** pierwsze zdania `audio` przychodzą **zanim** skończy się LLM. Synteza startuje po pierwszym zdaniu, a pierwszy kawałek może kończyć się na przecinku. `llm_result` przychodzi, gdy model skończy pisać, a `tts_done` zamyka turę.

Wszystkie `*_ms` / `at_ms` liczone są od końca nagrania gracza (voice-turn) albo od otrzymania `start` (text-turn).

Każdy fragment audio jest **samodzielnym plikiem** (WAV / OGG / MP3). Odtwarzaj je po kolei w kolejce, np. `AudioContext.decodeAudioData` i `start(playHead)`.

### `WS /ws/text-turn` (tekst → LLM → strumień TTS)

```
klient → {"type": "start", ...TurnConfig, "user_text": "..."}
hub    → started → [audio + <binary>]* → llm_result → [audio + <binary>]* → tts_done
klient → {"type": "abort"}     // w dowolnym momencie: przerywa turę (event: aborted)
```
Połączenie można wykorzystywać dla kolejnych tur.

### `WS /ws/voice-turn` (audio → STT → LLM → TTS)

```
klient → {"type": "start", ...TurnConfig}
klient → <binary> <binary> ...   // np. MediaRecorder(audio/webm;codecs=opus) z timeslice 200 ms
klient → {"type": "end"}         // koniec mowy - od tej chwili liczony jest czas
hub    → transcript
         [awaiting_decision]     // tylko przy pause_after_transcript: true
klient → {"type": "continue"}    // opcjonalnie {"type":"continue","user_text":"poprawiony tekst"}
       | {"type": "abort"}       // np. gracz użył zakazanego słowa → event: aborted, LLM nie startuje
hub    → [audio + <binary>]* → llm_result → ... → tts_done
```

**Gra z zakazanymi słowami:** ustaw `pause_after_transcript: true`, sprawdź `transcript.text` po swojej stronie i wyślij `continue` albo `abort`.
Alternatywa: `POST /api/stt` → sprawdzenie → `WS /ws/text-turn`.

---

## 4. Przykłady

### Przeglądarka (gra imprezowa)
```js
const ws = new WebSocket(`${HUB.replace('http', 'ws')}/ws/voice-turn?api_key=${KEY}`);
ws.binaryType = 'arraybuffer';
const ctx = new AudioContext(); let head = 0;
ws.onmessage = async e => {
  if (typeof e.data !== 'string') {           // fragment audio
    const buf = await ctx.decodeAudioData(e.data);
    const src = ctx.createBufferSource(); src.buffer = buf; src.connect(ctx.destination);
    head = Math.max(head, ctx.currentTime); src.start(head); head += buf.duration; return;
  }
  const ev = JSON.parse(e.data);
  if (ev.event === 'transcript' && FORBIDDEN.some(w => ev.text.toLowerCase().includes(w)))
    ws.send('{"type":"abort"}');
  else if (ev.event === 'awaiting_decision') ws.send('{"type":"continue"}');
};
ws.send(JSON.stringify({type: 'start', game_id: 'party', session_id: room, turn_id: turnId, npc_id: 'kanar',
  system_prompt: NPC_PROMPT, json_schema: SCHEMA, voice_id: 'M2', audio_format: 'ogg', pause_after_transcript: true}));
const rec = new MediaRecorder(stream, {mimeType: 'audio/webm;codecs=opus'});
rec.ondataavailable = ev => ev.data.arrayBuffer().then(b => ws.send(b));
rec.onstop = () => ws.send('{"type":"end"}');
rec.start(200);
```

### Python
```python
import asyncio, json, websockets
async def talk(wav_bytes):
    async with websockets.connect("ws://127.0.0.1:8000/ws/voice-turn", max_size=None) as ws:
        await ws.send(json.dumps({"type": "start", "memory_mode": "npc_private", "game_id": "sandbox",
                                  "session_id": "save1", "npc_id": "piekarz", "voice_id": "M4",
                                  "system_prompt": "Jesteś piekarzem z Kazimierza..."}))
        await ws.send(wav_bytes); await ws.send('{"type":"end"}')
        while True:
            m = await ws.recv()
            if isinstance(m, bytes): play(m); continue
            ev = json.loads(m)
            if ev["event"] in ("tts_done", "error", "aborted"): break
```

### Unity / Godot (sandbox)
Użyj `ClientWebSocket` (C#) albo `WebSocketPeer` (Godot) na `ws://127.0.0.1:8000/ws/voice-turn`.
Wysyłaj PCM 16-bit mono z mikrofonu z `"input_format": "pcm16", "input_sample_rate": 16000` (albo 44100/48000).
Ustaw `"audio_format": "wav"`, bo na localhost nie ma kosztu kodowania. Każdy fragment to kompletny plik WAV.

---

## 5. Wydajność (RTX 5070 Ti + i5-14600K, zmierzone `tests/smoke_test.py`)

| Etap | Typowo |
|---|---|
| STT (Whisper large-v3, GPU int8_float16, ~5 s mowy) | 340–380 ms |
| STT (Parakeet CPU, ~5 s mowy, zapasowy) | 270–370 ms |
| LLM pierwszy token (Gemma 4 12B, think=false) | 60–300 ms, ~75 tok/s |
| TTS pierwszy fragment (Supertonic CPU) | 400–900 ms |
| **koniec mowy → pierwszy dźwięk NPC** | **~0.85–1.0 s** |
| VRAM | Ollama ~7.4 GB (ctx 16k) + Whisper ~1.5 GB |
| sędzia punktowy | patrz „Punkty graczy i sędzia” |

`think: true` wydłuża turę o kilka sekund, bo model najpierw „myśli”. Wyłączony to tryb gry.
