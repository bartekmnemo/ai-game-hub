"""Auto-wykrywanie lokalnych modeli. Wyłącznie odczyt: niczego nie kopiuje, nie pobiera i nie zmienia."""
from __future__ import annotations

import glob
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from .config import Settings, base_dir, home_dir

SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", "$recycle.bin", "windows", "program files",
    "program files (x86)", "programdata", "system volume information", "appdata",
}


@dataclass
class ModelInfo:
    key: str
    label: str
    path: Optional[str] = None
    ok: bool = False
    source: str = ""
    size_mb: float = 0.0
    details: dict = field(default_factory=dict)
    error: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


# ---------- walidatory ----------

def _size_mb(files: Iterable[Path]) -> float:
    return round(sum(f.stat().st_size for f in files if f.exists()) / 1_048_576, 1)


def check_parakeet(d: Path) -> Optional[dict]:
    enc, dec, vocab = d / "encoder-model.int8.onnx", d / "decoder_joint-model.int8.onnx", d / "vocab.txt"
    if enc.exists() and dec.exists() and vocab.exists() and enc.stat().st_size > 100 * 1_048_576:
        return {"size_mb": _size_mb([enc, dec, vocab])}
    return None


def check_whisper(d: Path) -> Optional[dict]:
    f = d / "model.bin"
    if f.exists() and (d / "config.json").exists() and (d / "tokenizer.json").exists() and f.stat().st_size > 100 * 1_048_576:
        return {"size_mb": _size_mb([f])}
    return None


def check_silero(d: Path) -> Optional[dict]:
    f = d / "silero_vad.onnx"
    if f.exists() and f.stat().st_size > 100_000:
        return {"size_mb": _size_mb([f])}
    return None


SUPERTONIC_ONNX = ("duration_predictor.onnx", "text_encoder.onnx", "vector_estimator.onnx", "vocoder.onnx")


def check_supertonic(d: Path) -> Optional[dict]:
    onnx = d / "onnx"
    styles = d / "voice_styles"
    if not onnx.is_dir() or not styles.is_dir():
        return None
    files = [onnx / n for n in SUPERTONIC_ONNX]
    if not all(f.exists() for f in files):
        return None
    voices = sorted(p.stem for p in styles.glob("*.json"))
    if not voices:
        return None
    return {"size_mb": _size_mb(list(onnx.glob("*.onnx"))), "voices": voices}


def check_piper(d: Path) -> Optional[dict]:
    voices = []
    files = []
    for f in sorted(d.glob("*.onnx")):
        cfg = Path(str(f) + ".json")
        if cfg.exists() and f.stat().st_size > 1_048_576:
            voices.append(f.stem)
            files.append(f)
    if not voices:
        return None
    return {"size_mb": _size_mb(files), "voices": voices}


LLM_GGUF_PATTERN = "Muse-Glimmer-1.5-30B*.gguf"   # nadpisywane z settings.llm.gguf_pattern w _discover


def find_gguf(d: Path, pattern: str = LLM_GGUF_PATTERN) -> Optional[Path]:
    """Plik modelu w folderze (bez projektorów mmproj-*, bez części podzielonych innych niż pierwsza)."""
    files = [f for f in d.glob(pattern) if not f.name.lower().startswith("mmproj")
             and not re.search(r"-(?!0*1-of-)\d+-of-\d+\.gguf$", f.name) and f.stat().st_size > 1024 * 1_048_576]
    return sorted(files)[0] if files else None


def check_llm_gguf(d: Path) -> Optional[dict]:
    f = find_gguf(d, LLM_GGUF_PATTERN)
    if f is None:
        return None
    return {"size_mb": _size_mb([f]), "file": f.name}


def check_llama_server(d: Path) -> Optional[dict]:
    exe = d / ("llama-server.exe" if os.name == "nt" else "llama-server")
    if not exe.exists():
        return None
    return {"size_mb": 0.0, "cuda": any(d.glob("ggml-cuda*")), "exe": exe.name}


