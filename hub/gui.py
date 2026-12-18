"""Lekkie okienko sterujące ai-game-hub (ON/OFF, auto-Ollama + warmup LLM, podgląd, Wi-Fi HTTPS)."""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
import webbrowser
from typing import Optional

import httpx

from .config import base_dir, load_settings, save_security_settings
from .ollama_proc import is_ollama_reachable, start_ollama, stop_ollama
from .tls import detect_lan_ipv4


class HubControlApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.hub_proc: Optional[subprocess.Popen] = None
        self.ollama_proc: Optional[subprocess.Popen] = None
        self.external_hub = False
        self.busy = False
        self.closing = False
        self._last_log_size = 0

        self.root.title("ai-game-hub · Panel sterowania")
        self.root.geometry("920x560")
        self.root.minsize(860, 480)
        self.root.configure(bg="#0b0d12")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        default_mode = "wifi" if (self.settings.security.api_key or self.settings.server.tls) else "local"
        self.mode_var = tk.StringVar(value=default_mode)
        self.status_var = tk.StringVar(value="Uruchamianie…")
        self.detail_var = tk.StringVar(value="Przygotowuję Ollamę i silniki AI…")
        self.url_var = tk.StringVar(value="")

        self._build_ui()
        self.root.after(150, self._bootstrap)
        self.root.after(900, self._poll_loop)

    def _bootstrap(self) -> None:
        if not self.settings.security.api_key and (
            self.mode_var.get() == "wifi"
            or self.settings.security.lan_only
            or not (base_dir() / "config.local.yaml").exists()
        ):
            self._prompt_wifi_password(initial=True)
        self.start_hub()

    def _build_ui(self) -> None:
        bg, card, fg, muted = "#0b0d12", "#151922", "#e8ecf4", "#9aa3b2"

        top = tk.Frame(self.root, bg=bg, padx=18, pady=14)
        top.pack(fill="x")

        tk.Label(top, text="ai-game-hub", font=("Segoe UI", 16, "bold"), bg=bg, fg=fg).pack(side="left")
        self.badge = tk.Label(
            top, textvariable=self.status_var, font=("Segoe UI", 10, "bold"),
            bg="#262c3a", fg=fg, padx=12, pady=4,
        )
        self.badge.pack(side="right")

        # Karta sterowania
        ctrl = tk.Frame(self.root, bg=card, padx=16, pady=14, highlightbackground="#242a37", highlightthickness=1)
        ctrl.pack(fill="x", padx=18, pady=(0, 12))

        tk.Label(ctrl, textvariable=self.detail_var, font=("Segoe UI", 10), bg=card, fg=muted, anchor="w").pack(fill="x")

        mode_row = tk.Frame(ctrl, bg=card)
        mode_row.pack(fill="x", pady=(10, 10))
        tk.Label(mode_row, text="Tryb sieci:", font=("Segoe UI", 10, "bold"), bg=card, fg=fg).pack(side="left", padx=(0, 12))
        for val, label in (("wifi", "Domowe Wi-Fi (auto-HTTPS dla telefonu)"), ("local", "Tylko ten PC (http://127.0.0.1)")):
            tk.Radiobutton(
                mode_row, text=label, variable=self.mode_var, value=val,
                command=self._on_mode_change, bg=card, fg=fg, selectcolor="#1e2433",
                activebackground=card, activeforeground=fg, font=("Segoe UI", 10),
            ).pack(side="left", padx=(0, 14))

        btn_row = tk.Frame(ctrl, bg=card)
        btn_row.pack(fill="x")

        self.toggle_btn = tk.Button(
            btn_row, text="Włącz Huba", command=self.toggle_hub,
            font=("Segoe UI", 10, "bold"), bg="#2563eb", fg="white",
            activebackground="#1d4ed8", activeforeground="white", relief="flat", padx=16, pady=8, cursor="hand2",
        )
        self.toggle_btn.pack(side="left", padx=(0, 10))

        self.games_btn = tk.Button(
            btn_row, text="Gry", command=self.open_games,
            font=("Segoe UI", 10, "bold"), bg="#4f46e5", fg="white",
            activebackground="#4338ca", activeforeground="white", relief="flat", padx=18, pady=8, cursor="hand2",
        )
        self.games_btn.pack(side="left", padx=(0, 10))

        self.preview_btn = tk.Button(
            btn_row, text="Otwórz podgląd (Playground)", command=self.open_playground,
            font=("Segoe UI", 10, "bold"), bg="#1f2937", fg=fg,
            activebackground="#374151", activeforeground="white", relief="flat", padx=14, pady=8, cursor="hand2",
        )
        self.preview_btn.pack(side="left", padx=(0, 10))

        self.copy_btn = tk.Button(
            btn_row, text="Kopiuj link dla telefonu", command=self.copy_phone_url,
            font=("Segoe UI", 10), bg="#1f2937", fg=fg,
            activebackground="#374151", activeforeground="white", relief="flat", padx=12, pady=8, cursor="hand2",
        )
        self.copy_btn.pack(side="left", padx=(0, 8))

        self.pw_btn = tk.Button(
            btn_row, text="Zmień hasło Wi-Fi", command=lambda: self._prompt_wifi_password(initial=False),
            font=("Segoe UI", 10), bg="#1f2937", fg=fg,
            activebackground="#374151", activeforeground="white", relief="flat", padx=12, pady=8, cursor="hand2",
        )
        self.pw_btn.pack(side="left")

        # Adresy
        addr = tk.Frame(self.root, bg=card, padx=16, pady=10, highlightbackground="#242a37", highlightthickness=1)
        addr.pack(fill="x", padx=18, pady=(0, 12))
        tk.Label(addr, textvariable=self.url_var, font=("Consolas", 9), bg=card, fg="#93c5fd", justify="left", anchor="w").pack(fill="x")
        self._refresh_urls()

        # Logi na żywo
        log_frame = tk.Frame(self.root, bg=card, padx=12, pady=10, highlightbackground="#242a37", highlightthickness=1)
        log_frame.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        tk.Label(log_frame, text="Podgląd pracy Huba (logs/hub.log)", font=("Segoe UI", 9, "bold"), bg=card, fg=muted, anchor="w").pack(fill="x", pady=(0, 6))

        text_wrap = tk.Frame(log_frame, bg="#0b0d12")
        text_wrap.pack(fill="both", expand=True)
        self.log_box = tk.Text(
            text_wrap, bg="#0b0d12", fg="#cbd5e1", font=("Consolas", 9),
            wrap="word", relief="flat", state="disabled", height=12,
        )
        sb = tk.Scrollbar(text_wrap, command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log_box.pack(side="left", fill="both", expand=True)

    def _scheme(self) -> str:
        return "https" if self.mode_var.get() == "wifi" else "http"

    def _local_playground_url(self) -> str:
        port = self.settings.server.port
        return f"{self._scheme()}://127.0.0.1:{port}/playground"

    def _phone_playground_url(self) -> str:
        port = self.settings.server.port
        ip = detect_lan_ipv4()
        key = self.settings.security.api_key or ""
        q = f"?api_key={key}" if key else ""
        return f"{self._scheme()}://{ip}:{port}/playground{q}"

    def _refresh_urls(self) -> None:
        port = self.settings.server.port
        if self.mode_var.get() == "wifi":
            ip = detect_lan_ipv4()
            self.url_var.set(
                f"Gry (PC):       https://127.0.0.1:{port}/games\n"
                f"Gry (telefon):  {self._phone_playground_url().replace('/playground', '/games', 1)}\n"
                f"PC / Podgląd:   https://127.0.0.1:{port}/playground\n"
                f"Telefon (Wi-Fi): {self._phone_playground_url()}\n"
                f"Certyfikat:     https://{ip}:{port}/tls/cert.pem"
            )
        else:
            self.url_var.set(
                f"Gry (PC):       http://127.0.0.1:{port}/games\n"
                f"PC / Podgląd:   http://127.0.0.1:{port}/playground\n"
                f"Tryb tylko lokalny (port {port} nie jest otwarty na sieć Wi-Fi)."
            )

    def _prompt_wifi_password(self, *, initial: bool = False) -> bool:
        """Okienko wyboru lub zmiany hasła Wi-Fi (zapisuje do config.local.yaml)."""
        win = tk.Toplevel(self.root)
        win.title("Hasło dostępu w domowym Wi-Fi")
        win.configure(bg="#151922")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        result = {"saved": False, "local_only": False}
        cur_key = self.settings.security.api_key or secrets.token_urlsafe(9)
        pw_var = tk.StringVar(value=cur_key)

        box = tk.Frame(win, bg="#151922", padx=20, pady=16)
        box.pack(fill="both", expand=True)

        title = "Pierwsze uruchomienie — ustaw hasło dla Wi-Fi" if initial else "Zmień hasło dostępu dla Wi-Fi"
        tk.Label(box, text=title, font=("Segoe UI", 12, "bold"), bg="#151922", fg="#e8ecf4").pack(anchor="w")
        tk.Label(
            box,
            text="Hasło chroni Twój komputer przed innymi urządzeniami w sieci Wi-Fi.\n"
                 "Przycisk „Kopiuj link dla telefonu” sam dopisze je do adresu.",
            font=("Segoe UI", 9), bg="#151922", fg="#9aa3b2", justify="left",
        ).pack(anchor="w", pady=(6, 12))

        row = tk.Frame(box, bg="#151922")
        row.pack(fill="x", pady=(0, 14))
        entry = tk.Entry(row, textvariable=pw_var, font=("Consolas", 11), bg="#0b0d12", fg="#e8ecf4",
                         insertbackground="#e8ecf4", relief="flat", width=26)
        entry.pack(side="left", ipady=6, padx=(0, 8))
        entry.focus_set()

        tk.Button(
            row, text="Losuj", command=lambda: pw_var.set(secrets.token_urlsafe(9)),
            font=("Segoe UI", 9), bg="#262c3a", fg="#e8ecf4", relief="flat", padx=10, pady=6, cursor="hand2",
        ).pack(side="left")

        btns = tk.Frame(box, bg="#151922")
        btns.pack(fill="x")

        def save_and_close() -> None:
            val = pw_var.get().strip()
            if len(val) < 4:
                messagebox.showwarning("ai-game-hub", "Hasło powinno mieć co najmniej 4 znaki.", parent=win)
                return
            save_security_settings(api_key=val, lan_only=True)
            self.settings = load_settings()
            self.mode_var.set("wifi")
            self._refresh_urls()
            result["saved"] = True
            win.destroy()

        def choose_local_only() -> None:
            if not (base_dir() / "config.local.yaml").exists() or self.settings.security.lan_only:
                save_security_settings(api_key=None, lan_only=False)
                self.settings = load_settings()
            self.mode_var.set("local")
            self._refresh_urls()
            result["local_only"] = True
            win.destroy()

        tk.Button(
            btns, text="Zapisz i użyj Wi-Fi" if initial else "Zapisz hasło", command=save_and_close,
            font=("Segoe UI", 10, "bold"), bg="#2563eb", fg="white", relief="flat", padx=14, pady=6, cursor="hand2",
        ).pack(side="left", padx=(0, 8))

        if initial:
            tk.Button(
                btns, text="Tylko ten PC (bez hasła)", command=choose_local_only,
                font=("Segoe UI", 9), bg="#1f2937", fg="#cbd5e1", relief="flat", padx=12, pady=6, cursor="hand2",
            ).pack(side="left")
        else:
            tk.Button(
                btns, text="Anuluj", command=win.destroy,
                font=("Segoe UI", 9), bg="#1f2937", fg="#cbd5e1", relief="flat", padx=12, pady=6, cursor="hand2",
            ).pack(side="left")

        win.protocol("WM_DELETE_WINDOW", choose_local_only if initial else win.destroy)
        self.root.wait_window(win)

        if not initial and result["saved"] and self.hub_proc and self.hub_proc.poll() is None and not self.busy:
            self.restart_hub()
        return result["saved"]

    def _on_mode_change(self) -> None:
        if self.mode_var.get() == "wifi" and not self.settings.security.api_key:
            self._prompt_wifi_password(initial=True)
        self._refresh_urls()
        if self.hub_proc and self.hub_proc.poll() is None and not self.busy:
            self.restart_hub()

    def _is_port_open(self) -> bool:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            sk.settimeout(0.35)
            return sk.connect_ex(("127.0.0.1", self.settings.server.port)) == 0

    def _hub_cmd(self) -> list[str]:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--cli"]
        else:
            cmd = [sys.executable, "-m", "hub", "--cli"]
        if self.mode_var.get() == "wifi":
            cmd.append("--lan")
        return cmd

    def start_hub(self) -> None:
        if self.busy:
            return
        if self.hub_proc and self.hub_proc.poll() is None:
            return
        self.settings = load_settings()
        self._refresh_urls()
        if self._is_port_open():
            self.external_hub = True
            self.status_var.set("Działa (zewnętrzny)")
            self.badge.configure(bg="#15803d")
            self.detail_var.set(f"Port {self.settings.server.port} jest już zajęty przez działającego Huba.")
            self._update_buttons()
            return

        self.busy = True
        self.external_hub = False
        self.status_var.set("Uruchamianie…")
        self.badge.configure(bg="#b45309")
        self.detail_var.set("Uruchamiam Ollamę (Flash Attention + q8_0) i Huba…")
        self._update_buttons()

        def worker() -> None:
            ok, oproc, omsg = start_ollama(self.settings.llm.ollama_url)
            if oproc is not None:
                self.ollama_proc = oproc
            if not ok:
                self.root.after(0, lambda: self._on_start_failed(omsg))
                return

            log_dir = base_dir() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            self.hub_proc = subprocess.Popen(
                self._hub_cmd(),
                cwd=str(base_dir()),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=flags,
            )
            self.root.after(0, self._on_started_spawn)

        threading.Thread(target=worker, daemon=True).start()

    def _on_start_failed(self, msg: str) -> None:
        self.busy = False
        self.status_var.set("Błąd Ollamy")
        self.badge.configure(bg="#b91c1c")
        self.detail_var.set(msg)
        self._update_buttons()

    def _on_started_spawn(self) -> None:
        self.busy = False
        self.detail_var.set("Ładuję Whispera, Supertonic i rozgrzewam LLM w VRAM…")
        self._update_buttons()

    def stop_hub(self, *, on_done=None) -> None:
        if self.busy:
            return
        self.busy = True
        self.status_var.set("Zatrzymywanie…")
        self.badge.configure(bg="#b45309")
        self.detail_var.set("Zamykam Huba i zwalniam GPU…")
        self._update_buttons()

        def worker() -> None:
            proc = self.hub_proc
            self.hub_proc = None
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            stop_ollama(self.ollama_proc)
            self.ollama_proc = None

            def finish() -> None:
                self.busy = False
                self.external_hub = False
                self.status_var.set("Wyłączony")
                self.badge.configure(bg="#374151")
                self.detail_var.set("Hub i Ollama są wyłączone. Port 8000 jest wolny.")
                self._update_buttons()
                if on_done:
                    on_done()

            if not self.closing:
                self.root.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def restart_hub(self) -> None:
        self.stop_hub(on_done=self.start_hub)

    def toggle_hub(self) -> None:
        if self.hub_proc and self.hub_proc.poll() is None:
            self.stop_hub()
        elif self.external_hub:
            messagebox.showinfo("ai-game-hub", "Ten Hub został uruchomiony z zewnątrz (np. w konsoli). Zamknij tamto okno.")
        else:
            self.start_hub()

    def open_games(self) -> None:
        webbrowser.open(self._local_playground_url().replace("/playground", "/games", 1))

    def open_playground(self) -> None:
        webbrowser.open(self._local_playground_url())

    def copy_phone_url(self) -> None:
        u = self._phone_playground_url() if self.mode_var.get() == "wifi" else self._local_playground_url()
        self.root.clipboard_clear()
        self.root.clipboard_append(u)
        self.detail_var.set(f"Skopiowano do schowka: {u}")

    def _update_buttons(self) -> None:
        running = (self.hub_proc is not None and self.hub_proc.poll() is None) or self.external_hub
        if self.busy:
            self.toggle_btn.configure(state="disabled")
        elif running:
            self.toggle_btn.configure(text="Wyłącz Huba (i Ollamę)", bg="#dc2626", activebackground="#b91c1c", state="normal")
        else:
            self.toggle_btn.configure(text="Włącz Huba", bg="#16a34a", activebackground="#15803d", state="normal")
        self.preview_btn.configure(state="normal" if running else "disabled")
        self.games_btn.configure(state="normal" if running else "disabled")

    def _poll_loop(self) -> None:
        if self.closing:
            return
        self._tail_logs()
        if not self.busy:
            running = self.hub_proc is not None and self.hub_proc.poll() is None
            if running or self.external_hub:
                threading.Thread(target=self._probe_health, daemon=True).start()
            elif self.hub_proc is not None and self.hub_proc.poll() is not None:
                rc = self.hub_proc.returncode
                self.hub_proc = None
                self.status_var.set(f"Zatrzymany (kod {rc})")
                self.badge.configure(bg="#b91c1c")
                self.detail_var.set("Proces Huba zakończył działanie. Sprawdź logi poniżej.")
                self._update_buttons()
        self.root.after(1500, self._poll_loop)

    def _probe_health(self) -> None:
        port = self.settings.server.port
        for scheme in (self._scheme(), "http" if self._scheme() == "https" else "https"):
            try:
                r = httpx.get(f"{scheme}://127.0.0.1:{port}/health", timeout=1.5, verify=False)
                if r.status_code == 200:
                    data = r.json()
                    self.root.after(0, lambda d=data: self._apply_health(d))
                    return
            except Exception:
                pass

    def _apply_health(self, d: dict) -> None:
        if self.busy or self.closing:
            return
        st = d.get("status")
        eng = d.get("engines") or {}
        stt_ok = (eng.get("stt") or {}).get("ready")
        tts_ok = (eng.get("tts") or {}).get("ready")
        llm = eng.get("llm") or {}
        llm_ok = llm.get("ready") and llm.get("warm")
        gpu = (d.get("resources") or {}).get("gpu") or {}
        vram = f" · VRAM {gpu['vram_used_mb']/1024:.1f}/{gpu['vram_total_mb']/1024:.0f} GB" if gpu else ""
        ollama_up = is_ollama_reachable(self.settings.llm.ollama_url, timeout_s=0.3)

        if st == "ok":
            self.status_var.set("GOTOWY")
            self.badge.configure(bg="#15803d")
            self.detail_var.set(f"STT: OK · TTS: OK · LLM rozgrzany: OK{vram}")
        elif st == "starting":
            self.status_var.set("Rozgrzewam AI…")
            self.badge.configure(bg="#b45309")
            self.detail_var.set(
                f"STT: {'OK' if stt_ok else '…'} · TTS: {'OK' if tts_ok else '…'} · "
                f"LLM: {'OK' if llm_ok else ('rozgrzewanie…' if ollama_up else 'start Ollamy…')}{vram}"
            )
        else:
            self.status_var.set("Problem / Degraded")
            self.badge.configure(bg="#b91c1c")
            errs = ", ".join(f"{k}: {v}" for k, v in (d.get("errors") or {}).items())
            self.detail_var.set(errs or "Sprawdź logi poniżej.")
        self._update_buttons()

    def _tail_logs(self) -> None:
        log_path = base_dir() / "logs" / "hub.log"
        if not log_path.exists():
            return
        try:
            size = log_path.stat().st_size
            if size == self._last_log_size:
                return
            self._last_log_size = size
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            self.log_box.configure(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.insert("end", "\n".join(lines) + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        except Exception:
            pass

    def on_close(self) -> None:
        self.closing = True
        if self.hub_proc is not None and self.hub_proc.poll() is None:
            self.hub_proc.terminate()
            try:
                self.hub_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.hub_proc.kill()
        stop_ollama(self.ollama_proc)
        self.root.destroy()


def run_gui() -> int:
    root = tk.Tk()
    HubControlApp(root)
    root.mainloop()
    return 0
