"""Wspólne opcje sesji ONNX Runtime.

Kluczowe: wyłączone "spinning" wątków. Domyślnie ORT po każdym wywołaniu przez chwilę
kręci wątki w pętli, co przy kilku modelach w jednym procesie (STT + VAD + TTS)
zabiera sobie nawzajem rdzenie i spowalnia każdy z nich 3-8x.
"""
from __future__ import annotations

import types
from contextlib import contextmanager
from typing import Iterator, Optional

import onnxruntime as ort


def session_options(threads: int, affinity: Optional[str] = None) -> ort.SessionOptions:
    """affinity: np. "3;5;7;9;11" - numery procesorów logicznych dla wątków roboczych
    (liczba wpisów = threads - 1). Na Intelu z rdzeniami P/E przypięcie do rdzeni P
    przyspiesza STT o ~25%."""
    o = ort.SessionOptions()
    o.intra_op_num_threads = max(1, threads)
    o.inter_op_num_threads = 1
    o.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    o.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")
    o.add_session_config_entry("session.inter_op.allow_spinning", "0")
    if affinity and threads > 1:
        entries = [a for a in affinity.split(";") if a.strip()]
        o.intra_op_num_threads = len(entries) + 1
        o.add_session_config_entry("session.intra_op_thread_affinities", ";".join(entries))
    return o


@contextmanager
def patched_supertonic_options(threads: int, affinity: Optional[str] = None) -> Iterator[None]:
    """Pakiet supertonic sam tworzy SessionOptions - podstawiamy nasze na czas ładowania."""
    import supertonic.loader as loader

    class _OrtProxy(types.ModuleType):
        def __getattr__(self, name: str):
            return getattr(ort, name)

    proxy = _OrtProxy("ort_proxy")
    proxy.SessionOptions = lambda: _SupertonicOpts(session_options(threads, affinity), affinity)  # type: ignore[attr-defined]

    def _session(path, sess_options=None, providers=None, **kw):
        if isinstance(sess_options, _SupertonicOpts):
            sess_options = sess_options._o
        return ort.InferenceSession(path, sess_options=sess_options, providers=providers, **kw)

    proxy.InferenceSession = _session  # type: ignore[attr-defined]
    original = loader.ort
    loader.ort = proxy
    try:
        yield
    finally:
        loader.ort = original


class _SupertonicOpts:
    """supertonic.loader po utworzeniu opcji nadpisuje intra_op_num_threads - przy ustawionym
    affinity liczba wątków musi zgadzać się z liczbą wpisów, więc blokujemy tę zmianę."""

    def __init__(self, opts: ort.SessionOptions, affinity: Optional[str]):
        object.__setattr__(self, "_o", opts)
        object.__setattr__(self, "_lock_threads", bool(affinity))

    def __getattr__(self, name: str):
        return getattr(self._o, name)

    def __setattr__(self, name: str, value) -> None:
        if name == "intra_op_num_threads" and self._lock_threads:
            return
        setattr(self._o, name, value)
