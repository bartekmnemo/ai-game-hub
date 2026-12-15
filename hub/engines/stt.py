"""STT: Parakeet TDT 0.6B v3 (onnx-asr, CPU int8, 0 MB VRAM) + Silero VAD.
Opcjonalnie Whisper large-v3-turbo (faster-whisper) jako silnik główny albo zapasowy."""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import numpy as np

from ..audio import STT_RATE
from ..config import SttCfg

log = logging.getLogger("hub.stt")


class EmptyAudioError(ValueError):
    """Nagranie bez mowy (cisza / szum)."""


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
        # rozgrzewka: pierwsze wywołanie (alokacje CUDA) trwa ~2 s - niech nie trafi na gracza
        t = np.linspace(0, 1.5, 24000, dtype=np.float32)
        list(self.model.transcribe((0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), language=self.lang,
                                   beam_size=1, vad_filter=False, without_timestamps=True)[0])

    def transcribe(self, x: np.ndarray) -> str:
        segments, _ = self.model.transcribe(x, language=self.lang, beam_size=1, vad_filter=self.vad,
                                            vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 200},
                                            condition_on_previous_text=False, without_timestamps=True)
        return " ".join(s.text.strip() for s in segments if s.text.strip())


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
        except Exception as e:
            fb = self.cfg.fallback
            if not fb or fb == self.cfg.engine:
                raise
            log.error("STT %s nie wystartował (%s) - używam zapasowego %s.", self.cfg.engine, e, fb)
            self._primary = self._load(fb)
        self.load_ms = int((time.perf_counter() - t) * 1000)
        log.info("STT gotowy w %d ms: %s", self.load_ms, self.name)

    def _get_fallback(self):
        """Zapasowy silnik ładowany dopiero przy pierwszej awarii (nie zajmuje RAM na zapas)."""
        fb = self.cfg.fallback
        if not fb or fb == self.cfg.engine or self._fallback_failed:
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
        if self.cfg.fallback and self.cfg.fallback != self.cfg.engine:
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

    def transcribe(self, audio16k: np.ndarray, engine: Optional[str] = None) -> str:
        """Blokujące - wywoływać przez asyncio.to_thread. engine='whisper' wymusza Whispera (testy)."""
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
                text = eng.transcribe(x)
            else:
                try:
                    text = self._primary.transcribe(x)
                except Exception as e:
                    fb = self._get_fallback()
                    if fb is None:
                        raise
                    log.warning("STT błąd (%s) - zapasowy %s.", e, fb.name)
                    self.fallback_uses += 1
                    text = fb.transcribe(x)
        if not text:
            raise EmptyAudioError("Nie rozpoznano żadnych słów.")
        return text