# ---------- kandydaci ----------

def _registry_claudra_models_path() -> Optional[Path]:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Claudra\Claudra") as k:
            val, _ = winreg.QueryValueEx(k, "models_path")
            p = Path(str(val).strip())
            return p if p.is_dir() else None
    except Exception:
        return None


def hf_cache_roots() -> list[Path]:
    roots: list[Path] = []
    env = os.environ
    for key in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if env.get(key):
            roots.append(Path(env[key]))
    if env.get("HF_HOME"):
        roots.append(Path(env["HF_HOME"]) / "hub")
    local = env.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Claudra" / "hf" / "hub")
    reg = _registry_claudra_models_path()
    if reg:
        roots.append(reg / "hf" / "hub")
    roots.append(Path.home() / ".cache" / "huggingface" / "hub")
    return _dedupe(r for r in roots if r.is_dir())


def _dedupe(paths: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        k = os.path.normcase(str(p.resolve()) if p.exists() else str(p))
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def _hf_snapshots(repo_glob: str) -> list[Path]:
    out: list[Path] = []
    for root in hf_cache_roots():
        for repo in root.glob(repo_glob):
            snaps = sorted((repo / "snapshots").glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
            out.extend(s for s in snaps if s.is_dir())
    return out


def _sibling_app_roots(settings: Settings) -> list[Path]:
    """Foldery nad Hubem (np. D:\\AI_apps - także gdy exe leży w dist\\ai-game-hub) + dodatkowe z configu."""
    roots = [Path(p) for p in settings.models.extra_search_roots]
    roots += [p for p in base_dir().parents if p.is_dir()]
    return _dedupe(r for r in roots if r.is_dir())


def _glob_under(roots: list[Path], patterns: list[str]) -> list[Path]:
    out: list[Path] = []
    for r in roots:
        for pat in patterns:
            out.extend(Path(p) for p in glob.glob(str(r / pat)))
    return out


def candidates_parakeet(s: Settings) -> list[tuple[Path, str]]:
    c = [(p, "hf-cache") for p in _hf_snapshots("models--*parakeet-tdt-0.6b-v3*")]
    return c


def candidates_whisper(s: Settings) -> list[tuple[Path, str]]:
    # najlepsza dostępna: turbo > large-v3 > large > medium > small (base/tiny są za słabe na polski)
    out: list[tuple[Path, str]] = []
    for pat in ("*faster-whisper-large-v3-turbo*", "*faster-whisper-large-v3", "*faster-whisper-large*",
                "*faster-whisper-medium*", "*faster-whisper-small*"):
        out += [(p, "hf-cache") for p in _hf_snapshots("models--" + pat) if p not in [o[0] for o in out]]
    return out


def candidates_silero(s: Settings) -> list[tuple[Path, str]]:
    c = [(p, "hf-cache") for p in _hf_snapshots("models--*silero-vad*")]
    sib = _sibling_app_roots(s)
    pats = ["*/.venv/Lib/site-packages/silero_vad/data", "*/venv/Lib/site-packages/silero_vad/data",
            "*/*/.venv/Lib/site-packages/silero_vad/data"]
    c += [(p, "python-package") for p in _glob_under(sib, pats)]
    return c


def candidates_supertonic(s: Settings) -> list[tuple[Path, str]]:
    c: list[tuple[Path, str]] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        c.append((Path(local) / "Claudra" / "models" / "supertonic3", "claudra-models"))
    reg = _registry_claudra_models_path()
    if reg:
        c.append((reg / "models" / "supertonic3", "claudra-models"))
    c += [(p, "hf-cache") for p in _hf_snapshots("models--Supertone--supertonic*")]
    home = Path.home()
    c += [(Path(p), "user-cache") for p in glob.glob(str(home / ".cache" / "supertonic*"))]
    c += [(p, "sibling-app") for p in _glob_under(_sibling_app_roots(s), ["*/data/models/supertonic*", "*/models/supertonic*"])]
    return c


def candidates_piper(s: Settings) -> list[tuple[Path, str]]:
    sib = _sibling_app_roots(s)
    pats = ["*/data/users/*/piper_models", "*/data/piper_models", "*/piper_models", "*/models/piper*"]
    c = [(p, "sibling-app") for p in _glob_under(sib, pats)]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        c += [(Path(p), "localappdata") for p in glob.glob(str(Path(local) / "*" / "piper*"))]
    return c


def candidates_llm_gguf(s: Settings) -> list[tuple[Path, str]]:
    sib = _sibling_app_roots(s)
    pats = ["*/models", "*/*/models", "*_Models", "*/gguf", "*/*/gguf"]
    c = [(p, "sibling-app") for p in _glob_under(sib, pats) if p.is_dir()]
    c += [(p, "hf-cache") for p in _hf_snapshots("models--*Muse-Glimmer*")]
    lm = Path.home() / ".lmstudio" / "models"
    if lm.is_dir():
        c += [(Path(p).parent, "lmstudio") for p in glob.glob(str(lm / "*" / "*" / "*.gguf"))]
    return c


def candidates_llama_server(s: Settings) -> list[tuple[Path, str]]:
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    found = [Path(p).parent for p in _glob_under(_sibling_app_roots(s), [f"*llama*/{exe}", f"*llama*/bin/{exe}",
                                                                          f"*llama*/build/bin/Release/{exe}",
                                                                          f"*/*llama*/{exe}"])]   # np. D:\\AI_apps\\llama-cpp-cuda z D:\\Program Files
    tools = home_dir() / "tools"   # llama.cpp pobrany kreatorem modeli
    if tools.is_dir():
        found += [p.parent for p in tools.glob(f"llama.cpp-*/{exe}")]
    # najnowsza kompilacja wygrywa (Muse 1.5 wymaga świeżego llama.cpp), z CUDA przed CPU
    found.sort(key=lambda d: (any(d.glob("ggml-cuda*")), (d / exe).stat().st_mtime), reverse=True)
    return [(d, "sibling-app") for d in found]


SPECS: dict[str, tuple[str, str, Callable[[Path], Optional[dict]], Callable[[Settings], list[tuple[Path, str]]], str]] = {
    # key: (label, config_field, validator, candidates, deep-scan marker file)
    "parakeet": ("Parakeet TDT 0.6B v3 (STT na CPU, opcjonalny)", "parakeet_dir", check_parakeet, candidates_parakeet, "encoder-model.int8.onnx"),
    "silero_vad": ("Silero VAD (CPU)", "silero_vad_dir", check_silero, candidates_silero, "silero_vad.onnx"),
    "supertonic": ("Supertonic 3 (TTS, CPU ONNX)", "supertonic_dir", check_supertonic, candidates_supertonic, "vector_estimator.onnx"),
    "piper": ("Piper (TTS fallback, CPU)", "piper_dir", check_piper, candidates_piper, "*.onnx.json"),
    "whisper": ("Whisper / faster-whisper (STT)", "whisper_dir", check_whisper, candidates_whisper, "model.bin"),
    "llm_gguf": ("Model językowy GGUF (Muse Glimmer 1.5 30B)", "llm_gguf_dir", check_llm_gguf, candidates_llm_gguf, "*.gguf"),
    "llama_server": ("llama.cpp (llama-server, CUDA)", "llama_server_dir", check_llama_server, candidates_llama_server,
                     "llama-server.exe" if os.name == "nt" else "llama-server"),
}


def _deep_scan(marker: str, roots: list[Path], max_depth: int = 7) -> list[Path]:
    """Przeszukuje dyski w poszukiwaniu pliku-znacznika. Wolne - tylko na żądanie (--deep)."""
    hits: list[Path] = []
    for root in roots:
        root_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).parts) - root_depth
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and depth < max_depth]
            if marker.startswith("*"):
                if any(f.endswith(marker[1:]) for f in filenames):
                    hits.append(Path(dirpath))
            elif marker in filenames:
                p = Path(dirpath)
                hits.append(p.parent if p.name == "onnx" else p)
    return hits


