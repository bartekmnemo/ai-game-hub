# ai-game-hub

Lokalny serwer AI dla gier i innych projektów: **głos → tekst → LLM → głos + pamięć**. Działa w 100% offline, bez płatnych API.

- **STT:** Whisper large-v3-turbo (faster-whisper, GPU) z filtrem VAD, podpowiedzią słownictwa (przekleństwa wprost, słowa z gry przez `stt_hint`) i filtrem zmyśleń („Dziękuję za oglądanie” itp.); zapasowo Parakeet TDT (CPU). Porównanie na własnych nagraniach: `tests/stt_check.py FOLDER`.
- **LLM:** domyślnie Muse Glimmer 1.5 30B (GGUF) w `llama-server` z [llama.cpp], który Hub sam uruchamia i zamyka; zapasowo dowolny model z [Ollamy] (testowane na Gemmie 4 12B). Strumień tokenów, Structured Output (JSON Schema), poziom myślenia per żądanie.
- **TTS:** Supertonic 3 (CPU), mowa płynie zdanie po zdaniu. 10 głosów bazowych plus mieszanki, wysokość (wiek) i presety postaci.
- **Pamięć (SQLite):**
  - Kronika sesji;
  - prywatna pamięć NPC z automatycznym streszczaniem;
  - stan NPC wobec gracza, np. złość 0–10.
- **Gry wieloosobowe:** NPC wie, który gracz mówi. Jest tablica wyników i **sędzia**, który przyznaje albo odbiera punkty według zasad przysłanych przez grę.
- **Interfejsy:** REST, WebSocket (`/ws/voice-turn`, `/ws/text-turn`), `/health`, przeglądarkowy **playground**.
- **Bezpieczeństwo:** CORS, `X-API-Key` dla połączeń z zewnątrz, blokada `/playground` i `/docs` z internetu przy włączonym kluczu, automatyczne ukrywanie szczegółów sprzętu w `/health`, limity rozmiaru tekstu/audio, opcjonalny tunel Cloudflare, tryb bez okna.

Hub nie zna zasad żadnej gry. Każda gra lub aplikacja wysyła w żądaniu swój prompt, schemat JSON i zasady punktacji. Pełna specyfikacja API jest w **[API_CONTRACT.md](API_CONTRACT.md)**, a praktyczny poradnik budowania gier pod Huba (z gotowym kodem klienta i checklistą) w **[GAME_DEV_GUIDE.md](GAME_DEV_GUIDE.md)**.

Na RTX 5070 Ti + i5-14600K od końca mowy gracza do pierwszego dźwięku NPC mija **~0.85–1.0 s** z Gemmą 4 12B
i **~4–7 s** z Muse 30B (model zawsze krótko rozumuje przed odpowiedzią, za to lepiej trzyma postać i mówi naturalniej po polsku).

[Ollamy]: https://ollama.com
[llama.cpp]: https://github.com/ggml-org/llama.cpp

## Szybki start

