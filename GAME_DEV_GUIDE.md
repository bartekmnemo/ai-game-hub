# Jak budować gry i aplikacje pod `ai-game-hub`

Ten poradnik uzupełnia suchą specyfikację z **[API_CONTRACT.md](API_CONTRACT.md)**. Daje gotowe wzorce architektoniczne dla osobnych repozytoriów gier (np. Gra Imprezowa na Cloudflare Pages, otwarty świat 3D w Unity/Godot/Three.js).

> **Złota zasada:** Hub jest wyłącznie „silnikiem AI” (głos → tekst → LLM → głos + pamięć + sędzia). **Cała logika gry** (zasady rund, tury, timery, zakazane słowa, interfejs, koniec gry) żyje wyłącznie w repo gry.

---

## 1. Wybór trybu pamięci (`memory_mode`)

| Typ gry | `memory_mode` | Jak używać |
|---|---|---|
| **Gra imprezowa / scenki / mini-gry turowe** | `session_chronicle` | Jeden `session_id` na pokój. Każda nowa scenka/NPC dostaje nowy `turn_id` (`t1`, `t2`…). Dzięki temu nowy NPC nie ma zaśmieconej historii poprzedniej rozmowy, ale zna **Kronikę Sesji** (najważniejsze wydarzenia z poprzednich rund). |
| **Otwarty świat / RPG / sandbox z wieloma NPC** | `npc_private` | Stały `npc_id` dla każdej postaci (`kowal`, `zielarka`, `karczmarz`). Każdy NPC pamięta tylko swoje rozmowy (starsze są streszczane w tle) i widzi wspólną Kronikę wydarzeń świata. Kontekst nie rośnie z liczbą NPC. |
| **Jednorazowe zapytania** (np. narrator, generator opisów) | `none` | Brak zapisu i brak historii — najszybszy i najczystszy tryb. |

---

## 2. Schemat komunikacji (WebSocket vs REST)

- **Rozmowa głosowa na żywo** → `WS /ws/voice-turn` (strumieniowe TTS startuje jeszcze zanim LLM skończy pisać!).
- **Rozmowa tekstowa z głosem** → `WS /ws/text-turn`.
- **Akcje tła gry** (dodanie wpisu do Kroniki, rejestracja graczy, ręczna zmiana punktów, reset pokoju, ocena końcowa dialogu) → zwykłe endpointy **REST** (`/api/memory/...`, `/api/scores/...`, `/api/judge`).

### Kolejka audio w przeglądarce (`AudioContext`)

Każda ramka binarna z WebSocketa to **samodzielny plik audio** (WAV/OGG). Odtwarzaj je w kolejce bez przerw i pamiętaj o `audioCtx.resume()` przy kliknięciu użytkownika (przeglądarki blokują dźwięk bez interakcji):

```js
class AudioQueue {
  constructor() {
    this.ctx = null;
    this.playHead = 0;
    this.sources = [];
  }
  unlock() {
    if (!this.ctx) this.ctx = new AudioContext();
    return this.ctx.resume();
  }
  async enqueue(arrayBuffer) {
    if (!this.ctx) this.ctx = new AudioContext();
    const audio = await this.ctx.decodeAudioData(arrayBuffer);
    const src = this.ctx.createBufferSource();
    src.buffer = audio;
    src.connect(this.ctx.destination);
    this.playHead = Math.max(this.playHead, this.ctx.currentTime + 0.02);
    src.start(this.playHead);
    this.playHead += audio.duration;
    this.sources.push(src);
  }
  stop() {
    for (const s of this.sources) { try { s.stop(); } catch {} }
    this.sources = [];
    this.playHead = 0;
  }
}
```

### Obsługa rozłączeń (Reconnect) i sprawdzanie gotowości

1. Przy starcie gry odpytaj `GET /health` i pokaż stan (`status === "ok"`).
2. Jeśli WebSocket zamknie się niespodziewanie (np. chwilowy spadek LTE na telefonie), nie gub stanu gry — pamięć sesji i punkty siedzą w Hubie, więc wystarczy ponownie otworzyć WebSocket z tym samym `game_id`, `session_id` i `turn_id`.
3. Dla połączeń przez telefon/LTE ustawiaj `"audio_format": "ogg"` (Opus jest ok. 10× mniejszy niż WAV). Na localhost/PC używaj `"wav"`.

---

## 3. Bezpieczeństwo: Cloudflare Tunnel + `api_key`

