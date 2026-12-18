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

## 3. Bezpieczeństwo: Cloudflare Worker Proxy (`X-Game-Key`) i tryb bezpośredni (`X-API-Key`)

Gdy gra działa w internecie (np. na **Cloudflare Pages**) i łączy się z Twoim PC przez **Cloudflare Tunnel**:

1. **Ustaw `security.api_key`** w `config.local.yaml` na długi losowy ciąg znaków (`HUB_API_KEY`).
2. **Zawęź CORS** w `config.local.yaml` do `localhost`, `127.0.0.1` oraz swoich domen (`*.twoj-login.workers.dev`, `*.pages.dev`):
   ```yaml
   security:
     api_key: "twoj-dlugi-klucz-hub"
     cors_origin_regex: '^https?://(localhost|127\.0\.0\.1)(:\d+)?$|^https://([a-z0-9-]+\.)*twoj-login\.workers\.dev$|^https://([a-z0-9-]+\.)*pages\.dev$'
   ```
3. **Zalecany wzorzec (Cloudflare Worker bramka + hasło pokoju):**
   - Publiczny adres dla gry to np. `https://moj-hub.twoj-login.workers.dev` (stały URL, nawet gdy Quick Tunnel zmienia adres po restarcie PC).
   - Gra wysyła od gracza wyłącznie lekkie hasło pokoju w nagłówku **`X-Game-Key`** (REST) lub **`?game_key=...`** (WebSocket).
   - Worker weryfikuje `game_key` po swojej stronie, wycina go z URL, blokuje `/admin*`, `/docs`, `/openapi.json` i dokleja prawdziwy sekret **`X-API-Key: HUB_API_KEY`** zanim przekaże ruch do tunelu. Dzięki temu gracze nigdy nie widzą głównego klucza Huba!
4. **Tryb bezpośredni (lokalnie / w sieci LAN bez Workera):**
   - Jeśli gra łączy się wprost z `http://127.0.0.1:8000` — klucz nie jest wymagany (chyba że `require_key_for_localhost: true`).
   - Jeśli łączy się z innego urządzenia w LAN bez Workera, przekazuje `X-API-Key` / `?api_key=`.
5. Z zewnątrz (bez poprawnego `X-API-Key`) `/health` automatycznie ukrywa ścieżki dyskowe, RAM/GPU, listę modeli i URL tunelu (`redacted: true`), a `/`, `/playground`, `/docs` i `/openapi.json` są zablokowane.

---

## 3a. Tryb 100% domowe Wi-Fi (auto-HTTPS bez internetu i bez Cloudflare)

Jeśli grasz z telefonu wyłącznie w swojej domowej sieci Wi-Fi:

1. Nic nie musisz włączać: Hub zawsze słucha telefonów na `https://<IP-PC>:8001` (sam wykrywa IP komputera, np. `192.168.1.50`, i tworzy lokalny certyfikat w `data/tls/`). Komputer używa osobno `http://127.0.0.1:8000`.
2. Klucz to automatyczny **kod parowania** (`data/pairing_key.txt`), wklejany do kodów QR. Ustaw `lan_only: true` — nikt spoza Twojego Wi-Fi nie połączy się z Hubem.
3. **Na telefonie (raz):** zeskanuj kod z **📱 Połącz telefon** i zaakceptuj lokalny certyfikat („Zaawansowane → Przejdź do witryny”), albo pobierz `https://<IP-PC>:8001/tls/cert.pem` i zainstaluj go jako zaufany w telefonie (wtedy nawet osobne gry z `https://...` połączą się w tle bez ostrzeżeń).

---

## 3b. Gra podawana przez Hub (`/games/<id>/`) — najprostsza droga

Jeśli gra to statyczne pliki (HTML/JS/CSS), Hub poda je sam. Wystarczy folder gry z plikiem `game.json`
w folderze gier Huba (Ustawienia → Dla twórców → Folder gier), w `games/` obok exe albo w folderze z `games.dirs` (README, sekcja „Gry w Hubie”). Co to daje:

- gra i API mają **ten sam adres** (`location.origin`), więc nie ma CORS, drugiego portu ani drugiego certyfikatu do zaakceptowania na telefonie,
- gracz niczego nie uruchamia osobno: klika **Graj** w oknie AI Game Hub albo skanuje kod QR telefonem.

Zasady dla gry:

1. **Tylko ścieżki względne** (`css/style.css`, `js/main.js`), bo gra leży pod `/games/<id>/`, a nie w korzeniu.
2. **Adres Huba:** gdy `location.pathname` zaczyna się od `/games/`, użyj `location.origin`. W innym wypadku (gra uruchomiona osobno) zostaw własne ustawienie adresu.
   ```js
   const underHub = /^\/games\/[^/]+\//.test(location.pathname);
   const hubUrl = underHub ? location.origin : (savedUrl || 'http://127.0.0.1:8000');
   ```
3. **Kod parowania:** kod QR prowadzi do `/games/<id>/?api_key=...`. Odczytaj `api_key` z adresu, zapamiętaj i usuń z paska adresu (`history.replaceState`).
4. **Kod QR we własnym lobby (opcjonalnie):** `GET /api/games/<id>/info` zwraca `phone_url`, `phone_url_plain`, `key_included`, `phone_mic_ok` i `qr` (wiersze znaków `0`/`1`). Adres dla telefonu i kod dostaje tylko przeglądarka na komputerze z Hubem.

