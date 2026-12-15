"""CLI ai-game-hub.

  ai-game-hub                      uruchom serwer (konsola z logami)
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
    from .config import base_dir

    log_dir = base_dir() / "logs"
    log_dir.mkdir(exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(log_dir / "hub.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")]
    if not headless and sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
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
        elif k not in ("parakeet", "whisper", "piper"):  # STT: wystarczy jeden z dwóch; Piper to zapas
            missing += 1
    if not (res["parakeet"].ok or res["whisper"].ok):
        print("\n! Brak jakiegokolwiek modelu STT (Whisper albo Parakeet).")
        missing += 1
        if v.error:
            print(f"       ! {v.error}")
    try:
        import httpx

        r = httpx.get(settings.llm.ollama_url + "/api/tags", timeout=3)
        names = [m["name"] for m in r.json().get("models", [])]
        ok = settings.llm.model in names
        print(f"\n[{'OK  ' if ok else 'BRAK'}] Ollama LLM: {settings.llm.model}")
        print(f"       dostępne: {', '.join(names)}")
        if not ok:
            missing += 1
    except Exception as e:
        print(f"\n[BRAK] Ollama nie odpowiada pod {settings.llm.ollama_url} ({e})")
        missing += 1
    if args.save:
        print(f"\nZapisano ścieżki do {save_model_paths(discovered_config_paths(res))}")
    return 1 if missing else 0


def _port_busy(host: str, port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.5)
        return sk.connect_ex(("127.0.0.1" if host in ("0.0.0.0", "") else host, port)) == 0


def _pause_if_console(headless: bool) -> None:
    """Exe uruchomione dwuklikiem: nie zamykaj okna, zanim użytkownik przeczyta komunikat."""
    if getattr(sys, "frozen", False) and not headless and sys.stdin is not None:
        try:
            input("\nNaciśnij Enter, aby zamknąć to okno...")
        except (EOFError, KeyboardInterrupt):
            pass


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .app import create_app
    from .config import load_settings
    from .tls import detect_lan_ipv4, resolve_tls_files

    settings = load_settings()
    if args.port:
        settings.server.port = args.port
    if args.host:
        settings.server.host = args.host
    if getattr(args, "tls", False):
        settings.server.tls = True
    if getattr(args, "lan", False):
        settings.server.host = "0.0.0.0"
        settings.server.tls = True
    if args.headless:
        _hide_console()
    _setup_logging(settings.server.log_level, args.headless)
    ollama_proc = None
    if getattr(args, "auto_ollama", False):
        from .ollama_proc import start_ollama
        ok, ollama_proc, omsg = start_ollama(settings.llm.ollama_url)
        logging.getLogger("hub").info("Ollama auto-start: %s", omsg)
    host, port = settings.server.host, settings.server.port
    scheme = "https" if settings.server.tls else "http"
    if _port_busy(host, port):
        try:
            import httpx

            is_hub = httpx.get(f"{scheme}://127.0.0.1:{port}/health", timeout=2, verify=False).json().get("engines") is not None
        except Exception:
            is_hub = False
        if is_hub:
            msg = (f"Hub już działa na porcie {port} (drugi raz nie trzeba go uruchamiać).\n"
                   f"Playground: {scheme}://127.0.0.1:{port}/playground")
            if not args.headless:
                import webbrowser

                webbrowser.open(f"{scheme}://127.0.0.1:{port}/playground")
        else:
            msg = (f"Port {port} jest zajęty przez inny program. Zamknij go albo uruchom Huba na innym porcie:\n"
                   f"  ai-game-hub.exe --port 8010   (albo ustaw server.port w config.local.yaml)")
        logging.getLogger("hub").error(msg)
        _pause_if_console(args.headless)
        return 2
    tls_files = resolve_tls_files(settings)
    if tls_files:
        lan_ip = detect_lan_ipv4()
        logging.getLogger("hub").info(
            "Lokalny HTTPS włączony. Na tym PC: https://127.0.0.1:%d/playground | "
            "W domowym Wi-Fi: https://%s:%d/playground", port, lan_ip, port)
    app = create_app(settings, tunnel=args.tunnel)
    uvicorn_kw = dict(host=settings.server.host, port=settings.server.port,
                      log_level=settings.server.log_level, log_config=None, ws_max_size=32 * 1024 * 1024)
    if tls_files:
        uvicorn_kw["ssl_certfile"] = str(tls_files[0])
        uvicorn_kw["ssl_keyfile"] = str(tls_files[1])
    config = uvicorn.Config(app, **uvicorn_kw)
    server = uvicorn.Server(config)
    app.state.server = server
    try:
        server.run()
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
    p.add_argument("--gui", action="store_true", help="otwórz okienko sterujące (ON/OFF, auto-Ollama, podgląd)")
    p.add_argument("--cli", action="store_true", help="wymuś tryb konsoli bez okienka sterującego")
    p.add_argument("--auto-ollama", action="store_true", help="uruchom Ollamę automatycznie przed startem Huba")
    p.add_argument("--headless", action="store_true", help="bez okna konsoli, logi do logs/hub.log")
    p.add_argument("--tunnel", action="store_true", help="uruchom Cloudflare Quick Tunnel")
    p.add_argument("--tls", action="store_true", help="włącz lokalne auto-HTTPS (certyfikat dla Wi-Fi/LAN)")
    p.add_argument("--lan", action="store_true", help="tryb domowego Wi-Fi: nasłuch na 0.0.0.0 + lokalne auto-HTTPS")
    p.add_argument("--port", type=int)
    p.add_argument("--host")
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
        has_cli_flags = any([args.cli, args.headless, args.tunnel, args.tls, args.lan,
                             args.port is not None, args.host is not None, args.auto_ollama])
        if args.gui or (getattr(sys, "frozen", False) and not has_cli_flags):
            if getattr(sys, "frozen", False):
                _hide_console()
            from .gui import run_gui
            return run_gui()
        return cmd_serve(args)
    except Exception:
        logging.getLogger("hub").exception("Hub zatrzymał się z błędem (szczegóły też w logs/hub.log)")
        _pause_if_console(args.headless)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
