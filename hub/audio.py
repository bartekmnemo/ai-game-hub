"""Dekodowanie i kodowanie audio w pamięci (PyAV), bez plików tymczasowych."""
from __future__ import annotations

import io
import wave
from typing import Literal, Optional

import av
import numpy as np

STT_RATE = 16000
AudioFormat = Literal["wav", "ogg", "mp3"]
MIME = {"wav": "audio/wav", "ogg": "audio/ogg", "mp3": "audio/mpeg"}


class AudioDecodeError(ValueError):
    pass


def decode_to_mono16k(data: bytes, pcm_rate: Optional[int] = None) -> np.ndarray:
    """Zamienia WebM/Opus, OGG, WAV, MP3 itp. na float32 mono 16 kHz.

    Jeśli podano pcm_rate, dane traktowane są jako surowe PCM s16le mono.
    """
    if not data:
        raise AudioDecodeError("Puste nagranie audio.")
    if pcm_rate:
        x = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        return resample(x, pcm_rate, STT_RATE)
    try:
        with av.open(io.BytesIO(data), mode="r") as container:
            stream = next((s for s in container.streams if s.type == "audio"), None)
            if stream is None:
                raise AudioDecodeError("Plik nie zawiera ścieżki audio.")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=STT_RATE)
            parts: list[np.ndarray] = []
            for frame in container.decode(stream):
                for out in resampler.resample(frame):
                    parts.append(out.to_ndarray().reshape(-1))
            for out in resampler.resample(None):
                parts.append(out.to_ndarray().reshape(-1))
    except AudioDecodeError:
        raise
    except Exception as e:  # av.error.*
        raise AudioDecodeError(f"Nie udało się zdekodować audio: {e}") from e
    if not parts:
        raise AudioDecodeError("Nagranie nie zawiera próbek audio.")
    return np.concatenate(parts).astype(np.float32)


def resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or x.size == 0:
        return x.astype(np.float32)
    n = int(round(x.size * dst / src))
    return np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x).astype(np.float32)


def to_pcm16(x: np.ndarray) -> bytes:
    return (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def encode(x: np.ndarray, rate: int, fmt: AudioFormat = "wav") -> bytes:
    """Koduje float32 mono do wav / ogg (Opus) / mp3."""
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if fmt == "wav":
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(to_pcm16(x))
        return buf.getvalue()

    codec, out_rate, container_fmt = ("libopus", 48000, "ogg") if fmt == "ogg" else ("libmp3lame", 44100 if rate >= 44100 else 24000 if rate >= 24000 else 22050, "mp3")
    y = resample(x, rate, out_rate)
    buf = io.BytesIO()
    with av.open(buf, mode="w", format=container_fmt) as out:
        stream = out.add_stream(codec, rate=out_rate)
        stream.codec_context.layout = "mono"
        stream.bit_rate = 48000 if fmt == "ogg" else 64000
        samples = np.frombuffer(to_pcm16(y), dtype="<i2").reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = out_rate
        for pkt in stream.encode(frame):
            out.mux(pkt)
        for pkt in stream.encode(None):
            out.mux(pkt)
    return buf.getvalue()
