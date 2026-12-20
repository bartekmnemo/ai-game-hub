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

# ---- kreator modeli: rekomendacje dla różnych komputerów
from hub.modelsetup import PARAKEET, WHISPER_TURBO, llm_choices, recommend_llm, recommend_stt  # noqa: E402

def hw(vram: float, ram: float = 32, nvidia: bool = True) -> dict:
    return {"nvidia": nvidia, "vram_gb": vram, "ram_gb": ram}

check("LLM: karta 16 GB (raportuje 15,9) -> Gemma 4 12B", recommend_llm(hw(15.9))[0] == "gemma4:12b-it-qat")
check("LLM: karta 24 GB -> Gemma 4 26B", recommend_llm(hw(23.9))[0] == "gemma4:26b")
check("LLM: karta 8 GB -> Gemma 4 E4B", recommend_llm(hw(7.8))[0] == "gemma4:e4b-it-qat")
check("LLM: karta 6 GB -> Gemma 4 E2B", recommend_llm(hw(5.8))[0] == "gemma4:e2b")
check("LLM: bez NVIDII, 16 GB RAM -> E2B na CPU", recommend_llm(hw(0, 16, False))[0] == "gemma4:e2b")
check("LLM: bez NVIDII, 8 GB RAM -> Gemma 3 1B", recommend_llm(hw(0, 8, False))[0] == "gemma3:1b")
check("STT: karta 16 GB -> Whisper turbo na GPU", recommend_stt(hw(15.9)) is WHISPER_TURBO)
check("STT: karta 8 GB -> Parakeet na CPU (VRAM dla LLM)", recommend_stt(hw(7.8)) is PARAKEET)
check("STT: bez NVIDII -> Parakeet", recommend_stt(hw(0, 16, False)) is PARAKEET)
fits = {c["name"]: c["fits"] for c in llm_choices(hw(7.8))}
check("wybór: 26B oznaczony jako za duży dla 8 GB", fits["gemma4:26b"] is False and fits["gemma4:e4b-it-qat"] is True)
check("Parakeet: pobiera tylko wersję int8 (bez 4,7 GB)", PARAKEET.allow and all("fp16" not in a for a in PARAKEET.allow))

# ---- gry z GitHuba: rozpoznawanie linków
from hub.gameinstall import InstallError, parse_repo  # noqa: E402

for link in ["https://github.com/bartekmnemo/przekonaj-ai", "github.com/bartekmnemo/przekonaj-ai.git",
             "https://github.com/bartekmnemo/przekonaj-ai/tree/main/web", "git@github.com:bartekmnemo/przekonaj-ai.git",
             "bartekmnemo/przekonaj-ai", "  https://www.github.com/bartekmnemo/przekonaj-ai/  "]:
    check(f"link: {link.strip()}", parse_repo(link) == ("bartekmnemo", "przekonaj-ai"))
for bad in ["https://gitlab.com/a/b", "https://github.com/a", "https://github.com/../etc", "a/b; rm -rf", "--upload-pack=x/y",
            "https://evil.com/github.com/a/b", ""]:
    try:
        parse_repo(bad)
        check(f"odrzucony link: {bad!r}", False)
    except InstallError:
        check(f"odrzucony link: {bad!r}", True)

# ---- gry z GitHuba: tylko z listy games.github
from pathlib import Path as _P  # noqa: E402
from hub.gameinstall import GameInstaller, allowed_repos, repo_of_folder  # noqa: E402

check("lista: linki i duplikaty sprowadzone do autor/repo",
      allowed_repos(["https://github.com/bartekmnemo/przekonaj-ai", "BARTEKMNEMO/przekonaj-ai", "zły wpis"]) == ["bartekmnemo/przekonaj-ai"])
_inst = GameInstaller(lambda: {}, lambda: ["bartekmnemo/przekonaj-ai"])
try:
    _inst.install("https://github.com/octocat/Hello-World")
    check("repozytorium spoza listy odrzucone", False)