Gdy gra działa w internecie (np. na **Cloudflare Pages**) i łączy się z Twoim PC przez **Cloudflare Tunnel**:

1. **Ustaw `security.api_key`** w `config.local.yaml` na długi losowy ciąg znaków.
2. **Zawęź CORS** w `config.local.yaml` z ogólnego `*.pages.dev` tylko na adres swojej gry:
   ```yaml
   security:
     api_key: "twoj-dlugi-klucz"
     cors_origin_regex: '^https?://(localhost|127\.0\.0\.1)(:\d+)?$|^https://([a-z0-9-]+\.)?twoja-gra\.pages\.dev$'
   ```
3. **Nie zaszywaj `api_key` w publicznym JS**, jeśli gra ma być dostępna dla nieznajomych:
   - **Opcja najprostsza (dla znajomych / imprez):** ekran startowy gry ma pole „Adres Huba” i „Hasło pokoju (`api_key`)”, zapamiętywane w `sessionStorage`.
   - **Opcja produkcyjna (Cloudflare Pages Functions):** klucz trzymasz jako sekret w Cloudflare Pages, a backendowa funkcja proxy dokleja nagłówek `X-API-Key`.
4. Z zewnątrz (bez klucza) `/health` automatycznie ukrywa ścieżki dyskowe i szczegóły sprzętu, a `/playground` i `/docs` wymagają klucza (`?api_key=...`).

---

## 4. Jak pisać prompty, `json_schema` i sędziego

- **Krótkie odpowiedzi NPC = szybki głos:** w `system_prompt` wpisuj wprost limit (np. „Odpowiadasz krótko, 1–2 zdania, potocznie, po polsku”). Pierwszy kawałek dźwięku ruszy poniżej sekundy.
- **Zawsze opisuj pola w `json_schema` (`description`):** Hub przekłada opisy pól do promptu systemowego, dzięki czemu model dokładnie wie, co oznacza `zlosc` 0–10 czy `przekonany: true/false`.
- **Emocje per gracz (`state_fields`):** jeśli NPC rozmawia z kilkoma graczami, dodaj np. `"state_fields": ["zlosc"]`. Hub sam dopilnuje osobnych stanów dla każdej pary `(npc_id, player_id)`.
- **Tryb gry = `think: false` dla NPC**, natomiast dla **sędziego (`judge`)** zostaw `think: true` z `think_budget_ms: 5000` (lub `think: false`, jeśli zależy Ci na tempie ~2 s).
- **Zakazane słowa:** ustaw `pause_after_transcript: true` w `voice-turn`. Po zdarzeniu `transcript` gra sprawdza tekst u siebie i wysyła `{"type": "abort"}` (kara bez marnowania GPU) albo `{"type": "continue"}`.

---

## 5. Minimalny klient JS (`HubClient`) do skopiowania do gry

Ten krótki wrapper obsługuje nagłówek `X-API-Key` dla REST, `?api_key=` dla WebSocket i kontrolę gotowości Huba:

```js
export class HubClient {
  constructor(baseUrl, apiKey = '') {
    this.baseUrl = baseUrl.replace(/\/$/, '');
    this.apiKey = apiKey.trim();
  }

  headers(extra = {}) {
    return this.apiKey ? { ...extra, 'X-API-Key': this.apiKey } : { ...extra };
  }

  async health() {
    const res = await fetch(`${this.baseUrl}/health`, { headers: this.headers() });
    if (!res.ok) throw new Error(`Health HTTP ${res.status}`);
    return res.json();
  }

  async post(path, body) {
    const res = await fetch(`${this.baseUrl}${path}`, {
      method: 'POST',
      headers: this.headers({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || err.message || `HTTP ${res.status}`);
    }
    return res.json();
  }

  openWs(path) {
    const wsBase = this.baseUrl.replace(/^http/, 'ws');
    const qs = this.apiKey ? `?api_key=${encodeURIComponent(this.apiKey)}` : '';
    const ws = new WebSocket(`${wsBase}${path}${qs}`);
    ws.binaryType = 'arraybuffer';
    return ws;
  }
}
```

---

## 6. Obsługa błędów i limitów Huba w interfejsie gry

Zadbaj w UI gry o przyjazne komunikaty dla najważniejszych kodów:

