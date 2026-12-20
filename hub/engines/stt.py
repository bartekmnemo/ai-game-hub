"""STT: Parakeet TDT 0.6B v3 (onnx-asr, CPU int8, 0 MB VRAM) + Silero VAD.
Opcjonalnie Whisper large-v3-turbo (faster-whisper) jako silnik główny albo zapasowy."""
from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from typing import Optional

import numpy as np

from ..audio import STT_RATE
from ..config import SttCfg

log = logging.getLogger("hub.stt")


class EmptyAudioError(ValueError):
    """Nagranie bez mowy (cisza / szum)."""


# ---------------------------------------------------------------- zmyślenia Whispera
# Whisper uczył się na napisach z filmów: na ciszy, szumie i muzyce dopisuje ich typowe zakończenia.
_HALLU = re.compile(
    r"(dzi[eę]k(i|uj[eę]|ujemy)\s+za\s+(obejrzeni|ogl[aą]dani|wys[lł]uchani|uwag[eę]\s+i\s+obejrz)"
    r"|napis(y|ów)\s+(wykona|stworz|przygotow|przet[lł]umacz|zrobi|by\b|dla\b|:)"
    r"|amara\.org|tvp\s*s\.?a|transkrypcj|t[lł]umaczenie\s*(i\s*napisy)?\s*:|korekta\s*:"
    r"|subskryb|zasubskryb|zostaw\s+(suba|subskrypcj|łapk|lajk)|(ła|l)pk[eęa]\s+w\s+g[oó]r"
    r"|(do\s+zobaczenia|widzimy\s+si[eę]|zapraszam(y)?)\s+(w|na|do)\s+(nast[eę]pn|kolejn)\w*\s+(odcink|film|materia|nagrani|wideo)"
    r"|wszelkie\s+prawa\s+zastrze|copyright|©"
    r"|thanks?\s+(you\s+)?for\s+watching|subtitles\s+by|please\s+subscribe)",
    re.IGNORECASE)
_NOTE = re.compile(r"\[[^\]]{0,40}\]|\((muzyka|śmiech|smiech|oklaski|cisza|kaszel|westchnienie|music|applause|"
                   r"laughter|silence)[^)]{0,20}\)|[♪♫♬]+", re.IGNORECASE)


def _words(s: str) -> list[str]:
    s = unicodedata.normalize("NFKC", s).lower()
    return re.findall(r"\w+", s)


def clean_segment(text: str, prompt: str = "", no_speech_prob: float = 0.0, avg_logprob: float = 0.0) -> str:
    """Tekst jednego fragmentu Whispera bez zmyśleń; pusty napis = fragment do wyrzucenia."""
    t = _NOTE.sub(" ", text or "")
    t = re.sub(r"\s+", " ", t).strip()
    words = _words(t)
    if not words:
        return ""
    if _HALLU.search(t):
        return ""
    if (no_speech_prob > 0.6 and avg_logprob < -1.0) or avg_logprob < -1.2:   # model sam „uważa”, że to nie mowa
        return ""
    letters = [c for c in t if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters):   # „KONIEC”, „NAPISY” - styl planszy z filmu, nie mowy
        return ""
    if prompt and len(words) >= 4:   # powtórzona podpowiedź zamiast tego, co powiedział gracz
        p = " ".join(_words(prompt))
        if " ".join(words) in p:
            return ""
    return t


def build_prompt(base: Optional[str], hint: Optional[str]) -> Optional[str]:
    """Podpowiedź dla Whispera: ogólne słownictwo + słowa z gry (imiona, nazwy). Słowa z gry na końcu - działają najmocniej."""
    parts = [p.strip() for p in (base, hint) if p and p.strip()]
    if not parts:
        return None
    return " ".join(parts)[-600:]


