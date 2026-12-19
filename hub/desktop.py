"""Okno aplikacji AI Game Hub (WebView2 przez pywebview).

Uruchomienie aplikacji = działający Hub, zamknięcie okna = zatrzymany Hub (i Ollama, jeśli to on ją uruchomił).
Okno pokazuje bibliotekę gier (/), a każda gra otwiera się we własnym oknie. Ustawienia zmienia się przez
pywebview.api (wyłącznie z okna aplikacji), więc żadna strona z internetu nie może ich zmienić przez 127.0.0.1.
"""
from __future__ import annotations

import logging
import os
import sys
import webbrowser
from typing import Any, Callable, Optional

from .config import home_dir, load_settings, save_local_settings
from .pairing import apply_pairing, rotate_pairing_key
from .tls import detect_lan_ipv4

log = logging.getLogger("hub.desktop")

APP_TITLE = "AI Game Hub"
BG = "#0b0d12"

SPLASH = """<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8"><style>
html,body{height:100%;margin:0;background:#0b0d12;color:#e7eaf1;font:15px/1.5 "Segoe UI Variable","Segoe UI",system-ui,sans-serif}
body{display:grid;place-items:center}
.box{text-align:center}
.logo{width:72px;height:72px;margin:0 auto 18px;border-radius:20px;display:grid;place-items:center;font-size:36px;
background:linear-gradient(135deg,#6d8bff,#8a6dff);box-shadow:0 18px 50px rgba(109,139,255,.35)}
h1{font-size:22px;margin:0 0 6px;font-weight:650}
p{margin:0;color:#8b93a7}
.bar{width:220px;height:4px;margin:22px auto 0;border-radius:4px;background:#242a37;overflow:hidden}
.bar b{display:block;width:40%;height:100%;border-radius:4px;background:linear-gradient(90deg,#6d8bff,#8a6dff);animation:s 1.1s ease-in-out infinite}
@keyframes s{0%{transform:translateX(-110%)}100%{transform:translateX(260%)}}
</style></head><body><div class="box"><div class="logo">🎮</div><h1>AI Game Hub</h1><p id="msg">__MSG__</p>
<div class="bar"><b></b></div></div></body></html>"""

ERROR_PAGE = """<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8"><style>
html,body{height:100%;margin:0;background:#0b0d12;color:#e7eaf1;font:15px/1.6 "Segoe UI Variable","Segoe UI",system-ui,sans-serif}
body{display:grid;place-items:center;padding:24px;box-sizing:border-box}
.box{max-width:560px;border:1px solid #3b2a2a;background:#151922;border-radius:16px;padding:26px 28px}
h1{font-size:19px;margin:0 0 10px;color:#fca5a5}p{margin:0 0 8px;color:#c4cad6}code{color:#93c5fd}
</style></head><body><div class="box"><h1>__TITLE__</h1>__BODY__</div></body></html>"""


def _html_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _allow_microphone_for_local_pages(port: int) -> None:
    """WebView2 pyta o mikrofon przy każdej grze; strony Huba na tym PC dostają zgodę od razu."""
    try:
        from webview.platforms import edgechromium
    except Exception:
        return
    original = edgechromium.EdgeChrome.on_webview_ready
    if getattr(original, "_hub_patched", False):
        return
    allowed = (f"http://127.0.0.1:{port}/", f"http://localhost:{port}/")

    def on_ready(self, sender, args):
        original(self, sender, args)
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState

            def on_permission(_s, e):
                if str(e.Uri).startswith(allowed) and e.PermissionKind == CoreWebView2PermissionKind.Microphone:
                    e.State = CoreWebView2PermissionState.Allow

            sender.CoreWebView2.PermissionRequested += on_permission
        except Exception:
            log.debug("Mikrofon: nie udało się podpiąć automatycznej zgody", exc_info=True)

    on_ready._hub_patched = True  # type: ignore[attr-defined]
    edgechromium.EdgeChrome.on_webview_ready = on_ready


