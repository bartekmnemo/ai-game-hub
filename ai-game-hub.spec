# PyInstaller spec - ai-game-hub (onedir: szybki start, bez rozpakowywania do %TEMP%)
# Budowanie: build_exe.bat
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas, binaries, hiddenimports = [], [], []
for pkg in ("onnx_asr", "supertonic", "av", "onnxruntime", "uvicorn", "websockets",
            "faster_whisper", "ctranslate2", "tokenizers", "cryptography"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += collect_submodules("hub")
hiddenimports += ["aiosqlite", "pynvml", "multipart", "python_multipart", "yaml", "psutil", "segno"]
datas += [("hub/static", "hub/static")]

a = Analysis(
    ["hub_entry.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["piper_tts", "piper", "torch", "torchaudio", "tensorflow", "matplotlib", "PyQt5", "PyQt6", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ai-game-hub",
    console=True,           # --headless ukrywa okno w czasie działania
    icon=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ai-game-hub")
