"""Porównanie rozpoznawania mowy na własnych nagraniach: Whisper „po staremu” i „po nowemu”.

Po staremu = bez podpowiedzi słownictwa i bez filtra zmyśleń (jak w Hubie 1.7.0).
Po nowemu   = podpowiedź z config (stt.whisper_prompt) + słowa z gry (--hint) + filtr zmyśleń.

Użycie (Hub może być wyłączony; skrypt sam ładuje Whispera):
  .venv\\Scripts\\python.exe tests\\stt_check.py "C:\\Users\\Ja\\Documents\\Nagrania dźwięku"
  .venv\\Scripts\\python.exe tests\\stt_check.py FOLDER --hint "Zenon, Grażyna, klub Pod Kogutem"

Nagrania: dowolny format, który zna Hub (m4a z Rejestratora dźwięku, wav, mp3, ogg, webm).
Wzorzec (opcjonalny): plik o tej samej nazwie z rozszerzeniem .txt z tym, co naprawdę powiedziano.
Wtedy skrypt liczy błąd słów (WER). Nagranie ciszy/szumu: wpisz w .txt pustą linię - poprawny wynik to brak tekstu.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hub.audio import AudioDecodeError, decode_to_mono16k  # noqa: E402
from hub.config import load_settings  # noqa: E402
from hub.discovery import discover  # noqa: E402
from hub.engines.stt import EmptyAudioError, SttEngine  # noqa: E402

AUDIO = {".m4a", ".wav", ".mp3", ".ogg", ".webm", ".opus", ".flac", ".aac", ".mp4"}


def words(s: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", s).lower())


def wer(ref: str, hyp: str) -> float:
    r, h = words(ref), words(hyp)
    if not r:
        return 0.0 if not h else 1.0
    d = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hw in enumerate(h, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (rw != hw))
    return d[len(h)] / len(r)


def make(settings, whisper_dir: str, new: bool) -> SttEngine:
    cfg = settings.stt.model_copy(update={
        "engine": "whisper", "fallback": None,
        "whisper_prompt": settings.stt.whisper_prompt if new else None,
        "hallucination_filter": new})
    eng = SttEngine(cfg, None, None, whisper_dir)
    eng.load()
    return eng


def run(eng: SttEngine, x, hint) -> tuple[str, float]:
    t = time.perf_counter()
    try:
        text = eng.transcribe(x, None, hint)
    except EmptyAudioError:
        text = ""
    return text, time.perf_counter() - t


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--hint", default=None, help="słowa z gry (imiona, nazwy) - jak stt_hint w turze")
    a = ap.parse_args()
    files = sorted(p for p in a.folder.iterdir() if p.suffix.lower() in AUDIO)
    if not files:
        print(f"Brak nagrań w {a.folder}")
        return 1
    settings = load_settings()
    models = discover(settings)
    w = models.get("whisper")
    if not (w and w.ok):
        print("Nie znalazłem modelu Whisper - uruchom kreator modeli w Hubie.")
        return 1
    print(f"Whisper: {w.path}\nNagrań: {len(files)}\n")
    old, new = make(settings, w.path, False), make(settings, w.path, True)
    print(f"Silnik: {new.name}\n")
    tot = {"old": [], "new": []}
    rows = []
    for f in files:
        try:
            x = decode_to_mono16k(f.read_bytes())
        except AudioDecodeError as e:
            print(f"■ {f.name}: pomijam - {e}\n")
            continue
        ref_f = f.with_suffix(".txt")
        ref = ref_f.read_text(encoding="utf-8").strip() if ref_f.exists() else None
        t_old, s_old = run(old, x, None)
        t_new, s_new = run(new, x, a.hint)
        print(f"■ {f.name} ({x.size / 16000:.1f} s)")
        if ref is not None:
            print(f"  wzorzec : {ref or '(cisza - nic)'}")
        print(f"  staro   : {t_old or '(nic)'}   [{s_old:.2f} s]")
        print(f"  nowo    : {t_new or '(nic)'}   [{s_new:.2f} s]")
        if ref is not None:
            e_old, e_new = wer(ref, t_old), wer(ref, t_new)
            tot["old"].append(e_old)
            tot["new"].append(e_new)
            mark = "lepiej" if e_new < e_old else ("gorzej" if e_new > e_old else "tak samo")
            print(f"  błąd słów: staro {e_old:.0%}, nowo {e_new:.0%} -> {mark}")
            rows.append(mark)
        print()
    if tot["new"]:
        n = len(tot["new"])
        print(f"PODSUMOWANIE ({n} nagrań ze wzorcem): średni błąd słów staro {sum(tot['old']) / n:.1%}, "
              f"nowo {sum(tot['new']) / n:.1%}; lepiej {rows.count('lepiej')}, gorzej {rows.count('gorzej')}, "
              f"tak samo {rows.count('tak samo')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