1. **Python 3.11–3.13**, **[llama.cpp](https://github.com/ggml-org/llama.cpp/releases)** z CUDA (folder z `llama-server.exe`) i plik GGUF modelu `Muse-Glimmer-1.5-30B*.gguf`. Hub sam je znajdzie w folderach obok siebie (albo wpisz `models.llama_server_dir` / `models.llm_gguf_dir` w `config.local.yaml`).
   Zapas: **[Ollama](https://ollama.com)** z modelem z `llm.model` (np. `ollama pull gemma3:12b`). Bez Muse ustaw `llm.backend: ollama` (wzór w `config.local.example.yaml`).
2. **Modele mowy:** patrz [Modele](#modele) niżej. Hub sam je znajdzie.
3. **Uruchom** `Uruchom_Hub.bat` (albo `ai-game-hub.exe`). Otwiera się okno **AI Game Hub**: Hub sam startuje razem z Ollamą, a po chwili widzisz bibliotekę gier. Zamknięcie okna wyłącza Huba.
4. Kliknij **Graj** przy grze. Telefon dołącza przez **📱 Połącz telefon** (kod QR) — w tej samej sieci Wi-Fi.

| Polecenie | Co robi |
|---|---|
| `ai-game-hub.exe` / `python -m hub --gui` | okno aplikacji: biblioteka gier, kod QR dla telefonu, ustawienia (auto-Ollama + warmup LLM) |
| `python -m hub` | start serwera w konsoli (do automatycznego startu Ollamy dodaj `--auto-ollama`) |
| `python -m hub --no-phones` | bez nasłuchu dla telefonów (tylko ten komputer) |
| `python -m hub --phone-port 8001` | port HTTPS dla telefonów (domyślnie `8001`) |
| `python -m hub --tls` | włącza lokalne auto-HTTPS (samopodpisany certyfikat w `data/tls/`) |
| `python -m hub --headless` | bez okna, logi w `logs\hub.log` (autostart) |
| `python -m hub --tunnel` | tunel Cloudflare (wymaga `cloudflared` i `security.api_key`) |
| `python -m hub models scan [--deep] [--save]` | pokazuje, które modele znalazł; `--save` zapisuje ścieżki do `config.local.yaml` |

**Dwa adresy, zawsze naraz:** ten komputer używa `http://127.0.0.1:8000/` (tylko lokalnie), a telefony w tym samym Wi-Fi —
`https://<IP-PC>:8001/` z lokalnym certyfikatem (mikrofon w przeglądarce telefonu wymaga HTTPS). Telefon łączy się **kodem parowania**:
Hub losuje go sam przy pierwszym starcie (`data\pairing_key.txt`) i wkleja do kodu QR, więc nikt nic nie wpisuje.
Nowy kod (odłącza wszystkie telefony) wygenerujesz w **⚙️ Ustawienia → Kod parowania**. Własny `security.api_key` w `config.local.yaml` ma pierwszeństwo.
Klucz nie trafia do logów (`api_key=***`).

`start_wifi.bat` uruchamia to samo w konsoli (z Ollamą), bez okna aplikacji.

Z exe polecenia są te same: `ai-game-hub.exe --headless`, `ai-game-hub.exe models scan`.

## Modele

Hub **niczego nie pobiera i nie kopiuje**. Wyszukuje wagi tam, gdzie już leżą, i czyta je tylko do odczytu:
- cache Hugging Face (`HF_HOME` / `HF_HUB_CACHE` / `~\.cache\huggingface`);
- foldery innych aplikacji obok Huba;
- `extra_search_roots` w configu.

| Model | Rola | Pobranie (przykład) |
|---|---|---|
| Whisper large-v3-turbo (faster-whisper) | główne STT; obok Muse mieści się na karcie tylko turbo | `hf download mobiuslabsgmbh/faster-whisper-large-v3-turbo` (albo kreator modeli) |
| Parakeet TDT 0.6B v3 (ONNX) | zapasowe STT, CPU (opcjonalne, słabszy po polsku) | `hf download istupakov/parakeet-tdt-0.6b-v3-onnx` |
| Supertonic 3 | główny TTS | model `Supertone/supertonic` (v3); folder z `onnx/` i `voice_styles/` |
| Silero VAD | wycinanie ciszy dla Parakeeta | pakiet `silero-vad`; Whisper ma własny, wbudowany |
| Muse Glimmer 1.5 30B (GGUF) + `llama-server` | odpowiedzi NPC, sędzia | plik GGUF (np. `UD-IQ3_M`, 13,4 GB); plik `mmproj-*` nie jest potrzebny |
| LLM zapasowy | gdy llama-server nie wystartuje | `ollama pull <model>` |

Jeśli model leży gdzie indziej, wpisz ścieżkę w `config.local.yaml` albo uruchom `models scan --deep --save`. Licencje modeli i bibliotek: [THIRD_PARTY.md](THIRD_PARTY.md).

### Opcjonalnie: Piper (zapasowy TTS)

Piper (`piper-tts`) ma licencję **GPL-3.0**, dlatego nie jest częścią Huba (MIT) ani exe. Jeśli go chcesz:
```
.venv\Scripts\pip install piper-tts
```
Potem dodaj polskie głosy `pl_PL-*.onnx` z `rhasspy/piper-voices` i podaj folder w `models.piper_dir`. Hub wykryje Pipera sam i użyje go, gdy Supertonic zawiedzie. Głosy Pipera są też dostępne wprost, np. `"voice_id": "piper:gosia"`.

## Konfiguracja

- **`config.yaml`:** uniwersalne ustawienia, część repozytorium.
- **`config.local.yaml`:** ustawienia tylko dla Twojego komputera (ścieżki modeli, rdzenie CPU, inny model, klucz API). Nadpisuje `config.yaml` i jest w `.gitignore`. Wzór: `config.local.example.yaml`.

## Głosy postaci

- 10 głosów bazowych: **F1–F5 (damskie)** i **M1–M5 (męskie)**.
- **Mieszanki** dają nowe barwy, np. `F2:0.7+F4:0.3`.
- **Wiek** ustawia wysokość głosu (`pitch` 0.7–1.4). Tempo mowy się przy tym nie zmienia.
- **Presety postaci** są w `config.yaml` → `tts.presets`: dziewczynka, chłopiec, nastolatki, kobieta, mężczyzna, babcia, dziadek i inne. Gra podaje po prostu `"voice_id": "babcia"`.

W playgroundzie wybierz głos, przesuń suwak wysokości i kliknij **▶**.

## Gry wieloosobowe, punkty i emocje

Hub daje ogólne klocki, a zasady trzyma gra:
- **`player_id` / `player_name` w turze:** NPC wie, kto teraz mówi, i nie myli graczy.
- **`state_fields`:** pola JSON, np. `zlosc` 0–10, zapamiętywane dla każdej pary NPC i gracz.
- **Tablica wyników sesji:** `GET/POST /api/scores/...`.
- **Sędzia (`judge`):** po odpowiedzi NPC albo na koniec dialogu przyznaje i odbiera punkty według `rules` od gry. Widzi tablicę wyników, więc punktacja może zależeć od innych graczy. Ma limit myślenia (`think_budget_ms`).

W playgroundzie są gotowe profile do wypróbowania: 🏆 Punkty za dialog, 🚪 Przekonaj NPC, 🌍 Wolny świat.

## Gry w Hubie

Hub sam podaje gry przeglądarkowe, więc gra nie potrzebuje własnego serwera ani okna konsoli:

- `/` (i `/games`) — biblioteka gier z kodami QR dla telefonu (to samo, co w oknie aplikacji),
- `/games/<id>/` — sama gra, pod tym samym adresem, portem i certyfikatem co API Huba.

Hub szuka gier w swoim folderze gier (**⚙️ Ustawienia → Dla twórców → Folder gier**), w `games/` obok exe oraz w folderach z `games.dirs` (wpisz je w `config.local.yaml`):

```yaml
games:
  dirs:
    - 'D:\Gry'
```

Grą jest każdy podfolder z plikiem `game.json` (albo z samym `index.html` / `web/index.html`):

```json
{"id": "moja-gra", "name": "Moja gra", "description": "Krótki opis na kaflu", "icon": "🎲", "web_root": "web", "entry": "index.html", "thumbnail": "thumbnail.jpg"}
```

`thumbnail` to obrazek na kafel (najlepiej 16:9, np. 960×540), ścieżka względem `web_root`. Bez wpisu Hub sam weźmie plik
`thumbnail.jpg` / `.png` / `.webp` / `.svg`, a gdy go nie ma, pokaże kolorowe tło z ikoną.

Nowa gra pojawia się na liście po kilku sekundach, bez restartu Huba. Adres dla telefonu i kod QR są wyliczane na bieżąco,
więc nadążają za zmianą adresu IP komputera. Hub tylko czyta foldery gier i nie podaje z nich plików ukrytych, skryptów
(`.py`, `.bat`), kluczy ani konfiguracji. Szczegóły dla twórców gier: `GAME_DEV_GUIDE.md`, sekcja 3b.

## Myślenie modelu (think)

Domyślna wartość jest w `config.yaml` → `llm.think` (`false`, czyli najszybsze odpowiedzi). Każde żądanie może ją nadpisać polem `"think": true | false | "low" | "medium" | "high"`.

## Exe

```
build_exe.bat   →   dist\ai-game-hub\   (~305 MB, bez wag modeli, bez PyTorcha i bez Pipera)
```
Po zbudowaniu uruchom `dist\ai-game-hub\ai-game-hub.exe` (albo `Uruchom_Hub.bat` w folderze głównym): otwiera okno aplikacji bez konsoli, sam startuje Ollamę, rozgrzewa LLM i od razu przyjmuje telefony z Wi-Fi. Okno wymaga WebView2 (jest w Windows 10/11).
Folder `dist\ai-game-hub\` to **wersja przenośna** (plik `portable.txt`): można ją przenieść w dowolne miejsce, a `config.local.yaml`, `data\`, `logs\` i `games\` leżą obok exe.

### Instalator

```
build_exe.bat  →  build_installer.bat  →  dist_installer\AI-Game-Hub-Setup-<wersja>.exe
```

Wymaga darmowego [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`). Instalator:

- instaluje do `Program Files` (raz pyta o zgodę administratora) i dodaje skróty w menu Start i na pulpicie,
- dodaje regułę zapory **„AI Game Hub (telefony)”**: TCP `8001`, tylko z sieci lokalnej — telefony łączą się bez okienek Windows; odinstalowanie ją usuwa,
- nie zawiera ustawień, danych ani wag modeli tego komputera.

Przy pierwszym starcie wersja zainstalowana, jeśli nie widzi modeli mowy lub głosu, **sama raz przeszukuje dyski** (tylko odczyt, ok. minuty), zapisuje znalezione ścieżki w swoim `config.local.yaml` i włącza brakujące silniki. Ponowne szukanie: **⚙️ Ustawienia → Stan AI → Szukaj modeli na dyskach** (`POST /api/models/scan`).

Wersja zainstalowana trzyma pliki każdego użytkownika w **`%LOCALAPPDATA%\AI Game Hub`** (`config.local.yaml`, `data\`, `logs\`, `games\`).
Zmienna `AIGH_HOME` wymusza inny folder (testy, osobne profile).

Numer wersji jest w jednym miejscu: **`hub/version.py`**. Z niego korzystają okno Huba, `/health` i `build_installer.bat`
(nazwa pliku `AI-Game-Hub-Setup-<wersja>.exe`). Nowy instalator instaluje się na starą wersję — nic nie trzeba odinstalowywać.

### Aktualizacja Huba (samoaktualizacja)

Hub zaraz po starcie, potem co godzinę i przy każdym powrocie do okna Huba (najwyżej raz na 15 minut) sprawdza najnowsze wydanie (Releases) repozytorium z `update.repo`
(bez logowania i bez pobierania plików). W nagłówku zawsze jest przycisk wersji: **✓ Hub X.Y.Z · sprawdź** (kliknięcie
sprawdza od razu i pokazuje wynik). Nieudane sprawdzenie (np. Wi-Fi jeszcze się łączy) Hub powtarza po minucie. Gdy jest
nowsza wersja, kilka sekund po starcie ten przycisk zmienia się w **✨ Zaktualizuj Huba do X.Y.Z** — jedno kliknięcie
(postęp widać na przycisku; opis zmian: **⚙️ Ustawienia → Wersja Huba**):

1. pobiera wyłącznie plik `AI-Game-Hub-Setup-X.Y.Z.exe` z `github.com/<repo>/releases/download/vX.Y.Z/` do świeżego folderu w `%TEMP%`,
2. sprawdza jego **sumę SHA-256** z tą, którą GitHub podaje przy pliku wydania — wydanie bez sumy albo plik z inną sumą jest odrzucany,
3. uruchamia instalator w trybie cichym (Windows raz pyta o zgodę administratora), Hub się zamyka, a instalator po skończeniu
   **sam uruchamia nową wersję**. Gry, ustawienia i pamięć postaci zostają. Instalator czeka, aż stara wersja całkiem
   się zamknie, a nowa — aż znikną procesy starego okna (inaczej okno potrafiło zawisnąć na ekranie startowym).
   Okienko zgody Windows (UAC) jest jedyne i nie da się go pominąć: Hub jest zainstalowany w `Program Files`.

Instaluje się tylko wersja zainstalowana instalatorem. Wersja przenośna i tryb deweloperski pokazują nową wersję i link do wydania.
Funkcje aktualizacji (jak instalowanie gier) działają tylko z tego komputera i tylko z własnej strony Huba — żądanie z obcej
strony w przeglądarce (nagłówek `Origin`) albo spod obcej nazwy hosta jest odrzucane. Wyłączenie sprawdzania: `update.check: false`.

**Jak wydać nową wersję** (przeglądarka, bez dodatkowych programów):

1. Podnieś numer w `hub/version.py` (np. `1.6.1`), zrób commit i push.
2. `build_exe.bat`, potem `build_installer.bat` → `dist_installer\AI-Game-Hub-Setup-1.6.1.exe`.
3. GitHub → repozytorium → **Releases → Draft a new release** → **Choose a tag**: wpisz `v1.6.1` → *Create new tag* →
   tytuł np. `AI Game Hub 1.6.1`, w opisie krótko, co nowego (ten tekst Hub pokaże w oknie aktualizacji).
4. Przeciągnij plik `AI-Game-Hub-Setup-1.6.1.exe` do pola na pliki, poczekaj, aż się wgra → **Publish release**
   (nie zaznaczaj „Set as a pre-release” — takie wydania Hub pomija).

Tag musi być `vX.Y.Z`, a plik dokładnie `AI-Game-Hub-Setup-X.Y.Z.exe` z tym samym numerem. Sumę SHA-256 GitHub liczy sam.

### Gry z GitHuba

Kafelek **+ Dodaj grę** w bibliotece pokazuje Twoje gry z listy `games.github` w `config.local.yaml`:

```yaml
games:
  github:
  - autor/gra
```

Hub instaluje **wyłącznie** repozytoria z tej listy (dowolnego linku wkleić się nie da). Wybraną grę pobiera
do swojego folderu gier, sprawdza, czy to gra (`game.json` albo `index.html`), i dodaje ją do biblioteki.
Gra, która jest już w folderze roboczym z `games.dirs` (klon z GitHuba), jest oznaczona „✓ W bibliotece”. Na kafelku gry
z GitHuba są **Aktualizuj** (pobiera najnowszą wersję) i **Usuń** (tylko gry zainstalowane przez Hub).

Gdy na GitHubie jest nowsza wersja zainstalowanej gry, kafelek dostaje plakietkę **✨ Nowa wersja**, a przycisk zmienia się
na **✨ Aktualizuj do nowej wersji**. Hub sprawdza to sam zaraz po starcie, potem co 30 minut i przy każdym powrocie do okna Huba (najwyżej raz na 5 minut; tylko numer
ostatniego commita, bez pobierania plików i bez okna logowania); od razu — przyciskiem **Sprawdź aktualizacje** w oknie
„Twoje gry”. Wyłączenie: `games.check_updates: false`. Bez internetu plakietka po prostu się nie pojawia.

- **Prywatne repozytoria** pobiera Git (`git clone --depth 1`). Logowanie do GitHuba obsługuje okno Menedżera poświadczeń
  Gita — Hub nie widzi i nie zapisuje haseł ani tokenów. Brak Gita: przycisk **Zainstaluj Git** (oficjalny pakiet `Git.Git` z winget).
- **Publiczne repozytoria** działają też bez Gita (archiwum ZIP z GitHuba).
- Instaluj tylko gry od autorów, którym ufasz: gra działa w Hubie i korzysta z jego AI.
- Źródła gier są zapisane w `data/game_sources.json` w folderze danych użytkownika.

### Kreator modeli

**⚙️ Ustawienia → Stan AI → Modele AI…** (otwiera się też sam, gdy czegoś brakuje) pokazuje kartę graficzną, VRAM, RAM
i miejsce na dysku, a przy każdym składniku: co już masz i co jest polecane dla tego komputera.

**Muse (karta NVIDIA ≥ 16 GB):** kreator pokazuje „Pobierz Muse (14 GB)”. Pobiera plik modelu z Hugging Face
(`unsloth/Muse-Glimmer-1.5-30B-GGUF`, `UD-IQ3_M`, 13,35 GB, do wspólnej pamięci Hugging Face) i llama.cpp `b13536`
z oficjalnych wydań GitHuba (CUDA 13.5 przy sterowniku 580+, inaczej CUDA 12.4; ~0,7 GB do `tools/` w folderze Huba).
Oba pliki są przypięte do wersji i sprawdzane sumą SHA-256. Po pobraniu Hub sam przełącza się z Gemmy na Muse, bez restartu.
Muse i llama.cpp, które już masz na dysku, są używane na miejscu. Gemma z Ollamy jest wtedy opcjonalnym modelem zapasowym.
Kiedy działa zapasowa Gemma, a karta mieści Muse, strona główna pokazuje belkę „Pobierz Muse”.

**Wizja postaci (opcja, przy Muse):** **⚙️ Ustawienia → Postacie widzą obraz z gry**. Gra może wtedy pokazać postaci
zrzut ekranu, a postać skomentuje to, co widzi. Projektor obrazu Muse działa na procesorze, więc nie zabiera pamięci karty;
tura z obrazkiem trwa o ok. 4 s dłużej. Jeśli pliku `mmproj` nie ma obok modelu, Hub po potwierdzeniu pobiera go
(`mmproj-Muse-Glimmer-1.5-30B-Q4_K_M.gguf`, 1,66 GB, przypięty sumą SHA-256). Gra musi tę opcję obsługiwać (pole `image` w turze).

Przy Muse kreator poleca Whisper large-v3-turbo na GPU. Na kartach poniżej 16 GB Muse się nie mieści: Hub od razu
używa modelu z Ollamy (bez czerwonego ostrzeżenia), według tabeli:

| Sprzęt (VRAM NVIDIA) | Model językowy (Ollama) | Rozpoznawanie mowy |
|---|---|---|
| ≥ 24 GB | `gemma4:26b` (18,7 GB) | Whisper large-v3-turbo na GPU (1,6 GB) |
| 12–23 GB | `gemma4:12b-it-qat` (7,2 GB) | Whisper large-v3-turbo na GPU |
| 8–11 GB | `gemma4:e4b-it-qat` (6,2 GB) | Parakeet int8 na CPU (0,7 GB) |
| 6–7 GB | `gemma4:e2b` (4,6 GB) | Parakeet na CPU |
| bez NVIDII | `gemma4:e2b` na CPU (≥ 16 GB RAM) albo `gemma3:1b` | Parakeet na CPU |

Głosy: Supertonic 3 (0,4 GB, CPU). Zasady: model, który już jest na dysku albo w Ollamie, jest używany na miejscu —
kreator **nigdy nie pobiera go drugi raz** i niczego nie kopiuje. Brakujące modele pobiera wyłącznie z oficjalnych źródeł bibliotek Huba
do ich wspólnego miejsca: pamięci podręcznej Hugging Face (`HF_HOME`) i folderu modeli Ollamy (`OLLAMA_MODELS`).
Gdy nie ma Ollamy, kreator instaluje ją przez `winget` (oficjalny pakiet `Ollama.Ollama`) albo otwiera ollama.com.

### Telefony a zapora Windows

Hub sam sprawdza typ sieci (Prywatna / Publiczna) i reguły zapory. Gdy Windows blokuje telefony (np. ktoś kliknął „Anuluj” w okienku zapory),
w bibliotece pojawia się pasek z przyciskiem **Napraw**: po zgodzie administratora Hub usuwa swoje reguły blokujące i dodaje regułę tylko dla sieci lokalnej.
Szczegóły: **⚙️ Ustawienia → Sieć i zapora**.

## Testy

```
.venv\Scripts\python.exe tests\smoke_test.py --runs 5     # STT, TTS, LLM, WebSocket, pamięć, benchmark
.venv\Scripts\python.exe tests\judge_test.py               # gracze, punkty, sędzia
.venv\Scripts\python.exe tests\scenario_test.py            # próby oszukania AI, emocje, otwarty świat z 12 NPC
```
Wszystkie wymagają działającego Huba (`--url http://127.0.0.1:8000`). Bez Huba działają:

```
.venv\Scripts\python.exe tests\games_test.py              # wykrywanie gier i blokada niebezpiecznych plików
.venv\Scripts\python.exe tests\platform_test.py           # folder danych, ocena zapory, ukrywanie kodu w logach
```

## Wskazówki wydajności

- **Muse (llama-server):** zajmuje ~12,7 GB VRAM przy kontekście 32k (KV q8_0). Kontekst prawie nic nie kosztuje (pełny kontekst trzyma tylko 13 z 52 warstw), więc jego zmniejszanie nie przyspiesza. Na karcie 16 GB obok mieści się tylko **Whisper large-v3-turbo** (~1 GB, 0,25 s na zdanie, Muse nie zwalnia). Pełny large-v3 (~1,65 GB) wypycha część Muse do RAM i model zwalnia z ~42 do ~12 tok/s, dlatego przy Muse Hub uruchamia go na CPU (6–8 s na zdanie). Hub ładuje Muse przed Whisperem, żeby model zmieścił się w całości. Zostaje ~0,5 GB wolnego VRAM: ciężka grafika w przeglądarce może wypchnąć część Muse do RAM.
- **Poziom rozumowania Muse:** `llm.reasoning_effort` (`low` domyślnie). Bez niego szablon modelu bierze `xhigh` i odpowiedź trwa kilka razy dłużej. Żądanie z `"think": true` dostaje `high`.
- **Ollama:** ustaw zmienne systemowe `OLLAMA_FLASH_ATTENTION=1` i `OLLAMA_KV_CACHE_TYPE=q8_0`, potem zrestartuj Ollamę. `/health` → `ollama_env` pokazuje, czy są ustawione.
- **VRAM (Ollama):** model 12B (ctx 16k) zajmuje ~7.4 GB, Whisper na GPU ~1.5 GB. Inne programy na GPU mogą wypchnąć LLM częściowo na CPU, co bardzo go spowalnia. `/health` → `ollama.loaded[].on_gpu_percent` powinno wynosić 100.
- **TTS:** `tts.steps: 4` (albo `tts_steps` w żądaniu) daje ~15% szybszy pierwszy dźwięk przy minimalnie gorszej jakości.
- **CPU Intel P+E:** `cpu_affinity` w `config.local.yaml` przypina wątki STT i TTS do rdzeni P.

## Licencja

[MIT](LICENSE). Licencje bibliotek i modeli: [THIRD_PARTY.md](THIRD_PARTY.md).