except InstallError:
    check("repozytorium spoza listy odrzucone", True)
_tmp = _P(tempfile.mkdtemp()) / "gra"
(_tmp / ".git").mkdir(parents=True)
(_tmp / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/bartekmnemo/sandbox_AI-3d_Web.git\n', encoding="utf-8")
check("folder roboczy rozpoznany po .git/config", repo_of_folder(_tmp) == "bartekmnemo/sandbox_AI-3d_Web")

# ---- gry z GitHuba: „✨ Nowa wersja”
import json as _json  # noqa: E402
from hub.gameinstall import UpdateChecker, is_newer  # noqa: E402

check("wersja: ten sam commit -> brak aktualizacji", not is_newer("a" * 40, "a" * 40))
check("wersja: skrócony sha z ZIP-a = ten sam commit", not is_newer("abc1234", "abc1234" + "0" * 33))
check("wersja: inny commit -> aktualizacja", is_newer("a" * 40, "b" * 40))
check("wersja: brak danych (offline) -> bez plakietki", not is_newer("a" * 40, None) and not is_newer(None, "b" * 40))
_saved_home = os.environ.get("AIGH_HOME")
os.environ["AIGH_HOME"] = tempfile.mkdtemp()
try:
    from hub.gameinstall import games_dir as _gd, _sources_file as _sf  # noqa: E402
    for n in ("stara", "nowa", "usunieta-recznie"):
        if n != "usunieta-recznie":
            (_gd() / n).mkdir(parents=True)
    _sf().parent.mkdir(parents=True, exist_ok=True)
    _sf().write_text(_json.dumps({"stara": {"repo": "a/stara", "commit": "1" * 40}, "nowa": {"repo": "a/nowa", "commit": "2" * 40},
                                  "usunieta-recznie": {"repo": "a/x", "commit": "3" * 40}}), encoding="utf-8")
    _asked: list[str] = []
    _heads = {"a/stara": "9" * 40, "a/nowa": "2" * 40}
    _uc = UpdateChecker(lambda r: (_asked.append(r), _heads.get(r))[1])
    check("aktualizacje: liczy tylko grę z nowszą wersją", _uc.check_all() == 1)
    check("aktualizacje: nie pyta o gry, których folderu już nie ma", "a/x" not in _asked)
    check("aktualizacje: plakietka tylko przy starej wersji",
          _uc.status("stara", {"commit": "1" * 40})["update"] and not _uc.status("nowa", {"commit": "2" * 40})["update"])
    _heads.clear()   # brak internetu: nie kasujemy tego, co już wiemy
    _uc.check_all()
    check("aktualizacje: brak sieci nie gasi plakietki", _uc.status("stara", {"commit": "1" * 40})["update"])
    check("aktualizacje: po aktualizacji plakietka znika", not _uc.status("stara", {"commit": "9" * 40})["update"])
finally:
    if _saved_home is None:
        os.environ.pop("AIGH_HOME", None)
    else:
        os.environ["AIGH_HOME"] = _saved_home

# ---- samoaktualizacja Huba
import hashlib as _hl  # noqa: E402
from hub import selfupdate as _su  # noqa: E402
from hub.version import __version__ as _ver  # noqa: E402

check("wersja Huba: X.Y.Z", _su.parse_version(_ver) is not None)
check("nowsza wersja: 1.10.0 > 1.9.9 (liczby, nie tekst)", _su.is_newer("v1.10.0", "1.9.9"))
check("ta sama albo starsza wersja: bez aktualizacji", not _su.is_newer("v1.6.0", "1.6.0") and not _su.is_newer("1.5.9", "1.6.0"))
check("dziwny tag: bez aktualizacji", not _su.is_newer("v2.0-beta", "1.0.0") and not _su.is_newer("latest", "1.0.0"))
_D = "a" * 64
def _rel(tag="v9.0.0", name="AI-Game-Hub-Setup-9.0.0.exe", digest="sha256:" + _D, size=1000, **kw):
    return {"tag_name": tag, "assets": [{"name": name, "digest": digest, "size": size}], "body": "Zmiany", **kw}
_r = _su.pick_release(_rel(), "bartekmnemo/ai-game-hub")
check("wydanie: adres tylko z github.com/<repo>/releases/download",
      _r["url"] == "https://github.com/bartekmnemo/ai-game-hub/releases/download/v9.0.0/AI-Game-Hub-Setup-9.0.0.exe")
for _bad, _why in [(_rel(digest=None), "bez sumy SHA-256"), (_rel(name="AI-Game-Hub-Setup-8.0.0.exe"), "plik z inną wersją niż tag"),
                   (_rel(name="evil.exe"), "obca nazwa pliku"), (_rel(prerelease=True), "wersja testowa (prerelease)"),
                   (_rel(size=0), "zły rozmiar"), (_rel(tag="v9.0.0/../x"), "dziwny tag")]:
    try:
        _su.pick_release(_bad, "bartekmnemo/ai-game-hub")
        check(f"wydanie odrzucone: {_why}", False)
    except ValueError:
        check(f"wydanie odrzucone: {_why}", True)
try:
    _su.fetch_latest("zly/../repo")
    check("złe update.repo odrzucone", False)
except ValueError:
    check("złe update.repo odrzucone", True)
_can, _why = _su.install_mode()
check("tryb deweloperski: bez samoinstalacji (git pull)", not _can and "git pull" in _why)

# pobieranie z prawdziwą weryfikacją sumy (podstawiony serwer zamiast GitHuba)
import httpx as _hx  # noqa: E402
_payload = b"MZ" + b"x" * 5000
_good = {"version": "9.0.0", "tag": "v9.0.0", "name": "AI-Game-Hub-Setup-9.0.0.exe", "size": len(_payload),
         "sha256": _hl.sha256(_payload).hexdigest(), "notes": "",
         "url": "https://github.com/bartekmnemo/ai-game-hub/releases/download/v9.0.0/AI-Game-Hub-Setup-9.0.0.exe"}
_real_stream = _hx.stream
_saved_tmp = os.environ.get("TEMP"), os.environ.get("TMP")
os.environ["TEMP"] = os.environ["TMP"] = tempfile.mkdtemp()
tempfile.tempdir = None
try:
    def _fake_stream(method, url, **kw):
        tr = _hx.MockTransport(lambda req: _hx.Response(200, content=_served))
        return _hx.Client(transport=tr).stream(method, url)
    _hx.stream = _fake_stream
    _up = _su.SelfUpdater("bartekmnemo/ai-game-hub")
    _served = _payload
    _p = _up._download(_good)
    check("pobieranie: zgodna suma -> plik gotowy", _p.is_file() and _su.sha256_file(_p) == _good["sha256"])
    _served = b"MZ" + b"y" * 5000   # podmieniony plik tej samej długości
    try:
        _up._download(_good)
        check("pobieranie: zła suma -> odrzucone", False)
    except ValueError:
        check("pobieranie: zła suma -> odrzucone", True)
    check("pobieranie: odrzucony plik nie zostaje na dysku", not any(_su.download_dir().glob("*.exe")))
    try:
        _up._download({**_good, "url": "https://evil.example/AI-Game-Hub-Setup-9.0.0.exe"})
        check("pobieranie: obcy adres odrzucony", False)
    except ValueError:
        check("pobieranie: obcy adres odrzucony", True)
finally:
    _hx.stream = _real_stream
    for _k, _v in zip(("TEMP", "TMP"), _saved_tmp):
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
    tempfile.tempdir = None

# ---- żądania z obcej strony nie przejdą do funkcji tylko-lokalnych
from types import SimpleNamespace as _NS  # noqa: E402
from hub.api.games import _own_page  # noqa: E402

def _req(host, origin=None):
    hdr = {"host": host}
    if origin:
        hdr["origin"] = origin
    return _NS(headers=hdr, url=_NS(scheme="http"))
check("własna strona Huba: przechodzi", _own_page(_req("127.0.0.1:8000", "http://127.0.0.1:8000")) and _own_page(_req("localhost:8000")))
check("obca strona (Origin) odrzucona", not _own_page(_req("127.0.0.1:8000", "https://zla-strona.example")))
check("DNS rebinding (obca nazwa hosta) odrzucony", not _own_page(_req("zla-strona.example:8000", "http://zla-strona.example:8000")))

# ---- kod parowania nie trafia do logów
check("logi: api_key ukryty", redact('GET /games/x/?api_key=Tajny123&a=1 HTTP') == 'GET /games/x/?api_key=***&a=1 HTTP')
check("logi: game_key ukryty", "Sekret" not in redact("wss://h/ws?game_key=Sekret"))

# ---- llama-server (Muse): parametry żądania, argumenty serwera, wykrywanie pliku GGUF
from hub.config import LlmCfg  # noqa: E402
from hub.discovery import find_gguf  # noqa: E402
from hub.engines.llm import LlamaCppClient  # noqa: E402
from hub.llamacpp_proc import server_args  # noqa: E402

_lc = LlmCfg()
_cli = LlamaCppClient(_lc)
_req0, _show0 = _cli.build_request([{"role": "user", "content": "x"}], json_schema={"type": "object"}, think=False,
                                   options={"num_predict": 70, "num_ctx": 999, "temperature": 0.9})
check("llama: think=false -> poziom z configu, bez myślenia w odpowiedzi",
      _req0["chat_template_kwargs"] == {"reasoning_effort": "low"} and _show0 is False)
check("llama: num_predict + zapas na rozumowanie", _req0["max_tokens"] == 70 + _lc.reasoning_reserve)
check("llama: num_ctx z żądania nie trafia do serwera", "num_ctx" not in _req0 and _req0["temperature"] == 0.9)
check("llama: schemat JSON jako response_format", _req0["response_format"]["json_schema"]["schema"] == {"type": "object"})
check("llama: think=true -> high i myślenie widoczne", _cli.effort(True) == ("high", True))
check("llama: think='medium' -> medium", _cli.effort("medium") == ("medium", True))
check("llama: think=None -> domyślne z configu", _cli.effort(None) == ("low", False))
try:
    _cli.resolve_model("inny-model")
    check("llama: obcy model w żądaniu odrzucony", False)
except Exception:
    check("llama: obcy model w żądaniu odrzucony", True)
_args = server_args(_lc, Path("D:/m/Muse.gguf"))
check("llama-server: bez mmproj, flash attention, KV q8_0, port z adresu",
      "--no-mmproj" in _args and _args[_args.index("-fa") + 1] == "on" and _args[_args.index("-ctk") + 1] == "q8_0"
      and _args[_args.index("--port") + 1] == "8090" and _args[_args.index("-c") + 1] == str(_lc.num_ctx))
with tempfile.TemporaryDirectory() as _gd:
    _g = Path(_gd)
    for _n, _sz in (("mmproj-Muse-Glimmer-1.5-30B-Q4_K_M.gguf", 2), ("Muse-Glimmer-1.5-30B-UD-IQ3_M.gguf", 2),
                    ("Muse-Glimmer-1.5-30B-Q8-00002-of-00002.gguf", 2), ("Muse-Glimmer-1.5-30B-tiny.gguf", 0)):
        with open(_g / _n, "wb") as _f:
            _f.truncate(_sz * 1024 * 1_048_576 if _sz else 10)   # plik rzadki: zajmuje rozmiar, nie miejsce
    _found = find_gguf(_g, "Muse-Glimmer-1.5-30B*.gguf")
    check("GGUF: model, nie mmproj ani druga część ani malutki plik", _found is not None and _found.name == "Muse-Glimmer-1.5-30B-UD-IQ3_M.gguf",
          str(_found))

# ---- pętle Muse: emoji, powtórzona fraza, domknięcie urwanego JSON-a, limity pól sędziego
import json as _json  # noqa: E402
from hub.engines.llm import SymbolLoopGuard, close_json  # noqa: E402
from hub.judge import judge_schema, trim_loop  # noqa: E402
from hub.schemas import JudgeConfig  # noqa: E402

_g = SymbolLoopGuard()
_ok_txt = _g.feed("Wchodź! 🎉🕺 👨\u200d🦰👍🏽 ok") + _g.flush()
check("emoji: kilka emoji przechodzi bez zmian", _ok_txt == "Wchodź! 🎉🕺 👨\u200d🦰👍🏽 ok" and not _g.tripped)
_g = SymbolLoopGuard()
_part = _g.feed('{"changes": [{"player_id": "p1", "delta": 4}], "comment": "Wchodź! ' + "😉" * 30)
check("emoji: pętla ucięta, JSON domknięty", _g.tripped and _json.loads(_part + close_json(_part))["changes"][0]["delta"] == 4)
check("pętla frazy przycięta", trim_loop("Zenon lubi Zenona klubu Zenona klubu Zenona klubu Zen") == "Zenon lubi Zenona klubu…")
check("zwykłe powtórzenie zostaje", trim_loop("Tak, tak, wchodź! ha ha ha!") == "Tak, tak, wchodź! ha ha ha!")
_sch = judge_schema(["p1"], JudgeConfig(rules="x", extra_properties={"tytul": {"type": "string"}, "chwyt": {"type": "string", "enum": ["a"]}}))
check("sędzia: limity długości pól tekstowych",
      _sch["properties"]["comment"]["maxLength"] == 300 and _sch["properties"]["tytul"]["maxLength"] == 300
      and "maxLength" not in _sch["properties"]["chwyt"]
      and _sch["properties"]["changes"]["items"]["properties"]["reason"]["maxLength"] == 220)

# --- STT: filtr zmyśleń Whispera i podpowiedź słownictwa
from hub.config import SttCfg  # noqa: E402
from hub.engines.stt import build_prompt, clean_segment  # noqa: E402

_P = SttCfg().whisper_prompt
check("whisper: zmyślenia z napisów wycięte",
      all(clean_segment(t) == "" for t in ["Dziękuje za oglądanie!", "Dzięki za obejrzenie.", "Napisy wykonane przez społeczność Amara.org",
                                           "Wszelkie prawa zastrzeżone.", "KONIEC", "[Muzyka]", "♪♪♪", "Zasubskrybuj kanał!",
                                           "Do zobaczenia w następnym odcinku."]))
check("whisper: mowa z przekleństwami zostaje",
      clean_segment("Kurwa, znowu przegrałem!") == "Kurwa, znowu przegrałem!"
      and clean_segment("Do zobaczenia jutro, Zenon.") == "Do zobaczenia jutro, Zenon."
      and clean_segment("Koniec gry, wygrałem!") == "Koniec gry, wygrałem!")
check("whisper: powtórzona podpowiedź i bełkot wycięte",
      clean_segment("kurwa, chuj, pierdolić, spierdalaj", _P) == "" and clean_segment("Zajnę się", "", 0.0, -1.9) == ""
      and clean_segment("Kurwa, chuj", _P) == "Kurwa, chuj")
check("whisper: notatki [muzyka] usunięte z mowy", clean_segment("(śmiech) No weź, serio?") == "No weź, serio?")
check("whisper: podpowiedź = słownictwo + słowa z gry na końcu",
      build_prompt(_P, "Zenon, Grażyna").endswith("Zenon, Grażyna") and build_prompt(None, "  ") is None
      and len(build_prompt(_P, "x" * 900)) == 600)

# --- kreator: Muse i llama.cpp
from hub.llamacpp_proc import LlamaServerError  # noqa: E402
from hub.modelsetup import LLAMA_CPP_ASSETS, MUSE, cuda_flavor, llama_cpp_size, muse_fits  # noqa: E402

check("kreator: Muse tylko na karcie NVIDIA 16 GB",
      muse_fits({"nvidia": True, "vram_gb": 15.9}) and not muse_fits({"nvidia": True, "vram_gb": 12.0})
      and not muse_fits({"nvidia": False, "vram_gb": 0}))
check("kreator: CUDA 13.5 od sterownika 580, starsze 12.4",
      cuda_flavor({"driver": "617.42"}) == "13.5" and cuda_flavor({"driver": "572.16"}) == "12.4"
      and cuda_flavor({}) == "12.4" and llama_cpp_size({"driver": "617.42"}) == sum(x[1] for x in LLAMA_CPP_ASSETS["13.5"]))
check("kreator: Muse przypięta (plik, rozmiar, SHA-256)",
      MUSE.file.endswith("UD-IQ3_M.gguf") and MUSE.size_gb == 13.35 and len(MUSE.sha256) == 64 and len(MUSE.revision) == 40)
check("llama-server: brak plików = rodzaj missing", LlamaServerError("x", "missing").kind == "missing"
      and LlamaServerError("y").kind == "failed")

# --- wizja (opcja): projektor na CPU, obrazek tylko w ostatniej wypowiedzi gracza
from hub.config import LlmCfg  # noqa: E402
from hub.llamacpp_proc import find_mmproj, server_args  # noqa: E402
from hub.modelsetup import MUSE_VISION  # noqa: E402
from hub.pipeline import with_image  # noqa: E402

_a0, _a1 = server_args(LlmCfg(), Path("m.gguf")), server_args(LlmCfg(), Path("m.gguf"), Path("mmproj-x.gguf"))
check("wizja: domyślnie bez projektora, włączona = mmproj na CPU",
      "--no-mmproj" in _a0 and "--mmproj" not in _a0 and "--no-mmproj-offload" in _a1 and "--no-mmproj" not in _a1
      and _a1[_a1.index("--mmproj") + 1] == "mmproj-x.gguf" and LlmCfg().vision is False)
with tempfile.TemporaryDirectory() as _d:
    _dd = Path(_d)
    (_dd / "mmproj-Muse-Glimmer-1.5-30B-BF16.gguf").write_bytes(b"x" * 30)
    (_dd / "mmproj-Muse-Glimmer-1.5-30B-Q4_K_M.gguf").write_bytes(b"x" * 10)
    check("wizja: z kilku projektorów wybiera najmniejszy, brak folderu = None",
          find_mmproj(_dd, LlmCfg().mmproj_pattern).name.endswith("Q4_K_M.gguf") and find_mmproj(None, "*") is None)
_msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "stare"}, {"role": "assistant", "content": "a"},
         {"role": "user", "content": "nowe"}]
with_image(_msgs, "QUJD")
check("wizja: obrazek tylko w ostatniej wypowiedzi gracza, czysty base64 -> data URL",
      _msgs[1]["content"] == "stare" and _msgs[3]["content"][0]["image_url"]["url"] == "data:image/jpeg;base64,QUJD"
      and _msgs[3]["content"][1] == {"type": "text", "text": "nowe"})
check("wizja: projektor przypięty (Q4_K_M, rozmiar, SHA-256, rewizja Muse)",
      MUSE_VISION.file.endswith("Q4_K_M.gguf") and MUSE_VISION.size_bytes == 1_664_293_824 and len(MUSE_VISION.sha256) == 64
      and MUSE_VISION.revision == MUSE.revision)

print(f"\n{ok}/{ok + fail} testów OK")
sys.exit(1 if fail else 0)
