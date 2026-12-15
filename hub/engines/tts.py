"""TTS: Supertonic 3 (CPU ONNX, głosy F1..F5 / M1..M5) + fallback Piper (CPU)."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..config import TtsCfg

log = logging.getLogger("hub.tts")

_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
_MD = re.compile(r"[*_`#>~|]+")


_TYPO = str.maketrans({
    "„": '"', "”": '"', "“": '"', "«": '"', "»": '"', "‚": "'", "‘": "'", "’": "'", "`": "'",
    "–": "-", "—": "-", "‒": "-", "…": "...", "\u00a0": " ", "\u200b": "",
})
_UNSUPPORTED = re.compile(r"unsupported character\(s\): \[(.*?)\]")


def clean_for_speech(text: str) -> str:
    t = text.translate(_TYPO)
    t = _EMOJI.sub("", t)
    t = _MD.sub("", t)
    t = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def piper_installed() -> bool:
    """Piper (piper-tts, GPL-3.0) jest opcjonalnym dodatkiem - Hub (MIT) go nie zawiera."""
    import importlib.util

    return importlib.util.find_spec("piper_tts") is not None


class VoiceNotFound(ValueError):
    pass


@dataclass
class VoiceSpec:
    engine: str                 # supertonic | piper
    key: str                    # nazwa głosu / klucz mieszanki / plik piper
    style: Any = None           # supertonic Style
    pitch: Optional[float] = None
    speed: Optional[float] = None
    name: str = ""


class TtsEngine:
    def __init__(self, cfg: TtsCfg, supertonic_dir: Optional[str], piper_dir: Optional[str]):
        self.cfg = cfg
        self.supertonic_dir = supertonic_dir
        self.piper_dir = piper_dir
        self._st = None
        self._st_styles: dict[str, object] = {}
        self._blend_cache: OrderedDict[str, object] = OrderedDict()
        self._blend_cache_max = 64
        self._blend_lock = threading.Lock()
        self._piper_paths: dict[str, Path] = {}
        self._piper_loaded: dict[str, object] = {}
        self._st_lock = threading.Lock()
        self._piper_lock = threading.Lock()
        self.load_ms: Optional[int] = None

    # ---------- ładowanie ----------
    def load(self) -> None:
        t = time.perf_counter()
        if self.supertonic_dir:
            try:
                from supertonic import TTS

                from .onnx_opts import patched_supertonic_options

                with patched_supertonic_options(self.cfg.threads, self.cfg.cpu_affinity):
                    self._st = TTS(model_dir=self.supertonic_dir, auto_download=False,
                                   intra_op_num_threads=self.cfg.threads, inter_op_num_threads=1)
                for name in self._st.voice_style_names:
                    self._st_styles[name.upper()] = self._st.get_voice_style(name)
            except Exception as e:
                log.error("Supertonic 3 nie wystartował: %s", e)
                self._st = None
        if self.piper_dir and not piper_installed():
            log.info("Piper: znaleziono głosy, ale pakiet piper-tts nie jest zainstalowany - zapasowy TTS wyłączony. "
                     "Piper jest opcjonalny (licencja GPL-3.0): pip install piper-tts")
        elif self.piper_dir:
            for f in sorted(Path(self.piper_dir).glob("*.onnx")):
                if Path(str(f) + ".json").exists():
                    self._piper_paths[f.stem] = f
        if self._st is None and not self._piper_paths:
            raise RuntimeError("Brak działającego silnika TTS (Supertonic ani Piper).")
        self.load_ms = int((time.perf_counter() - t) * 1000)
        # rozgrzewka
        if self._st is not None:
            self.synthesize("Gotowy.", self.default_voice())
        elif self._piper_paths:
            self.synthesize("Gotowy.", "piper:" + next(iter(self._piper_paths)))
        for name in list(self.cfg.presets):
            try:
                self.resolve_voice(name)
            except VoiceNotFound as e:
                log.warning("Preset głosu '%s' niepoprawny: %s", name, e)
        log.info("TTS gotowy w %d ms (%d głosów)", self.load_ms, len(self.voices()))

    @property
    def ready(self) -> bool:
        return self._st is not None or bool(self._piper_paths)

    @property
    def sample_rate(self) -> int:
        return int(self._st.sample_rate) if self._st is not None else 22050

    def default_voice(self) -> str:
        v = self.cfg.default_voice
        try:
            self.resolve_voice(v)
            return v
        except VoiceNotFound:
            return self.voices()[0]["id"]

    def voices(self) -> list[dict]:
        out = []
        for vid in sorted(self._st_styles):
            out.append({"id": vid, "engine": "supertonic", "gender": "female" if vid.startswith("F") else "male"})
        for name in self._piper_paths:
            short = name.split("-")[1] if name.count("-") >= 2 else name
            out.append({"id": f"piper:{short}", "engine": "piper", "file": name,
                        "gender": "female" if short in ("gosia",) else "male"})
        return out

    def presets(self) -> list[dict]:
        out = []
        for name, p in self.cfg.presets.items():
            item = {"id": name, **p.model_dump(exclude_none=True)}
            try:
                self.resolve_voice(name)
                item["ok"] = True
            except VoiceNotFound as e:
                item["ok"] = False
                item["error"] = str(e)
            out.append(item)
        return out

    def resolve_voice(self, voice_id: Optional[str]) -> "VoiceSpec":
        """Akceptuje: 'M3' | 'F2+M1' | 'F2:0.7+F4:0.3' (mieszanie) | 'piper:gosia' | nazwa presetu z config.yaml."""
        v = (voice_id or self.cfg.default_voice).strip()
        preset = self.cfg.presets.get(v) or self.cfg.presets.get(v.lower())
        if preset is not None:
            base = self.resolve_voice(preset.voice)
            return VoiceSpec(base.engine, base.key, base.style, preset.pitch, preset.speed, name=v)
        if v.lower().startswith("piper:"):
            key = v.split(":", 1)[1]
            for name in self._piper_paths:
                if key == name or f"-{key}-" in name:
                    return VoiceSpec("piper", name, None, name=v)
            raise VoiceNotFound(f"Nieznany głos Piper: {v}")
        parts = [p.strip() for p in v.split("+") if p.strip()]
        if not parts:
            raise VoiceNotFound("Pusty voice_id.")
        weights: list[tuple[str, float]] = []
        for part in parts:
            name, _, w = part.partition(":")
            name = name.strip().upper()
            if name not in self._st_styles:
                raise VoiceNotFound(f"Nieznany głos: {name}. Dostępne: {[x['id'] for x in self.voices()]} "
                                    f"oraz presety: {list(self.cfg.presets)}")
            try:
                weights.append((name, float(w) if w else 1.0))
            except ValueError:
                raise VoiceNotFound(f"Zła waga w '{part}' (np. F2:0.7+F4:0.3).")
        if len(weights) == 1:
            n = weights[0][0]
            return VoiceSpec("supertonic", n, self._st_styles[n], name=n)
        key = "+".join(f"{n}:{w:g}" for n, w in weights)
        with self._blend_lock:
            style = self._blend_cache.get(key)
            if style is not None:
                self._blend_cache.move_to_end(key)
                return VoiceSpec("supertonic", key, style, name=v)
        from supertonic.core import Style

        total = sum(w for _, w in weights) or 1.0
        ttl = sum(self._st_styles[n].ttl * (w / total) for n, w in weights)
        dp = sum(self._st_styles[n].dp * (w / total) for n, w in weights)
        style = Style(np.asarray(ttl, dtype=np.float32), np.asarray(dp, dtype=np.float32))
        with self._blend_lock:
            existing = self._blend_cache.get(key)
            if existing is not None:
                self._blend_cache.move_to_end(key)
                style = existing
            else:
                self._blend_cache[key] = style
                self._blend_cache.move_to_end(key)
                while len(self._blend_cache) > self._blend_cache_max:
                    self._blend_cache.popitem(last=False)
        return VoiceSpec("supertonic", key, style, name=v)

    # ---------- synteza ----------
    def synthesize(self, text: str, voice_id: Optional[str] = None, speed: Optional[float] = None,
                   steps: Optional[int] = None, pitch: Optional[float] = None) -> tuple[np.ndarray, int]:
        """Blokujące - wywoływać przez asyncio.to_thread. Zwraca (float32 mono, sample_rate).

        pitch < 1 = niższy / starszy / grubszy głos, > 1 = wyższy / młodszy. Tempo mowy zostaje:
        syntezujemy szybciej o 1/pitch, a potem rozciągamy próbki (zmiana wysokości), co oddaje pierwotne tempo.
        """
        text = clean_for_speech(text)
        if not text:
            return np.zeros(0, dtype=np.float32), self.sample_rate
        spec = self.resolve_voice(voice_id)
        p = float(pitch if pitch is not None else (spec.pitch or 1.0))
        p = max(0.7, min(1.4, p))
        default_speed = self.cfg.speed if spec.engine == "supertonic" else 1.0
        sp = float(speed if speed is not None else (spec.speed or default_speed))
        synth_speed = sp / p
        if spec.engine == "supertonic":
            try:
                try:
                    wav, rate = self._synth_supertonic(text, spec.style, synth_speed, steps)
                except ValueError as e:
                    # nieobsługiwany znak: usuń go i spróbuj jeszcze raz, zanim przejdziemy na Pipera
                    m = _UNSUPPORTED.search(str(e))
                    if not m:
                        raise
                    bad = re.findall(r"'(.+?)'", m.group(1))
                    for ch in bad:
                        text = text.replace(ch, " ")
                    log.info("Usunięto nieobsługiwane znaki %s", bad)
                    wav, rate = self._synth_supertonic(text, spec.style, synth_speed, steps)
            except Exception as e:
                if self.cfg.fallback == "piper" and self._piper_paths:
                    log.warning("Supertonic błąd (%s) - fallback na Piper.", e)
                    wav, rate = self._synth_piper(text, next(iter(self._piper_paths)), synth_speed)
                else:
                    raise
        else:
            wav, rate = self._synth_piper(text, spec.key, synth_speed)
        if abs(p - 1.0) > 0.01 and wav.size:
            n = int(round(wav.size / p))
            wav = np.interp(np.linspace(0, wav.size - 1, n), np.arange(wav.size), wav).astype(np.float32)
        return wav, rate

    def _synth_supertonic(self, text: str, style, speed: float, steps: Optional[int]) -> tuple[np.ndarray, int]:
        with self._st_lock:
            wav, _ = self._st.synthesize(
                text, voice_style=style, total_steps=int(steps or self.cfg.steps),
                speed=max(0.7, min(2.0, speed)), lang=self.cfg.lang, silence_duration=0.15,
            )
        return np.asarray(wav, dtype=np.float32).reshape(-1), int(self._st.sample_rate)

    def _synth_piper(self, text: str, name: str, speed: float) -> tuple[np.ndarray, int]:
        from piper_tts import PiperVoice, SynthesisConfig

        with self._piper_lock:
            voice = self._piper_loaded.get(name)
            if voice is None:
                voice = PiperVoice.load(str(self._piper_paths[name]))
                self._piper_loaded[name] = voice
            cfg = SynthesisConfig(length_scale=1.0 / max(0.5, min(2.0, float(speed))))
            chunks = list(voice.synthesize(text, syn_config=cfg))
        if not chunks:
            return np.zeros(0, dtype=np.float32), 22050
        return np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32), chunks[0].sample_rate
