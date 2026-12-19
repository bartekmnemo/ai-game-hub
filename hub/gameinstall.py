"""Instalowanie gier z GitHuba do folderu gier użytkownika (home/games).

- Git zainstalowany: `git clone --depth 1`. Prywatne repozytoria działają przez Menedżera poświadczeń Gita
  (okno logowania GitHuba) - Hub nie widzi i nie zapisuje żadnych haseł ani tokenów.
- Bez Gita: publiczne repozytoria jako archiwum ZIP z codeload.github.com.
- Po pobraniu sprawdzamy, czy to gra dla Huba (game.json albo index.html); jeśli nie - folder jest usuwany.
- Instaluje WYŁĄCZNIE repozytoria z listy games.github (config.local.yaml) - żadnych dowolnych linków.
- Hub zapamiętuje źródło w home/data/game_sources.json, więc umie grę zaktualizować i usunąć.
  Usuwa wyłącznie gry, które sam zainstalował (nigdy folderów z games.dirs).
- UpdateChecker co jakiś czas pyta GitHuba o najnowszą wersję zainstalowanych gier (bez pobierania plików)
  i oznacza te, które mają aktualizację („✨ Nowa wersja” w bibliotece).
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import httpx

from .config import home_dir
from .games import load_game

log = logging.getLogger("hub.gameinstall")
NAME_RE = r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,99})"
MAX_ZIP_BYTES = 2 * 1024**3
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class InstallError(Exception):
    pass


# ---------------------------------------------------------------- link
def parse_repo(text: str) -> tuple[str, str]:
    """'https://github.com/a/b', 'github.com/a/b.git', 'git@github.com:a/b.git', 'a/b' -> ('a', 'b')."""
    t = (text or "").strip()
    m = (re.fullmatch(rf"(?:https?://)?(?:www\.)?github\.com/({NAME_RE})/({NAME_RE})(?:/.*)?", t, re.I)
         or re.fullmatch(rf"git@github\.com:({NAME_RE})/({NAME_RE})", t, re.I)
         or re.fullmatch(rf"({NAME_RE})/({NAME_RE})", t))
    if not m:
        raise InstallError("To nie wygląda na link do repozytorium GitHub (np. https://github.com/autor/gra).")
    owner, repo = m.group(1), m.group(2)
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not repo or repo in (".", "..") or owner in (".", ".."):
        raise InstallError("Niepoprawna nazwa repozytorium.")
    return owner, repo


def games_dir() -> Path:
    return home_dir() / "games"


def _sources_file() -> Path:
    return home_dir() / "data" / "game_sources.json"


def load_sources() -> dict[str, dict]:
    try:
        d = json.loads(_sources_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_sources(d: dict[str, dict]) -> None:
    p = _sources_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def source_for(folder: Path) -> Optional[dict]:
    """Źródło gry, jeśli to Hub ją zainstalował (folder w home/games i wpis w game_sources.json)."""
    try:
        if folder.resolve().parent != games_dir().resolve():
            return None
    except OSError:
        return None
    return load_sources().get(folder.name)


def allowed_repos(entries: list[str]) -> list[str]:
    """games.github -> ['autor/repo', …] (bez duplikatów; błędne wpisy są pomijane z ostrzeżeniem)."""
    out: list[str] = []
    for e in entries or []:
        try:
            o, r = parse_repo(str(e))
        except InstallError:
            log.warning("games.github: pomijam niepoprawny wpis %r", e)
            continue
        if f"{o}/{r}".lower() not in {x.lower() for x in out}:
            out.append(f"{o}/{r}")
    return out


def repo_of_folder(folder: Path) -> Optional[str]:
    """'autor/repo', gdy folder to klon z GitHuba (czyta .git/config, bez uruchamiania gita)."""
    try:
        text = (folder / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(rf"url\s*=\s*(?:https://(?:[^@/\s]+@)?github\.com/|git@github\.com:)({NAME_RE})/({NAME_RE})", text)
    if not m:
        return None
    repo = m.group(2)[:-4] if m.group(2).lower().endswith(".git") else m.group(2)
    return f"{m.group(1)}/{repo}"


def availability(allowed: list[str], games: dict) -> list[dict]:
    """Stan każdej gry z listy: installed (zainstalowana przez Hub), local (jest w folderze roboczym) albo available."""
    src = load_sources()
    by_repo_inst = {str(v.get("repo", "")).lower(): k for k, v in src.items() if (games_dir() / k).is_dir()}
    by_repo_game = {}
    for g in games.values():
        r = repo_of_folder(g.folder)
        if r:
            by_repo_game.setdefault(r.lower(), g)
    out = []
    for full in allowed:
        g = by_repo_game.get(full.lower())
        if full.lower() in by_repo_inst:
            state = "installed"
        elif g is not None:
            state = "local"
        else:
            state = "available"
        out.append({"repo": full, "url": f"https://github.com/{full}", "state": state, "dir": by_repo_inst.get(full.lower()),
                    "game_id": g.id if g else None, "name": g.name if g else full.split("/", 1)[1],
                    "icon": g.icon if g else "🎮", "folder": str(g.folder) if g else None})
    return out


def find_git() -> Optional[str]:
    g = shutil.which("git")
    if g:
        return g
    for p in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe",
              Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Git" / "cmd" / "git.exe"):
        if p.is_file():
            return str(p)
    return None


def _rmtree(p: Path) -> None:
    def onerr(func, path, _exc):   # pliki .git są tylko do odczytu na Windows
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    if p.exists():
        shutil.rmtree(p, onerror=onerr)


# ---------------------------------------------------------------- zadania
@dataclass
class InstallJob:
    id: str
    repo: str
    action: str                  # install | update
    status: str = "running"      # running | done | error
    message: str = "Łączę się z GitHubem…"
    percent: Optional[float] = None
    game_id: Optional[str] = None
    started_at: float = field(default_factory=time.time)

    def public(self) -> dict:
        return {"id": self.id, "repo": self.repo, "action": self.action, "status": self.status,
                "message": self.message, "percent": self.percent, "game_id": self.game_id}


class GameInstaller:
    def __init__(self, known_ids: Callable[[], dict[str, Path]], allowed: Callable[[], list[str]] = list) -> None:
        """known_ids() -> {id gry: folder} dla gier, które Hub już widzi (żeby nie zdublować gry);
        allowed() -> repozytoria „autor/repo”, które wolno instalować (games.github)."""
        self.known_ids = known_ids
        self.allowed = allowed
        self.jobs: dict[str, InstallJob] = {}
        self._lock = threading.Lock()
        self._n = 0

    def public_jobs(self) -> list[dict]:
        return [j.public() for j in sorted(self.jobs.values(), key=lambda j: j.started_at)][-10:]

    def _new_job(self, repo: str, action: str) -> InstallJob:
        with self._lock:
            if any(j.repo.lower() == repo.lower() and j.status == "running" for j in self.jobs.values()):
                raise InstallError("Ta gra jest właśnie pobierana.")
            self._n += 1
            job = self.jobs[str(self._n)] = InstallJob(str(self._n), repo, action)
            return job

    def _run(self, job: InstallJob, fn: Callable[[InstallJob], None]) -> None:
        def run() -> None:
            try:
                fn(job)
                job.status, job.percent = "done", 100.0
            except InstallError as e:
                job.status, job.message = "error", str(e)
            except Exception as e:    # noqa: BLE001
                log.exception("Instalacja gry %s nie powiodła się", job.repo)
                job.status, job.message = "error", _friendly(e)
        threading.Thread(target=run, name=f"game-{job.action}-{job.id}", daemon=True).start()

    # -- instalacja
    def install(self, url: str) -> InstallJob:
        owner, repo = parse_repo(url)
        full = f"{owner}/{repo}"
        if full.lower() not in {a.lower() for a in self.allowed()}:
            raise InstallError("Hub instaluje tylko gry z Twojej listy (games.github w config.local.yaml).")
        for name, src in load_sources().items():
            if str(src.get("repo", "")).lower() == full.lower() and (games_dir() / name).is_dir():
                raise InstallError("Ta gra jest już zainstalowana - użyj „Aktualizuj” na jej kafelku.")
        job = self._new_job(full, "install")
        self._run(job, lambda j: self._install(j, owner, repo))
        return job

    def _install(self, job: InstallJob, owner: str, repo: str) -> None:
        root = games_dir()
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / f".pobieranie-{job.id}-{int(time.time())}"
        _rmtree(tmp)
        try:
            method, commit = self._fetch(job, owner, repo, tmp)
            job.message = "Sprawdzam, czy to gra dla Huba…"
            game = load_game(tmp)
            if game is None:
                raise InstallError("To repozytorium nie jest grą dla AI Game Hub (brak game.json albo index.html). "
                                   "Autor może dodać plik game.json - opis w GAME_DEV_GUIDE.md.")
            known = self.known_ids()
            if game.id in known:
                raise InstallError(f"Gra „{game.name}” jest już w bibliotece (folder {known[game.id]}).")
            name = _free_name(root, repo)
            tmp.rename(root / name)
            src = load_sources()
            src[name] = {"repo": f"{owner}/{repo}", "url": f"https://github.com/{owner}/{repo}", "method": method,
                         "commit": commit, "installed_at": time.strftime("%Y-%m-%d %H:%M"), "game_id": game.id}
            _save_sources(src)
            job.game_id, job.message = game.id, f"Zainstalowano „{game.name}”."
            log.info("Zainstalowano grę %s z github.com/%s/%s (%s)", game.id, owner, repo, method)
        finally:
            _rmtree(tmp)

    # -- aktualizacja
    def update(self, folder: Path) -> InstallJob:
        src = source_for(folder)
        if not src:
            raise InstallError("Tę grę dodano ręcznie - Hub nie wie, skąd ją zaktualizować.")
        job = self._new_job(src["repo"], "update")
        self._run(job, lambda j: self._update(j, folder, src))
        return job

    def _update(self, job: InstallJob, folder: Path, src: dict) -> None:
        owner, repo = src["repo"].split("/", 1)
        git = find_git()
        if (folder / ".git").is_dir() and git:
            before = _git_head(git, folder)
            job.message = "Sprawdzam nową wersję…"
            _git(git, ["-C", str(folder), "fetch", "--depth", "1", "origin"], job)
            # gra z GitHuba to kopia tylko do odczytu: zawsze bierzemy wersję z serwera
            _git(git, ["-C", str(folder), "reset", "--hard", "FETCH_HEAD"], job)
            after = _git_head(git, folder)
        else:
            tmp = folder.parent / f".pobieranie-{job.id}-{int(time.time())}"
            old = folder.parent / f".stara-{job.id}-{int(time.time())}"
            try:
                before = src.get("commit")
                _method, after = self._fetch(job, owner, repo, tmp, prefer_zip=True)
                if load_game(tmp) is None:
                    raise InstallError("Nowa wersja w repozytorium nie jest już grą dla Huba - zostawiam starą.")
                folder.rename(old)
                tmp.rename(folder)
            finally:
                _rmtree(tmp)
                _rmtree(old)
        g = load_game(folder)
        all_src = load_sources()
        if folder.name in all_src:
            all_src[folder.name].update(commit=after, updated_at=time.strftime("%Y-%m-%d %H:%M"))
            _save_sources(all_src)
        job.game_id = g.id if g else None
        job.message = "Masz już najnowszą wersję." if before and before == after else "Zaktualizowano do najnowszej wersji."

    # -- usuwanie
    def remove(self, folder: Path) -> None:
        if not source_for(folder):
            raise InstallError("Hub usuwa tylko gry, które sam zainstalował z GitHuba.")
        _rmtree(folder)
        if folder.exists():
            raise InstallError("Nie udało się usunąć wszystkich plików (gra jest otwarta?). Zamknij ją i spróbuj ponownie.")
        src = load_sources()
        src.pop(folder.name, None)
        _save_sources(src)
        log.info("Usunięto grę z %s", folder)

    # -- pobieranie
    def _fetch(self, job: InstallJob, owner: str, repo: str, dest: Path, prefer_zip: bool = False) -> tuple[str, Optional[str]]:
        git = find_git()
        if git and not prefer_zip:
            job.message = "Pobieram grę (git)…"
            _git(git, ["-c", "core.symlinks=false", "-c", "protocol.file.allow=never", "clone", "--depth", "1",
                       "--progress", f"https://github.com/{owner}/{repo}.git", str(dest)], job, progress=True)
            return "git", _git_head(git, dest)
        job.message = "Pobieram grę (ZIP)…"
        try:
            return "zip", _download_zip(job, owner, repo, dest)
        except InstallError:
            if git and prefer_zip:   # np. repozytorium stało się prywatne - spróbuj przez git
                _rmtree(dest)
                return self._fetch(job, owner, repo, dest, prefer_zip=False)
            raise


def _free_name(root: Path, repo: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", repo).strip(".-") or "gra"
    name, n = base, 2
    while (root / name).exists():
        name, n = f"{base}-{n}", n + 1
    return name


def _git_env() -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"        # bez pytań w (niewidocznej) konsoli; logowanie przez okno GCM
    env["GCM_INTERACTIVE"] = "always"
    env.pop("GIT_ASKPASS", None)
    return env


def _git(git: str, args: list[str], job: InstallJob, progress: bool = False) -> None:
    p = subprocess.Popen([git, *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=_git_env(),
                         creationflags=_NOWIN)
    tail: list[str] = []
    buf = b""
    assert p.stderr is not None
    while True:
        ch = p.stderr.read(1)
        if not ch:
            break
        if ch in (b"\r", b"\n"):
            line = buf.decode("utf-8", "replace").strip()
            buf = b""
            if not line:
                continue
            tail = (tail + [line])[-6:]
            if progress:
                m = re.search(r"(Receiving objects|Resolving deltas|Updating files):\s+(\d+)%", line)
                if m:
                    stage = {"Receiving objects": "Pobieram pliki gry…", "Resolving deltas": "Składam pliki…",
                             "Updating files": "Zapisuję pliki gry…"}[m.group(1)]
                    weight = {"Receiving objects": (0, 85), "Resolving deltas": (85, 8), "Updating files": (93, 7)}[m.group(1)]
                    job.message, job.percent = stage, round(weight[0] + weight[1] * int(m.group(2)) / 100, 1)
        else:
            buf += ch
    rc = p.wait()
    if rc != 0:
        text = " ".join(tail).lower()
        log.warning("git %s: kod %s: %s", args[0] if args[0] != "-c" else "clone", rc, " | ".join(tail))
        if "not found" in text or "authentication" in text or "could not read username" in text or "403" in text:
            raise InstallError("Nie mam dostępu do tego repozytorium. Jeśli jest prywatne, zaloguj się do GitHuba "
                               "w okienku, które otworzy Git (konto musi mieć dostęp), i spróbuj ponownie.")
        if "could not resolve host" in text or "unable to access" in text:
            raise InstallError("Brak połączenia z GitHubem. Sprawdź internet i spróbuj ponownie.")
        raise InstallError(f"Git nie pobrał gry ({tail[-1][:200] if tail else f'kod {rc}'}).")


def _git_head(git: str, folder: Path) -> Optional[str]:
    try:
        r = subprocess.run([git, "-C", str(folder), "rev-parse", "HEAD"], capture_output=True, text=True,
                           timeout=20, creationflags=_NOWIN)
        return r.stdout.strip() or None
    except Exception:
        return None


def _download_zip(job: InstallJob, owner: str, repo: str, dest: Path) -> Optional[str]:
    url = f"https://codeload.github.com/{owner}/{repo}/zip/HEAD"
    data = io.BytesIO()
    with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(30.0, read=120.0)) as r:
        if r.status_code == 404:
            raise InstallError("Nie ma takiego publicznego repozytorium. Prywatne gry Hub pobiera przez Git - "
                               "zainstaluj Git (przycisk niżej) i spróbuj ponownie.")
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        for chunk in r.iter_bytes(1 << 16):
            data.write(chunk)
            if data.tell() > MAX_ZIP_BYTES:
                raise InstallError("Gra jest za duża (ponad 2 GB).")
            if total:
                job.percent = round(90 * data.tell() / total, 1)
            job.message = f"Pobieram grę… {data.tell() / 1e6:.0f} MB"
    job.message = "Rozpakowuję…"
    dest.mkdir(parents=True)
    dest_res = dest.resolve()
    with zipfile.ZipFile(data) as z:
        names = z.namelist()
        prefix = names[0].split("/", 1)[0] + "/" if names else ""   # codeload: wszystko w folderze repo-sha/
        sha = prefix.rstrip("/").rsplit("-", 1)[-1] if prefix else None
        for info in z.infolist():
            rel = info.filename[len(prefix):] if info.filename.startswith(prefix) else info.filename
            if not rel or rel.endswith("/"):
                continue
            target = (dest / rel).resolve()
            if not str(target).startswith(str(dest_res) + os.sep):
                continue   # ścieżka wychodząca poza folder gry
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue   # dowiązanie symboliczne
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as s, open(target, "wb") as f:
                shutil.copyfileobj(s, f)
    return sha if sha and re.fullmatch(r"[0-9a-f]{7,40}", sha) else None


# ---------------------------------------------------------------- sprawdzanie aktualizacji
def remote_head(repo: str) -> Optional[str]:
    """Najnowszy commit gałęzi domyślnej „autor/repo” na GitHubie albo None (brak sieci, brak dostępu).
    Bez pobierania gry: `git ls-remote` (działa też dla prywatnych, gdy Git ma zapamiętane logowanie), a bez Gita
    publiczne API GitHuba. W tle nigdy nie otwiera okna logowania - wtedy po prostu nie wiemy."""
    git = find_git()
    if git:
        env = _git_env()
        env["GCM_INTERACTIVE"] = "never"
        try:
            r = subprocess.run([git, "ls-remote", f"https://github.com/{repo}.git", "HEAD"], capture_output=True,
                               text=True, timeout=30, env=env, creationflags=_NOWIN)
            sha = (r.stdout.split() or [""])[0]
            if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
                return sha
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        r = httpx.get(f"https://api.github.com/repos/{repo}/commits/HEAD", timeout=15,
                      headers={"Accept": "application/vnd.github.sha", "User-Agent": "ai-game-hub"})
        sha = r.text.strip()
        return sha if r.status_code == 200 and re.fullmatch(r"[0-9a-f]{40}", sha) else None
    except httpx.HTTPError:
        return None


def is_newer(local: Optional[str], remote: Optional[str]) -> bool:
    """Czy na GitHubie jest inna (nowsza) wersja. Bez którejś z wartości nie wiemy, więc nie.
    ZIP z codeload potrafi dać skrócony sha, dlatego porównujemy prefiksy."""
    if not local or not remote:
        return False
    a, b = local.lower(), remote.lower()
    return not (a.startswith(b) or b.startswith(a))


class UpdateChecker:
    """Pamięta najnowsze wersje gier zainstalowanych przez Hub: { folder: {"remote": sha, "checked_at": czas} }."""
    INTERVAL = 30 * 60   # git ls-remote to jedno lekkie zapytanie na grę, bez limitu API GitHuba
    FRESH = 5 * 60       # powrót do okna Huba sprawdza ponownie, jeśli ostatnie sprawdzenie jest starsze

    def __init__(self, head: Callable[[str], Optional[str]] = remote_head) -> None:
        self.head = head
        self.remote: dict[str, dict] = {}
        self.checking = False
        self.last = 0.0
        self._lock = threading.Lock()

    def check_all(self) -> int:
        """Sprawdza wszystkie zainstalowane gry; zwraca, ile ma aktualizację."""
        with self._lock:
            self.checking = True
            try:
                for name, src in load_sources().items():
                    if not (games_dir() / name).is_dir() or not src.get("repo"):
                        continue
                    sha = self.head(str(src["repo"]))
                    if sha:   # błąd sieci nie kasuje tego, co już wiemy
                        self.remote[name] = {"remote": sha, "checked_at": time.time()}
                self.last = time.time()
            finally:
                self.checking = False
        return sum(1 for n, s in load_sources().items() if self.status(n, s)["update"])

    def status(self, name: str, src: dict) -> dict:
        r = self.remote.get(name) or {}
        return {"update": is_newer(src.get("commit"), r.get("remote")), "checked_at": r.get("checked_at")}


def _friendly(e: Exception) -> str:
    t = str(e) or type(e).__name__
    low = t.lower()
    if "connect" in low or "getaddrinfo" in low or "timed out" in low:
        return "Brak połączenia z GitHubem. Sprawdź internet i spróbuj ponownie."
    if "no space" in low:
        return "Za mało miejsca na dysku."
    return t[:300]


def install_git(job_cb: Callable[[str], None]) -> None:
    winget = shutil.which("winget")
    if not winget:
        raise InstallError("Brak winget - pobierz Git ze strony git-scm.com.")
    r = subprocess.run([winget, "install", "-e", "--id", "Git.Git", "--silent",
                        "--accept-package-agreements", "--accept-source-agreements"],
                       capture_output=True, text=True, timeout=1800, creationflags=_NOWIN)
    if r.returncode != 0:
        tail = (r.stdout or r.stderr or "").strip().splitlines()[-1:] or [""]
        raise InstallError(f"Instalacja Gita nie powiodła się ({tail[0][:160]}).")
    job_cb("Git zainstalowany.")