def _deep_scan_many(markers: dict[str, str], roots: list[Path], max_depth: int = 7) -> dict[str, list[Path]]:
    """Jedno przejście po dyskach dla wielu znaczników naraz (zamiast osobnego skanu dla każdego modelu)."""
    hits: dict[str, list[Path]] = {k: [] for k in markers}
    for root in roots:
        root_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).parts) - root_depth
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and depth < max_depth]
            if not filenames:
                continue
            names = set(filenames)
            for key, marker in markers.items():
                if marker.startswith("*"):
                    if any(f.endswith(marker[1:]) for f in filenames):
                        hits[key].append(Path(dirpath))
                elif marker in names:
                    p = Path(dirpath)
                    hits[key].append(p.parent if p.name == "onnx" else p)
    return hits


def default_deep_roots() -> list[Path]:
    roots = [Path.home()]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local))
    for letter in "CDEFGH":
        d = Path(f"{letter}:\\")
        if d.exists():
            roots.append(d)
    return roots


def discover(settings: Settings, deep: bool = False) -> dict[str, ModelInfo]:
    results = _discover(settings)
    if deep:
        missing = {k: SPECS[k][4] for k, v in results.items() if not v.ok}
        if missing:
            found = _deep_scan_many(missing, default_deep_roots())
            for key, paths in found.items():
                check = SPECS[key][2]
                best = None
                for path in paths:
                    try:
                        det = check(path)
                    except OSError:
                        det = None
                    if det and (best is None or (key == "piper" and len(det.get("voices", [])) > len(best[1].get("voices", [])))):
                        best = (path, det)
                        if key != "piper":
                            break
                if best:
                    info = results[key]
                    info.path, info.ok, info.source, info.error = str(best[0]), True, "deep-scan", None
                    info.size_mb = best[1].pop("size_mb", 0.0)
                    info.details = best[1]
    return results