5. **Miniaturka:** dodaj `thumbnail.jpg` (16:9, np. 960×540) do folderu podawanego przez Hub i wpisz `"thumbnail": "thumbnail.jpg"` w `game.json` — zrzut ekranu z gry sprawdza się najlepiej.

6. **Instalacja z GitHuba:** gdy `game.json` leży w korzeniu repozytorium, gracz instaluje grę, wklejając link do repo w kafelek **+ Dodaj grę** (działa z publicznymi i prywatnymi repozytoriami). Hub nie podaje plików `.py`, `.bat`, `.exe`, kluczy ani folderu `.git`, więc skrypty startowe mogą zostać w repo.

`GET /api/games` zwraca listę gier (`id`, `name`, `description`, `icon`, `url`, `thumbnail`). Oba adresy nie wymagają klucza API, bo nie dają dostępu do modeli.

## 4. Jak pisać prompty, `json_schema` i sędziego

- **Krótkie odpowiedzi NPC = szybki głos:** w `system_prompt` wpisuj wprost limit (np. „Odpowiadasz krótko, 1–2 zdania, potocznie, po polsku”). Pierwszy kawałek dźwięku ruszy poniżej sekundy.
- **Zawsze opisuj pola w `json_schema` (`description`):** Hub przekłada opisy pól do promptu systemowego, dzięki czemu model dokładnie wie, co oznacza `zlosc` 0–10 czy `przekonany: true/false`.
- **Emocje per gracz (`state_fields`):** jeśli NPC rozmawia z kilkoma graczami, dodaj np. `"state_fields": ["zlosc"]`. Hub sam dopilnuje osobnych stanów dla każdej pary `(npc_id, player_id)`.
- **Tryb gry = `think: false` dla NPC**, natomiast dla **sędziego (`judge`)** zostaw `think: true` z `think_budget_ms: 5000` (lub `think: false`, jeśli zależy Ci na tempie ~2 s).
- **Zakazane słowa:** ustaw `pause_after_transcript: true` w `voice-turn`. Po zdarzeniu `transcript` gra sprawdza tekst u siebie i wysyła `{"type": "abort"}` (kara bez marnowania GPU) albo `{"type": "continue"}`.

---

## 5. Minimalny klient JS (`HubClient`) do skopiowania do gry

Ten krótki wrapper domyślnie obsługuje bramkę Cloudflare Workera (`X-Game-Key` w REST i `?game_key=` w WebSocket), a w trybie bezpośrednim (`mode = 'direct'`) może łączyć się wprost z Hubem (`X-API-Key` / `?api_key=`):

```js
export class HubClient {
  /**
   * @param {string} baseUrl np. 'https://moj-hub.twoj-login.workers.dev' lub 'http://127.0.0.1:8000'
   * @param {string} key hasło pokoju (GAME_PASS) dla Workera lub API key bezpośrednio
   * @param {'worker'|'direct'} mode 'worker' -> X-Game-Key / ?game_key= ; 'direct' -> X-API-Key / ?api_key=
   */
  constructor(baseUrl, key = '', mode = 'worker') {
    this.baseUrl = baseUrl.replace(/\/$/, '');
    this.key = key.trim();
    this.headerName = mode === 'direct' ? 'X-API-Key' : 'X-Game-Key';
    this.queryParam = mode === 'direct' ? 'api_key' : 'game_key';
  }

  headers(extra = {}) {
    return this.key ? { ...extra, [this.headerName]: this.key } : { ...extra };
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
    const sep = path.includes('?') ? '&' : '?';
    const qs = this.key ? `${sep}${this.queryParam}=${encodeURIComponent(this.key)}` : '';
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
| `401` / `error: unauthorized` | Zły lub brakujący klucz (`game_key` / `api_key`) | Pokazać ekran wpisania hasła pokoju |
| `403` | Połączenie z internetu przy pustym `api_key` na Hubie lub zablokowana ścieżka (`/admin*`, `/docs`) | Poinformować gospodarza o sprawdzeniu konfiguracji |
| `503` (`{"status":"offline"}`) | Komputer gospodarza z Hubem jest wyłączony lub tunel jeszcze nie wystartował | Pokazać „Serwer gospodarza jest offline” i przycisk ponowienia |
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
- Na ekranie ustawień/połączenia pozwól podać adres Huba (np. stały adres Workera Cloudflare `https://moj-hub.twoj-login.workers.dev` albo lokalny `http://127.0.0.1:8000`) oraz hasło pokoju (przekazywane jako nagłówek `X-Game-Key` w REST i `?game_key=` w WebSocket przy połączeniu z Workerem, lub `X-API-Key` / `?api_key=` bezpośrednio).
- Obsłuż strumieniowanie głosu przez WS /ws/voice-turn (i awaryjnie /ws/text-turn) z kolejką AudioContext i przyciskiem przerwania (abort).
- Przed startem gry sprawdź GET /health i pokaż czytelny status połączenia (w tym `503 offline` oraz `status === "starting"`).
```
