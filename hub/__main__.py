"""CLI ai-game-hub.

  ai-game-hub                      okno aplikacji z biblioteką gier (exe); z Pythona: --gui
  ai-game-hub --cli                serwer w konsoli z logami (dla twórców)
  ai-game-hub --headless           bez okna konsoli (autostart / Harmonogram zadań)
  ai-game-hub --tunnel             dodatkowo Cloudflare Quick Tunnel
  ai-game-hub models scan [--deep] [--save]
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys


def _setup_logging(level: str, headless: bool) -> None:
    from .config import home_dir

    log_dir = home_dir() / "logs"
    log_dir.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(log_dir / "hub.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")]
    if not headless and sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    from .pairing import RedactKeysFilter

    for h in handlers:   # kod parowania z linków (?api_key=) nie trafia do logów
        h.addFilter(RedactKeysFilter())
    logging.basicConfig(level=level.upper(), format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%H:%M:%S", handlers=handlers, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _hide_console() -> None:
    if sys.platform == "win32":
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)


def cmd_models(args: argparse.Namespace) -> int:
    from .config import config_path, load_settings, save_model_paths
    from .discovery import discover, discovered_config_paths

    settings = load_settings()
    print("Szukam modeli (tylko odczyt, nic nie jest kopiowane)..." + (" [skan dysków]" if args.deep else ""))
    from .discovery import hf_cache_roots

    print("Cache Hugging Face: " + (", ".join(str(r) for r in hf_cache_roots()) or "(brak)"))
    res = discover(settings, deep=args.deep)
    missing = 0
    for k, v in res.items():
        mark = "OK  " if v.ok else "BRAK"
        print(f"\n[{mark}] {v.label}")
        if v.ok:
            print(f"       {v.path}")
            print(f"       źródło: {v.source}, {v.size_mb} MB")
            if v.details.get("voices"):
                print(f"       głosy: {', '.join(v.details['voices'])}")
        elif k not in ("parakeet", "whisper", "piper", "llm_gguf", "llama_server"):  # STT: jeden z dwóch; Piper to zapas; LLM niżej
            missing += 1
    if not (res["parakeet"].ok or res["whisper"].ok):
        print("\n! Brak jakiegokolwiek modelu STT (Whisper albo Parakeet).")
        missing += 1
        if v.error:
            print(f"       ! {v.error}")
    llama_ok = settings.llm.backend == "llamacpp" and res["llm_gguf"].ok and res["llama_server"].ok
    if settings.llm.backend == "llamacpp":
        print(f"\n[{'OK  ' if llama_ok else 'BRAK'}] Model główny (llama-server): {settings.llm.gguf_alias}"
              + ("" if llama_ok else " - Hub użyje modelu zapasowego z Ollamy"))
    try:
        import httpx

        r = httpx.get(settings.llm.ollama_url + "/api/tags", timeout=3)
        names = [m["name"] for m in r.json().get("models", [])]
        ok = settings.llm.model in names
        role = "zapasowy" if settings.llm.backend == "llamacpp" else "główny"
        print(f"\n[{'OK  ' if ok else 'BRAK'}] Ollama LLM ({role}): {settings.llm.model}")
        print(f"       dostępne: {', '.join(names)}")
        if not ok and not llama_ok:
            missing += 1
    except Exception as e:
        print(f"\n[{'INFO' if llama_ok else 'BRAK'}] Ollama nie odpowiada pod {settings.llm.ollama_url} ({e})")
        if not llama_ok:
            missing += 1
    if args.save:
        print(f"\nZapisano ścieżki do {save_model_paths(discovered_config_paths(res))}")
    return 1 if missing else 0


def _pause_if_console(headless: bool) -> None:
    """Exe uruchomione dwuklikiem: nie zamykaj okna, zanim użytkownik przeczyta komunikat."""
    if getattr(sys, "frozen", False) and not headless and sys.stdin is not None:
        try:
            input("\nNaciśnij Enter, aby zamknąć to okno...")
        except (EOFError, KeyboardInterrupt):
            pass


def apply_cli_overrides(settings, args: argparse.Namespace) -> None:
    if getattr(args, "port", None):
        settings.server.port = args.port
    if getattr(args, "phone_port", None):
        settings.server.phone_port = args.phone_port
    if getattr(args, "host", None):
        settings.server.host = args.host
    if getattr(args, "tls", False):
        settings.server.tls = True
    if getattr(args, "lan", False):
        settings.server.phones = True
    if getattr(args, "no_phones", False):
        settings.server.phones = False


def existing_hub(port: int) -> bool:
    """Czy na porcie działa już ai-game-hub (a nie inny program)."""
    try:
        import httpx

        for scheme in ("http", "https"):
            try:
                return httpx.get(f"{scheme}://127.0.0.1:{port}/health", timeout=2, verify=False).json().get("engines") is not None
            except Exception:
                continue
    except Exception:
        pass
    return False


def cmd_serve(args: argparse.Namespace) -> int:
    from .config import load_settings
    from .pairing import apply_pairing
    from .server import HubServers, port_busy

    settings = load_settings()
    apply_cli_overrides(settings, args)
    if args.headless:
        _hide_console()
    _setup_logging(settings.server.log_level, args.headless)
    log = logging.getLogger("hub")
    apply_pairing(settings)
    ollama_proc = None
    if getattr(args, "auto_ollama", False):
        from .ollama_proc import start_ollama
        ok, ollama_proc, omsg = start_ollama(settings.llm.ollama_url)
        log.info("Ollama auto-start: %s", omsg)
    port = settings.server.port
    if port_busy(port, settings.server.host):
        if existing_hub(port):
            msg = f"Hub już działa na porcie {port} (drugi raz nie trzeba go uruchamiać): http://127.0.0.1:{port}/"
        else:
            msg = (f"Port {port} jest zajęty przez inny program. Zamknij go albo uruchom Huba na innym porcie:\n"
                   f"  ai-game-hub.exe --port 8010   (albo ustaw server.port w config.local.yaml)")
        log.error(msg)
        _pause_if_console(args.headless)
        return 2
    servers = HubServers(settings, tunnel=args.tunnel)
    try:
        servers.run()
    finally:
        if ollama_proc is not None:
            from .ollama_proc import stop_ollama
            stop_ollama(ollama_proc)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="ai-game-hub", description="Lokalny serwer AI dla gier")
    p.add_argument("--gui", action="store_true", help="okno aplikacji z biblioteką gier (domyślne w exe)")
    p.add_argument("--cli", action="store_true", help="serwer w konsoli, bez okna aplikacji")
    p.add_argument("--auto-ollama", action="store_true", help="uruchom Ollamę automatycznie przed startem Huba")
    p.add_argument("--headless", action="store_true", help="bez okna konsoli, logi do logs/hub.log")
    p.add_argument("--tunnel", action="store_true", help="uruchom Cloudflare Quick Tunnel")
    p.add_argument("--tls", action="store_true", help="włącz lokalne auto-HTTPS (certyfikat dla Wi-Fi/LAN)")
    p.add_argument("--lan", action="store_true", help="włącz telefony w Wi-Fi (HTTPS na server.phone_port), gdy config ma je wyłączone")
    p.add_argument("--no-phones", action="store_true", help="bez nasłuchu dla telefonów (tylko ten komputer)")
    p.add_argument("--port", type=int, help="port dla tego komputera (domyślnie 8000)")
    p.add_argument("--phone-port", type=int, help="port HTTPS dla telefonów (domyślnie 8001)")
    p.add_argument("--host")
    p.add_argument("--after-update", action="store_true", help=argparse.SUPPRESS)   # uruchomienie przez instalator po samoaktualizacji
    sub = p.add_subparsers(dest="cmd")
    m = sub.add_parser("models", help="wykrywanie modeli")
    m.add_argument("action", choices=["scan"])
    m.add_argument("--deep", action="store_true", help="przeszukaj całe dyski (wolne)")
    m.add_argument("--save", action="store_true", help="zapisz wykryte ścieżki w config.yaml")
    args = p.parse_args(argv)
    try:
        if args.cmd == "models":
            rc = cmd_models(args)
            _pause_if_console(False)
            return rc
        has_cli_flags = any([args.cli, args.headless, args.tunnel, args.tls, args.host is not None, args.auto_ollama])
        if args.gui or (getattr(sys, "frozen", False) and not has_cli_flags):
            if getattr(sys, "frozen", False):
                _hide_console()
            from .desktop import run_desktop
            return run_desktop(args, _setup_logging)
        return cmd_serve(args)
    except Exception:
        logging.getLogger("hub").exception("Hub zatrzymał się z błędem (szczegóły też w logs/hub.log)")
        _pause_if_console(args.headless)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
