# Licencje zależności i modeli

Kod ai-game-hub jest na licencji **MIT** (plik `LICENSE`).
Repozytorium **nie zawiera wag modeli** ani kodu na licencji GPL.

## Biblioteki Pythona (instalowane z `requirements.txt`)

| Pakiet | Licencja | Do czego |
|---|---|---|
| fastapi | MIT | serwer REST/WebSocket |
| uvicorn | BSD-3-Clause | serwer ASGI |
| pydantic | MIT | walidacja żądań |
| python-multipart | Apache-2.0 | upload plików audio |
| PyYAML | MIT | `config.yaml` |
| aiosqlite | MIT | pamięć sesji (SQLite) |
| httpx | BSD-3-Clause | klient Ollamy |
| numpy | BSD-3-Clause (+ licencje komponentów) | audio |
| onnxruntime | MIT | Parakeet, Silero VAD, Supertonic |
| onnx-asr | MIT | Parakeet TDT |
| supertonic | MIT | TTS Supertonic 3 |
| av (PyAV) | BSD-3-Clause; dołączone biblioteki FFmpeg mają własne licencje | dekodowanie i kodowanie audio |
| faster-whisper | MIT | Whisper STT |
| ctranslate2 | MIT | silnik Whispera |
| tokenizers | Apache-2.0 | tokenizer Whispera |
| psutil | BSD-3-Clause | `/health` |
| nvidia-ml-py | BSD | odczyt VRAM |
| websockets | BSD-3-Clause | testy |
| pyinstaller | GPL-2.0 z wyjątkiem dla bootloadera | tylko do budowania exe; zbudowany exe może mieć dowolną licencję |

**Opcjonalnie, osobna instalacja:** `piper-tts` (GPL-3.0-or-later), zapasowy TTS Piper. Nie ma go w `requirements.txt` ani w exe. Hub wykrywa go i używa tylko wtedy, gdy użytkownik zainstaluje go sam (`pip install piper-tts`).

## Modele (pobierane osobno; każdy ma własną licencję, sprawdź na stronie modelu)

| Model | Skąd |
|---|---|
| Whisper large-v3 / large-v3-turbo (faster-whisper, CTranslate2) | Hugging Face: `Systran/faster-whisper-large-v3`, `mobiuslabsgmbh/faster-whisper-large-v3-turbo` |
| Parakeet TDT 0.6B v3 (ONNX, opcjonalny) | Hugging Face: `istupakov/parakeet-tdt-0.6b-v3-onnx` |
| Silero VAD | pakiet `silero-vad` albo jest wbudowany w faster-whisper |
| Supertonic 3 | Hugging Face: `Supertone/supertonic` (wersja 3) |
| Piper, głosy polskie (opcjonalnie) | Hugging Face: `rhasspy/piper-voices` (`pl_PL-*`) |
| LLM, np. Gemma 4 12B | Ollama (`ollama pull <model>`); obowiązują warunki licencji danego modelu |

Przy dystrybucji gotowego exe dołącz ten plik i `LICENSE`.
