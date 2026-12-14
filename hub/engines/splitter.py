"""Dzielenie strumienia tokenów na zdania (TTS startuje po pierwszym zdaniu)
oraz wyciąganie pola tekstowego z częściowego JSON-a w locie."""
from __future__ import annotations

import json
import re
from typing import Optional

_ABBREV = {"np", "itd", "itp", "tzn", "tj", "dr", "mgr", "inż", "prof", "ul", "al", "godz", "min", "tzw", "wg", "ok", "m.in", "pkt", "nr", "św", "r", "zł", "gr", "p"}
_END = re.compile(r"([.!?…]+[\"'»”)]*)(\s+)")
_SOFT = re.compile(r"([,;:—–-])(\s+)")


class SentenceSplitter:
    """Zbiera tokeny i oddaje gotowe zdania.

    first_min_chars - pierwsze zdanie może być krótkie (szybki start audio),
    min_chars - kolejne łączymy w sensowne kawałki,
    max_chars - powyżej tego tniemy na przecinku, żeby nie czekać za długo.
    """

    def __init__(self, first_min_chars: int = 8, min_chars: int = 30, max_chars: int = 160,
                 first_soft_min: Optional[int] = 18):
        self.buf = ""
        self.first_soft_min = first_soft_min  # pierwszy kawałek może kończyć się na przecinku (szybszy start głosu)
        self.first_min = first_min_chars
        self.min_chars = min_chars
        self.max_chars = max_chars
        self.emitted = 0

    def _threshold(self) -> int:
        return self.first_min if self.emitted == 0 else self.min_chars

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            sentence, self.buf = self.buf[:cut].strip(), self.buf[cut:].lstrip()
            if sentence:
                out.append(sentence)
                self.emitted += 1
        return out

    def _find_cut(self) -> Optional[int]:
        thr = self._threshold()
        for m in _END.finditer(self.buf):
            end = m.end(1)
            if end < thr:
                continue
            before = self.buf[:m.start(1)]
            word = re.findall(r"[\w.]+$", before)
            if m.group(1) == "." and word and (word[-1].lower() in _ABBREV or word[-1].isdigit()):
                continue
            return m.end()
        if self.emitted == 0 and self.first_soft_min:
            soft = [m for m in _SOFT.finditer(self.buf) if m.end(1) >= self.first_soft_min and m.group(1) in ",;:—–"]
            if soft:
                return soft[0].end()
        if len(self.buf) > self.max_chars:
            soft = [m for m in _SOFT.finditer(self.buf) if m.end(1) >= self.min_chars]
            if soft:
                return soft[-1].end()
            sp = self.buf.rfind(" ", 0, self.max_chars)
            if sp > self.min_chars:
                return sp + 1
        return None

    def flush(self) -> list[str]:
        rest = self.buf.strip()
        self.buf = ""
        if rest:
            self.emitted += 1
            return [rest]
        return []


class JsonFieldStreamer:
    """Wyciąga w locie wartość pola tekstowego (np. "reakcja_npc") z częściowego JSON-a."""

    def __init__(self, field: str):
        self.field = field
        self.raw = ""
        self._pos: Optional[int] = None  # indeks pierwszego znaku wartości
        self._done = False
        self._emitted = 0  # ile znaków zdekodowanej wartości już oddano
        self._pattern = re.compile(r'"' + re.escape(field) + r'"\s*:\s*"')

    def feed(self, chunk: str) -> str:
        """Zwraca nowy fragment wartości pola (zdekodowany)."""
        self.raw += chunk
        if self._done:
            return ""
        if self._pos is None:
            m = self._pattern.search(self.raw)
            if not m:
                return ""
            self._pos = m.end()
        value, closed = self._decode_partial(self.raw[self._pos:])
        self._done = closed
        new = value[self._emitted:]
        self._emitted = len(value)
        return new

    @staticmethod
    def _decode_partial(s: str) -> tuple[str, bool]:
        out = []
        i = 0
        while i < len(s):
            c = s[i]
            if c == '"':
                return "".join(out), True
            if c == "\\":
                if i + 1 >= len(s):
                    break
                n = s[i + 1]
                if n == "u":
                    if i + 6 > len(s):
                        break
                    try:
                        out.append(chr(int(s[i + 2:i + 6], 16)))
                    except ValueError:
                        pass
                    i += 6
                    continue
                out.append({"n": "\n", "t": "\t", "r": "", "b": "", "f": ""}.get(n, n))
                i += 2
                continue
            out.append(c)
            i += 1
        return "".join(out), False

    def parse_full(self) -> Optional[dict]:
        txt = self.raw.strip()
        try:
            data = json.loads(txt)
            return data if isinstance(data, dict) else {"value": data}
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", txt, re.DOTALL)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    return None
        return None


def pick_speech_field(schema: Optional[dict], preferred: Optional[str]) -> Optional[str]:
    """Pole, które ma zostać przeczytane na głos w trybie JSON."""
    if preferred:
        return preferred
    if not schema:
        return None
    props = schema.get("properties") or {}
    for name in ("reakcja_npc", "odpowiedz", "text", "reply", "dialogue", "speech"):
        if name in props:
            return name
    for name, spec in props.items():
        if isinstance(spec, dict) and spec.get("type") == "string":
            return name
    return None