class Api:
    """Funkcje dostępne dla biblioteki gier jako window.pywebview.api.* (tylko w oknie aplikacji).

    Atrybuty z podkreśleniem nie są widoczne dla strony.
    """

    def __init__(self, desktop: "Desktop") -> None:
        self._d = desktop

    def app_info(self) -> dict:
        d = self._d
        st = d.hub_state()
        return {
            "managed": d.servers is not None,       # False = okno podpięte do Huba uruchomionego osobno
            "phones_enabled": d.settings.server.phones,
            "phones_active": bool(st and st.phones_active),
            "phones_error": st.phones_error if st else None,
            "phone_port": d.settings.server.phone_port,
            "lan_ip": detect_lan_ipv4(),
            "custom_key": d.custom_key,
        }

    def set_phones(self, enabled: bool) -> dict:
        d = self._d
        if d.servers is None:
            return self.app_info()
        enabled = bool(enabled)
        save_local_settings({"server": {"phones": enabled}})
        d.servers.set_phones(enabled)
        return self.app_info()

    def new_pairing_code(self) -> dict:
        d = self._d
        if d.servers is None or d.custom_key:
            return {"ok": False, **self.app_info()}
        rotate_pairing_key(d.settings)
        return {"ok": True, **self.app_info()}

    def open_game(self, game_id: str, title: str = "") -> bool:
        d = self._d
        g = None
        st = d.hub_state()
        if st is not None and st.games is not None:
            g = st.games.get(str(game_id))
        if g is None:
            return False
        import webview

        w = webview.create_window(f"{g.name} · {APP_TITLE}", url=f"{d.base_url}/games/{g.id}/", width=1360, height=860,
                                  min_size=(800, 560), background_color=BG, text_select=True)
        d.game_windows.append(w)
        w.events.closed += lambda: d.game_windows.remove(w) if w in d.game_windows else None
        return True

    def open_page(self, path: str) -> bool:
        """Strony dla twórców (Playground, /docs) w zwykłej przeglądarce."""
        if path not in ("/playground", "/docs"):
            return False
        webbrowser.open(self._d.base_url + path)
        return True

    def fix_firewall(self) -> dict:
        """Dodaje regułę zapory dla telefonów (okienko zgody administratora - UAC)."""
        from .netcheck import fix_firewall
        ok, message = fix_firewall(self._d.settings.server.phone_port)
        return {"ok": ok, "message": message}

    def open_folder(self, kind: str) -> bool:
        folders = {"logs": home_dir() / "logs", "config": home_dir(), "data": home_dir() / "data",
                   "games": home_dir() / "games"}
        p = folders.get(kind)
        if p is None:
            return False
        p.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(p))  # noqa: S606 - folder aplikacji, bez danych od użytkownika
        else:
            webbrowser.open(p.as_uri())
        return True