def _discover(settings: Settings) -> dict[str, ModelInfo]:
    global LLM_GGUF_PATTERN
    LLM_GGUF_PATTERN = settings.llm.gguf_pattern or LLM_GGUF_PATTERN
    results: dict[str, ModelInfo] = {}
    for key, (label, field_name, check, cands, marker) in SPECS.items():
        info = ModelInfo(key=key, label=label)
        configured = getattr(settings.models, field_name)
        candidates: list[tuple[Path, str]] = []
        if configured:
            candidates.append((Path(configured), "config.yaml"))
        candidates += cands(settings)
        best: Optional[tuple[Path, str, dict]] = None
        for path, source in candidates:
            try:
                det = check(path) if path.is_dir() else None
            except OSError:
                det = None
            if det is None:
                if source == "config.yaml":
                    info.error = f"Ścieżka z config.yaml jest niepoprawna: {path}"
                continue
            # piper: wygrywa folder z największą liczbą głosów; reszta: pierwszy poprawny
            if best is None or (key == "piper" and len(det.get("voices", [])) > len(best[2].get("voices", []))):
                best = (path, source, det)
            if key != "piper" or source == "config.yaml":
                break
        if best:
            path, source, det = best
            info.path, info.ok, info.source = str(path), True, source
            info.size_mb = det.pop("size_mb", 0.0)
            info.details = det
            if source != "config.yaml" and configured:
                info.error = f"Ścieżka z config.yaml nie działa, użyto wykrytej: {path}"
        elif not info.error:
            info.error = "Nie znaleziono. Uruchom 'models scan --deep' albo wpisz ścieżkę w config.yaml."
        results[key] = info
    return results


def discovered_config_paths(results: dict[str, ModelInfo]) -> dict[str, Optional[str]]:
    return {SPECS[k][1]: (v.path if v.ok else None) for k, v in results.items()}
