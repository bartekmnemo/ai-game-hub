"""Test rejestru gier (bez uruchomionego Huba): wykrywanie, game.json i blokada niebezpiecznych ścieżek.

    python tests/games_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hub.config import Settings  # noqa: E402
from hub.games import GameRegistry, load_game, qr_rows, slugify  # noqa: E402

ok = fail = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1
    print(f"  [{'OK' if cond else 'BŁĄD'}] {name}" + (f"  {detail}" if detail and not cond else ""))


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    a = root / "Gra_A"
    (a / "web" / "js").mkdir(parents=True)
    (a / "web" / "index.html").write_text("<h1>A</h1>", encoding="utf-8")
    (a / "web" / "js" / "main.js").write_text("1", encoding="utf-8")
    (a / "server.py").write_text("secret", encoding="utf-8")
    (a / "web" / "thumbnail.png").write_bytes(b"x")
    (a / "game.json").write_text(json.dumps({"id": "Gra A!", "name": "Gra A", "icon": "🎲", "web_root": "web"}), encoding="utf-8")
    b = root / "Gra_B"   # bez game.json, pliki w korzeniu
    (b / ".git").mkdir(parents=True)
    (b / ".git" / "config").write_text("x", encoding="utf-8")
    (b / "index.html").write_text("<h1>B</h1>", encoding="utf-8")
    (b / "start.bat").write_text("x", encoding="utf-8")
    (b / "key.pem").write_text("x", encoding="utf-8")
    c = root / "Zla_gra"   # web_root wychodzi poza folder gry
    c.mkdir()
    (c / "game.json").write_text(json.dumps({"web_root": "../Gra_A"}), encoding="utf-8")
    (root / "notatki").mkdir()   # zwykły folder, nie gra

    reg = GameRegistry(Settings.model_validate({"games": {"dirs": [str(root)]}}))
    games = reg.scan(force=True)
    check("wykryto dokładnie dwie gry", sorted(games) == ["gra-a", "gra-b"], str(sorted(games)))
    check("slug z game.json", slugify("Gra A!") == "gra-a")
    check("web_root poza folderem gry odrzucony", load_game(c) is None)
    ga, gb = games["gra-a"], games["gra-b"]
    check("nazwa i ikona z game.json", ga.name == "Gra A" and ga.icon == "🎲")
    check("nazwa domyślna z folderu", gb.name == "Gra B")
    check("miniaturka wykryta po nazwie pliku", (ga.public()["thumbnail"] or "").startswith("/games/gra-a/thumbnail.png?v="))
    check("brak miniaturki to None", gb.public()["thumbnail"] is None)

    def served(g, rel):
        return reg.resolve_file(g, rel) is not None

    check("strona startowa", served(ga, "") and served(gb, ""))
    check("plik w podfolderze", served(ga, "js/main.js"))
    check("wyjście poza web_root (..)", not served(ga, "../server.py"))
    check("wyjście poza web_root (backslash)", not served(ga, "..\\server.py"))
    check("ścieżka bezwzględna z literą dysku", not served(ga, str(a / "server.py")))
    check("folder .git", not served(gb, ".git/config"))
    check("skrypt .bat", not served(gb, "start.bat"))
    check("klucz .pem", not served(gb, "key.pem"))
    check("game.json nie jest podawany", not served(gb, "game.json") and (b / "index.html").exists())
    check("nieistniejący plik", not served(ga, "brak.js"))

    off = GameRegistry(Settings.model_validate({"games": {"enabled": False, "dirs": [str(root)]}}))
    check("games.enabled: false wyłącza gry", off.scan(force=True) == {})

rows = qr_rows("https://192.168.1.50:8000/games/gra-a/")
check("kod QR to kwadrat ze znaków 0/1", bool(rows) and all(len(r) == len(rows) and set(r) <= {"0", "1"} for r in rows))

print(f"\n{ok}/{ok + fail} testów OK")
sys.exit(1 if fail else 0)