| Kod / Zdarzenie | Przyczyna | Co powinna zrobić gra |
|---|---|---|
| `401` / `error: unauthorized` | Zły lub brakujący `api_key` | Pokazać ekran wpisania hasła pokoju / klucza API |
| `403` | Połączenie z internetu przy pustym `api_key` na Hubie | Poinformować gospodarza, by ustawił `security.api_key` w `config.local.yaml` |
| `400` / `413` / `audio_too_large` | Przekroczony limit tekstu (4k TTS / 8k user / 16k prompt / 2k kronika) lub audio (> 25 MB) | Skrócić tekst albo przyciąć czas nagrywania (np. maks. 30–45 s na turę) |
| `422` / `empty_audio` | Cisza lub zbyt krótkie nagranie z mikrofonu | Wyświetlić „Nie usłyszałem Cię — spróbuj jeszcze raz” i nie tracić tury |
| `status: "starting"` w `/health` | Modele jeszcze ładują się do VRAM | Pokazać pasek „Rozgrzewam AI…” i ponawiać `GET /health` co 2 s |

---

## 7. Cloudflare: Quick Tunnel vs stała domena + Cloudflare Pages

Gdy będziesz gotowy wystawić lokalnego Huba dla znajomych na telefonach:

1. **Tryb szybki (`Quick Tunnel`) — bez własnej domeny:**
   - Instalujesz `cloudflared`, ustawiasz `security.api_key` w `config.local.yaml` i uruchamiasz Huba z `--tunnel`.
   - Dostajesz tymczasowy adres `https://<losowe-slowa>.trycloudflare.com` (zmienia się po każdym restarcie).
   - Idealny do pierwszych testów Gry Imprezowej.
2. **Tryb stały (`Named Tunnel`) — z własną domeną w Cloudflare:**
   - Tworzysz tunel w panelu **Cloudflare Zero Trust → Networks → Tunnels** i przypinasz subdomenę np. `hub.twojadomena.pl` → `http://127.0.0.1:8000`.
   - Frontend gry hostujesz za darmo na **Cloudflare Pages** (`twoja-gra.pages.dev` lub `gra.twojadomena.pl`), a w `config.local.yaml` zawężasz `cors_origin_regex` tylko do tego adresu.
   - Z zewnątrz `/health` sam ukrywa szczegóły sprzętu, a `/playground` i `/docs` są zablokowane bez `?api_key=...`.

---

## 8. Checklista przed startem nowej gry

- [ ] Gra sprawdza `GET /health` przed rozpoczęciem pierwszej rundy.
- [ ] Każdy gracz ma unikalne `player_id` + `player_name`, a każda postać NPC własny `voice_id` (preset lub mieszankę).
- [ ] `AudioContext.resume()` wywoływane jest na pierwsze kliknięcie przycisku w grze (ważne na iOS/Android).
- [ ] Dla telefonów ustawione jest `"audio_format": "ogg"`, a nagrywanie ma limit czasu (np. 30 s).
- [ ] Przy zakazanych słowach używane jest `pause_after_transcript: true` + `abort` / `continue`.
- [ ] W `config.local.yaml` ustawiony jest długi `api_key`, a `cors_origin_regex` zawężony do adresu gry.
- [ ] Logika gry (timery, rundy, zasady, koniec gry) znajduje się w 100% w repo gry, nie w Hubie.

---

## 9. Prompt startowy dla nowego repo gry

Gdy zakładasz nowe repo (np. dla Gry Imprezowej), wklej poniższy szablon razem z plikami `API_CONTRACT.md` i `GAME_DEV_GUIDE.md`:

```text
Budujemy grę [NAZWA GRY] jako osobną aplikację front-endową (Cloudflare Pages), która łączy się z lokalnym serwerem AI `ai-game-hub`.

Przeczytaj uważnie załączone pliki API_CONTRACT.md oraz GAME_DEV_GUIDE.md.
Zasady:
- Cała logika gry (rundy, zasady, gracze, timery, warunki wygranej, prompty NPC i zasady sędziego) jest w tym repo — nie zakładaj żadnej logiki po stronie Huba.
- Na ekranie ustawień/połączenia pozwól podać adres Huba (domyślnie http://127.0.0.1:8000 albo adres tunelu Cloudflare) oraz opcjonalny klucz API (przekazywany jako nagłówek X-API-Key w REST i ?api_key= w WebSocket).
- Obsłuż strumieniowanie głosu przez WS /ws/voice-turn (i awaryjnie /ws/text-turn) z kolejką AudioContext i przyciskiem przerwania (abort).
- Przed startem gry sprawdź GET /health i pokaż czytelny status połączenia.
```