class _Parakeet:
    name = "parakeet-tdt-0.6b-v3 (CPU int8)"

    def __init__(self, cfg: SttCfg, model_dir: str, vad_dir: Optional[str]):
        import onnx_asr

        from .onnx_opts import session_options

        self.vad = None
        self.asr = onnx_asr.load_model(
            "nemo-parakeet-tdt-0.6b-v3", model_dir, quantization="int8",
            providers=["CPUExecutionProvider"], sess_options=session_options(cfg.threads, cfg.cpu_affinity))
        self.asr_vad = None
        if cfg.use_vad and vad_dir:
            try:
                self.vad = onnx_asr.load_vad("silero", vad_dir, providers=["CPUExecutionProvider"],
                                             sess_options=session_options(1))
                self.asr_vad = self.asr.with_vad(self.vad)
            except Exception as e:  # VAD jest opcjonalny
                log.warning("Silero VAD niedostępny (%s), używam prostego progu energii.", e)
        self.asr.recognize(np.zeros(STT_RATE // 2, dtype=np.float32), sample_rate=STT_RATE)  # rozgrzewka

    def transcribe(self, x: np.ndarray) -> str:
        if self.asr_vad is not None:
            segments = list(self.asr_vad.recognize(x, sample_rate=STT_RATE))
            return " ".join(s.text.strip() for s in segments if s.text.strip())
        return str(self.asr.recognize(x, sample_rate=STT_RATE)).strip()


class _Whisper:
    def __init__(self, cfg: SttCfg, model_dir: str):
        from faster_whisper import WhisperModel

        from pathlib import Path

        device = cfg.whisper_device
        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"

        def make(dev: str):
            compute = cfg.whisper_compute_type if cfg.whisper_device == dev else None
            compute = compute or ("int8_float16" if dev == "cuda" else "int8")
            return WhisperModel(model_dir, device=dev, compute_type=compute, cpu_threads=cfg.threads), compute

        try:
            self.model, compute = make(device)
        except Exception as e:
            if device != "cuda":
                raise
            log.warning("Whisper na GPU nie wystartował (%s) - przechodzę na CPU.", e)
            device = "cpu"
            self.model, compute = make(device)
        repo = next((x for x in Path(model_dir).parts if "faster-whisper-" in x), Path(model_dir).name)
        self.name = f"whisper-{repo.split('faster-whisper-')[-1]} ({device} {compute})"
        self.lang = cfg.whisper_language
        self.vad = cfg.use_vad  # wbudowany Silero VAD faster-whisper - tnie ciszę, mniej "zmyślania" na szumie
        self.prompt = cfg.whisper_prompt
        self.filter = cfg.hallucination_filter
        # rozgrzewka: pierwsze wywołanie (alokacje CUDA) trwa ~2 s - niech nie trafi na gracza
        t = np.linspace(0, 1.5, 24000, dtype=np.float32)
        list(self.model.transcribe((0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), language=self.lang,
                                   beam_size=1, vad_filter=False, without_timestamps=True)[0])

    def transcribe(self, x: np.ndarray, hint: Optional[str] = None) -> str:
        prompt = build_prompt(self.prompt, hint)
        # condition_on_previous_text=False: każde nagranie od zera, bez ciągnięcia kontekstu (i pętli) z poprzedniego
        segments, _ = self.model.transcribe(x, language=self.lang, beam_size=1, vad_filter=self.vad,
                                            vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 200},
                                            initial_prompt=prompt, condition_on_previous_text=False,
                                            without_timestamps=True)
        out = []
        for s in segments:
            t = clean_segment(s.text, prompt or "", s.no_speech_prob, s.avg_logprob) if self.filter else s.text.strip()
            if t:
                out.append(t)
            elif s.text.strip():
                log.info("STT: odrzucony fragment (zmyślenie Whispera): %r", s.text.strip()[:80])
        return " ".join(out)


def _call(eng, x: np.ndarray, hint: Optional[str]) -> str:
    return eng.transcribe(x, hint) if isinstance(eng, _Whisper) else eng.transcribe(x)


class SttEngine:
    def __init__(self, cfg: SttCfg, parakeet_dir: Optional[str], vad_dir: Optional[str],
                 whisper_dir: Optional[str] = None):
        self.cfg = cfg
        self.parakeet_dir = parakeet_dir
        self.vad_dir = vad_dir
        self.whisper_dir = whisper_dir
        self._primary = None
        self._fallback = None
        self._fallback_failed = False
        self._lock = threading.Lock()
        self.load_ms: Optional[int] = None
        self.fallback_uses = 0
        self.primary_engine: Optional[str] = None   # który silnik faktycznie działa jako główny

    # ---------- ładowanie ----------
    def _load(self, which: str):
        if which == "parakeet":
            if not self.parakeet_dir:
                raise RuntimeError("Brak modelu Parakeet.")
            return _Parakeet(self.cfg, self.parakeet_dir, self.vad_dir)
        if not self.whisper_dir:
            raise RuntimeError("Brak modelu Whisper large-v3-turbo.")
        return _Whisper(self.cfg, self.whisper_dir)

    def load(self) -> None:
        t = time.perf_counter()
        try:
            self._primary = self._load(self.cfg.engine)
            self.primary_engine = self.cfg.engine
        except Exception as e:
            fb = self.cfg.fallback
            if not fb or fb == self.cfg.engine:
                raise
            log.error("STT %s nie wystartował (%s) - używam zapasowego %s.", self.cfg.engine, e, fb)
            self._primary = self._load(fb)
            self.primary_engine = fb
        self.load_ms = int((time.perf_counter() - t) * 1000)
        log.info("STT gotowy w %d ms: %s", self.load_ms, self.name)

    def _get_fallback(self):
        """Zapasowy silnik ładowany dopiero przy pierwszej awarii (nie zajmuje RAM na zapas)."""
        fb = self.cfg.fallback
        if not fb or fb == self.cfg.engine or fb == self.primary_engine or self._fallback_failed:
            return None
        if self._fallback is None:
            try:
                self._fallback = self._load(fb)
                log.info("Załadowano zapasowy STT: %s", self._fallback.name)
            except Exception as e:
                log.error("Zapasowy STT %s niedostępny: %s", fb, e)
                self._fallback_failed = True
                return None
        return self._fallback

    @property
    def ready(self) -> bool:
        return self._primary is not None

    @property
    def name(self) -> str:
        n = self._primary.name if self._primary else "-"
        if self.primary_engine and self.primary_engine != self.cfg.engine:
            n += f" (zamiast {self.cfg.engine}: brak modelu)"
        elif self.cfg.fallback and self.cfg.fallback != self.cfg.engine:
            n += f" + zapasowy {self.cfg.fallback}"
        return n

    @property
    def vad_active(self) -> bool:
        return bool(getattr(self._primary, "vad", None))

    # ---------- rozpoznawanie ----------
    def _has_speech_energy(self, x: np.ndarray) -> bool:
        if x.size < STT_RATE * self.cfg.min_speech_ms / 1000:
            return False
        frame = STT_RATE // 50
        n = x.size // frame
        if n == 0:
            return False
        rms = np.sqrt(np.mean(x[: n * frame].reshape(n, frame) ** 2, axis=1))
        voiced = np.count_nonzero(rms > 0.01) * 20  # ms
        return voiced >= self.cfg.min_speech_ms

    def transcribe(self, audio16k: np.ndarray, engine: Optional[str] = None, hint: Optional[str] = None) -> str:
        """Blokujące - wywoływać przez asyncio.to_thread. engine='whisper' wymusza Whispera (testy).
        hint: słowa z gry (imiona, nazwy) - podpowiedź tylko dla Whispera."""
        if self._primary is None:
            raise RuntimeError("STT nie jest załadowany.")
        x = audio16k.astype(np.float32)
        peak = float(np.max(np.abs(x))) if x.size else 0.0
        if peak < 0.003 or not self._has_speech_energy(x):
            raise EmptyAudioError("Nie wykryto mowy (cisza lub zbyt krótkie nagranie).")
        if peak < 0.5:  # delikatna normalizacja cichych mikrofonów
            x = x * min(0.9 / peak, 8.0)
        with self._lock:
            if engine and engine != self.cfg.engine:
                eng = self._get_fallback() if engine == self.cfg.fallback else None
                if eng is None:
                    raise RuntimeError(f"Silnik STT '{engine}' jest niedostępny.")
                text = _call(eng, x, hint)
            else:
                try:
                    text = _call(self._primary, x, hint)
                except Exception as e:
                    fb = self._get_fallback()
                    if fb is None:
                        raise
                    log.warning("STT błąd (%s) - zapasowy %s.", e, fb.name)
                    self.fallback_uses += 1
                    text = _call(fb, x, hint)
        if not text:
            raise EmptyAudioError("Nie rozpoznano żadnych słów.")
        return text
