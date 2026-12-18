"""Test folderu domowego (wersja przenośna / zainstalowana), zapory i kodu parowania (bez uruchomionego Huba).

    python tests/platform_test.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hub import config  # noqa: E402
from hub.netcheck import evaluate, fix_script  # noqa: E402
from hub.pairing import redact  # noqa: E402

ok = fail = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1
    print(f"  [{'OK' if cond else 'BŁĄD'}] {name}" + (f"  {detail}" if detail and not cond else ""))


def as_frozen(exe: Path):
    """Udaje exe z PyInstallera w podanym folderze."""
    sys.frozen = True  # type: ignore[attr-defined]
    sys.executable = str(exe)


real_exe, saved_env = sys.executable, {k: os.environ.get(k) for k in ("AIGH_HOME", "LOCALAPPDATA")}
try:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        os.environ.pop("AIGH_HOME", None)
        os.environ["LOCALAPPDATA"] = str(root / "LocalAppData")

        check("tryb deweloperski: folder projektu", config.home_dir() == config.base_dir())

        inst = root / "Program Files" / "AI Game Hub"
        inst.mkdir(parents=True)
        as_frozen(inst / "ai-game-hub.exe")
        home = config.home_dir()
        check("zainstalowany: %LOCALAPPDATA%\\AI Game Hub", home == root / "LocalAppData" / "AI Game Hub", str(home))
        check("zainstalowany: folder utworzony", home.is_dir())
        check("zainstalowany: config.local.yaml u użytkownika", config.local_config_path().parent == home)
        check("zainstalowany: config.yaml obok exe", config.config_path().parent == inst)
        check("zainstalowany: baza w folderze użytkownika", config.Settings().db_file().parent == home / "data")

        port = root / "Przenosna"
        port.mkdir()
        (port / "portable.txt").write_text("", encoding="utf-8")
        as_frozen(port / "ai-game-hub.exe")
        check("przenośny (portable.txt): obok exe", config.home_dir() == port)

        old = root / "StaraWersja"
        (old / "data").mkdir(parents=True)
        as_frozen(old / "ai-game-hub.exe")
        check("stara wersja z data\\: zostaje obok exe", config.home_dir() == old)

        os.environ["AIGH_HOME"] = str(root / "profil")
        check("AIGH_HOME wymusza folder", config.home_dir() == root / "profil")
finally:
    if hasattr(sys, "frozen"):
        del sys.frozen
    sys.executable = real_exe
    for k, v in saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# ---- zapora: ocena wyniku PowerShella
allow_any = {"name": "ai-game-hub", "profile": "Any"}
check("zapora: reguła Any -> ok", evaluate({"category": "Public", "firewall_on": True, "allow": allow_any, "block": []})["status"] == "ok")
check("zapora: reguła tylko Private w sieci Public -> missing",
      evaluate({"category": "Public", "firewall_on": True, "allow": [{"name": "x", "profile": "Private"}], "block": []})["status"] == "missing")
check("zapora: blokada wygrywa z zezwoleniem",
      evaluate({"category": "Private", "firewall_on": True, "allow": [allow_any],
                "block": [{"name": "x", "profile": "Private, Public"}]})["status"] == "blocked")
check("zapora: wyłączona -> ok", evaluate({"category": "Public", "firewall_on": False, "allow": [], "block": [allow_any]})["status"] == "ok")
check("zapora: sieć domenowa = profil Domain",
      evaluate({"category": "DomainAuthenticated", "firewall_on": True, "allow": [{"name": "x", "profile": "Domain"}], "block": []})["status"] == "ok")
check("zapora: brak sieci -> unknown", evaluate({})["status"] == "unknown")
check("zapora: sieć publiczna oznaczona", evaluate({"category": "Public", "firewall_on": True})["public"] is True)

fs = fix_script(8001, [r"C:\Program Files\AI Game Hub\ai-game-hub.exe", "C:\\O'Brien\\hub.exe"])
check("naprawa: tylko sieć lokalna i TCP 8001", "-RemoteAddress LocalSubnet" in fs and "-Protocol TCP -LocalPort 8001" in fs)
check("naprawa: apostrof w ścieżce jest bezpieczny", "'C:\\O''Brien\\hub.exe'" in fs)
check("naprawa: usuwa tylko reguły blokujące", "$_.Action -eq 'Block'" in fs)

# ---- kod parowania nie trafia do logów
check("logi: api_key ukryty", redact('GET /games/x/?api_key=Tajny123&a=1 HTTP') == 'GET /games/x/?api_key=***&a=1 HTTP')
check("logi: game_key ukryty", "Sekret" not in redact("wss://h/ws?game_key=Sekret"))

print(f"\n{ok}/{ok + fail} testów OK")
sys.exit(1 if fail else 0)
