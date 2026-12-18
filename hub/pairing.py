"""Kod parowania telefonów i ukrywanie go w logach.

Kod zastępuje ręcznie wpisywane hasło Wi-Fi: Hub losuje go sam przy pierwszym starcie, zapisuje w
data/pairing_key.txt i dokleja do kodu QR. Telefon bez kodu nie dostanie się do modeli AI.
Własny klucz w security.api_key (config) ma pierwszeństwo przed kodem z pliku.
"""
from __future__ import annotations

import logging
import re
import secrets
from pathlib import Path

from .config import Settings, base_dir

log = logging.getLogger("hub.pairing")
_KEY_RE = re.compile(r"((?:api_key|game_key)=)[^&\s\"']+", re.IGNORECASE)


def pairing_key_path() -> Path:
    return base_dir() / "data" / "pairing_key.txt"


def _new_key() -> str:
    return secrets.token_urlsafe(18)


def _write(key: str) -> None:
    p = pairing_key_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(key + "\n", encoding="utf-8")


def load_or_create_pairing_key() -> str:
    p = pairing_key_path()
    try:
        key = p.read_text(encoding="utf-8").strip()
        if len(key) >= 16:
            return key
    except OSError:
        pass
    key = _new_key()
    _write(key)
    log.info("Utworzono nowy kod parowania telefonów (%s)", p)
    return key


def apply_pairing(settings: Settings) -> bool:
    """Ustawia kod parowania jako klucz API, gdy w configu nie ma własnego. Zwraca True, jeśli użyto kodu z pliku."""
    if settings.security.api_key:
        return False
    settings.security.api_key = load_or_create_pairing_key()
    return True


def rotate_pairing_key(settings: Settings) -> str:
    """Nowy kod: wszystkie sparowane telefony muszą ponownie zeskanować QR. Działa od razu, bez restartu."""
    key = _new_key()
    _write(key)
    settings.security.api_key = key
    log.info("Wygenerowano nowy kod parowania - telefony muszą zeskanować nowy kod QR")
    return key


def redact(text: str) -> str:
    return _KEY_RE.sub(r"\1***", text)


class RedactKeysFilter(logging.Filter):
    """Usuwa kod parowania / klucz API z adresów zapisywanych w logach (linki z QR zawierają ?api_key=)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if "_key=" in msg.lower():
            record.msg, record.args = redact(msg), ()
        return True