class Desktop:
    def __init__(self, args: Any) -> None:
        from .__main__ import apply_cli_overrides

        self.args = args
        self.settings = load_settings()
        apply_cli_overrides(self.settings, args)
        self.custom_key = bool(self.settings.security.api_key)   # własny klucz w configu zamiast kodu parowania
        self.base_url = f"{'https' if self.settings.server.tls else 'http'}://127.0.0.1:{self.settings.server.port}"
        self.servers = None
        self.ollama_proc = None
        self.window = None
        self.game_windows: list = []
        self.api: Optional[Api] = None
        self._closing = False
        self._booted = False

    def hub_state(self):
        if self.servers is None:
            return None
        return getattr(self.servers.app.state, "hub", None)

    # ---------------- start w tle (okno już widać)
    def _show_error(self, title: str, body_html: str) -> None:
        if self.window is not None:
            self.window.load_html(ERROR_PAGE.replace("__TITLE__", _html_escape(title)).replace("__BODY__", body_html))

    def _set_splash(self, text: str) -> None:
        if self.window is not None:
            self.window.load_html(SPLASH.replace("__MSG__", _html_escape(text)))

    def boot(self) -> None:
        from .__main__ import existing_hub
        from .ollama_proc import start_ollama
        from .server import HubServers, port_busy

        self._booted = True
        log.info("Okno gotowe - uruchamiam Huba")
        port = self.settings.server.port
        try:
            if port_busy(port, self.settings.server.host):
                if existing_hub(port):
                    # Hub uruchomiony osobno (np. z konsoli): okno tylko go pokazuje i niczego nie zatrzymuje.
                    log.info("Hub już działa na porcie %d - okno podłącza się do niego", port)
                    self.window.load_url(self.base_url + "/")
                    return
                self._show_error(
                    "Port jest zajęty",
                    f"<p>Port <code>{port}</code> zajmuje inny program, więc AI Game Hub nie może wystartować.</p>"
                    "<p>Zamknij ten program albo ustaw inny port w <code>config.local.yaml</code> "
                    "(<code>server.port</code>) i uruchom aplikację ponownie.</p>")
                return
            self._set_splash("Uruchamiam silnik AI…")
            ok, self.ollama_proc, msg = start_ollama(self.settings.llm.ollama_url)
            log.info("Ollama: %s", msg)
            if self._closing:
                return
            self._set_splash("Ładuję modele mowy i głosu…")
            apply_pairing(self.settings)
            self.servers = HubServers(self.settings)
            self.servers.start_in_thread()
            self.servers.ready.wait(60)
            if self._closing:
                return
            if not (self.servers.main and self.servers.main.started):
                self._show_error("Nie udało się uruchomić Huba",
                                 "<p>Szczegóły są w pliku <code>logs\\hub.log</code> w folderze aplikacji.</p>")
                return
            _allow_microphone_for_local_pages(port)
            st = self.hub_state()
            if st is not None:
                st.quit = self.close_for_update   # samoaktualizacja zamyka okno (i Huba), a instalator uruchomi nową wersję
            self.window.load_url(self.base_url + "/")
        except Exception as e:
            log.exception("Start aplikacji nie powiódł się")
            self._show_error("Nie udało się uruchomić Huba",
                             f"<p>{_html_escape(str(e) or type(e).__name__)}</p>"
                             "<p>Szczegóły są w pliku <code>logs\\hub.log</code> w folderze aplikacji.</p>")

    # ---------------- zamykanie
    def close_for_update(self) -> None:
        log.info("Zamykam okno - instalator aktualizacji przejmuje pracę")
        try:
            if self.window is not None:
                self.window.destroy()   # webview.start() wraca, a run() zatrzymuje serwery i Ollamę
        except Exception:
            log.exception("Nie udało się zamknąć okna przed aktualizacją")
            if self.servers is not None:
                self.servers.stop(timeout=5)

    def on_main_closed(self) -> None:
        self._closing = True
        for w in list(self.game_windows):
            try:
                w.destroy()
            except Exception:
                pass

    def shutdown(self) -> None:
        if self.servers is not None:
            log.info("Zamykam Huba…")
            self.servers.stop(timeout=10)
        if self.ollama_proc is not None:
            from .ollama_proc import stop_ollama

            stop_ollama(self.ollama_proc)

    # ---------------- okno
    def run(self) -> int:
        import threading

        import webview

        from .version import __version__

        log.info("AI Game Hub %s: otwieram okno%s", __version__, " (po aktualizacji)" if getattr(self.args, "after_update", False) else "")
        if getattr(self.args, "after_update", False):
            _wait_for_previous_instance()

        def watchdog() -> None:   # diagnostyka: okno (WebView2) nie wystartowało
            if not self._booted and not self._closing:
                log.warning("Okno nie wystartowało w 30 s (WebView2 nie odpowiada) - zamknij aplikację i uruchom ją ponownie")
        wd = threading.Timer(30, watchdog)
        wd.daemon = True   # nie trzyma procesu przy zamykaniu
        wd.start()

        # mikrofon w oknie: zgoda dla stron Huba (patch musi być przed utworzeniem WebView2)
        _allow_microphone_for_local_pages(self.settings.server.port)
        dbg = os.environ.get("AIGH_DEVTOOLS_PORT")   # dla twórców: zdalne DevTools okna (np. 9222)
        if dbg and dbg.isdigit():
            webview.settings["REMOTE_DEBUGGING_PORT"] = int(dbg)
        storage = home_dir() / "data" / "webview"
        storage.mkdir(parents=True, exist_ok=True)
        self.api = Api(self)
        self.window = webview.create_window(
            APP_TITLE, html=SPLASH.replace("__MSG__", "Uruchamiam…"), js_api=self.api,
            width=1280, height=820, min_size=(900, 600), background_color=BG, text_select=False)
        self.window.events.closed += self.on_main_closed
        try:
            # private_mode=False: gry zapamiętują ustawienia i zapisy (localStorage) między uruchomieniami
            webview.start(self.boot, private_mode=False, storage_path=str(storage), gui="edgechromium")
        finally:
            self._closing = True
            self.shutdown()
        return 0


def _wait_for_previous_instance(timeout: float = 30.0) -> None:
    """Po samoaktualizacji: poczekaj, aż poprzednia wersja i procesy jej okna (WebView2 z naszym profilem) całkiem się zamkną.
    Nowe okno na zablokowanym profilu WebView2 potrafi zawisnąć na ekranie startowym."""
    import time

    import psutil

    me = os.getpid()
    profile = str(home_dir() / "data" / "webview").lower()

    def others() -> list:
        out = []
        for p in psutil.process_iter(["pid", "name"]):
            name = (p.info.get("name") or "").lower()
            if p.info["pid"] == me:
                continue
            try:
                if name == "ai-game-hub.exe" or (name == "msedgewebview2.exe" and profile in " ".join(p.cmdline()).lower()):
                    out.append(p)
            except (psutil.Error, OSError):
                continue
        return out

    deadline = time.time() + timeout
    left = others()
    if left:
        log.info("Czekam, aż poprzednia wersja się zamknie (%d proc.)", len(left))
    while left and time.time() < deadline:
        time.sleep(0.5)
        left = others()
    if left:
        log.warning("Poprzednia wersja nadal działa po %d s - uruchamiam mimo to", int(timeout))


def run_desktop(args: Any, setup_logging: Optional[Callable[[str, bool], None]] = None) -> int:
    settings = load_settings()
    if setup_logging is not None:
        setup_logging(settings.server.log_level, True)
    try:
        return Desktop(args).run()
    except Exception:
        log.exception("Okno aplikacji nie wystartowało")
        _fallback_message("AI Game Hub nie mógł otworzyć okna. Szczegóły są w logs\\hub.log.")
        return 1


def _fallback_message(text: str) -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, 0x10)
            return
        except Exception:
            pass
    print(text, file=sys.stderr)

