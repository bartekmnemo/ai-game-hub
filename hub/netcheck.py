"""Czy telefony w Wi-Fi w ogóle dotrą do Huba? Typ sieci Windows i reguły zapory.

Windows po pierwszym starcie programu nasłuchującego w sieci pyta „Zezwolić na dostęp?”. Kto kliknie
„Anuluj” (albo nie ma uprawnień administratora), dostaje po cichu reguły BLOKUJĄCE - Hub działa na
komputerze, ale telefon widzi tylko „nie można połączyć”. Ten moduł to wykrywa, a `fix_firewall()`
naprawia jednym kliknięciem (z okienkiem zgody administratora - UAC).

Reguła naprawcza wpuszcza tylko TCP na porcie dla telefonów i tylko z sieci lokalnej (LocalSubnet),
więc nawet w sieci „Publicznej” (kawiarnia) nikt spoza Twojej sieci jej nie użyje, a modele i tak
wymagają kodu parowania.
"""
from __future__ import annotations

import base64
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("hub.netcheck")

RULE_NAME = "AI Game Hub (telefony)"
CATEGORY_PL = {"Public": "Publiczna", "Private": "Prywatna", "DomainAuthenticated": "Domenowa"}
_PROFILE_OF = {"Public": "Public", "Private": "Private", "DomainAuthenticated": "Domain"}


def hub_programs() -> list[str]:
    """Pliki .exe, które naprawdę słuchają w sieci (dla nich zapora trzyma reguły)."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve())]
    base = Path(getattr(sys, "_base_executable", sys.executable)).resolve().parent
    out = [str(base / n) for n in ("python.exe", "pythonw.exe") if (base / n).exists()]
    return out or [str(Path(sys.executable).resolve())]


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _check_script(lan_ip: str, programs: list[str]) -> str:
    progs = ",".join(_ps_quote(p) for p in programs)
    return f"""
$ErrorActionPreference = 'SilentlyContinue'
$out = @{{ category = $null; firewall_on = $null; allow = @(); block = @() }}
$idx = (Get-NetIPAddress -IPAddress {_ps_quote(lan_ip)} | Select-Object -First 1).InterfaceIndex
if ($idx) {{ $out.category = [string](Get-NetConnectionProfile -InterfaceIndex $idx | Select-Object -First 1).NetworkCategory }}
if ($out.category) {{
  $pn = @{{ Public = 'Public'; Private = 'Private'; DomainAuthenticated = 'Domain' }}[$out.category]
  $fp = Get-NetFirewallProfile -Name $pn
  $out.firewall_on = [bool]($fp.Enabled -eq 'True' -or $fp.Enabled -eq $true)
}}
foreach ($p in @({progs})) {{
  foreach ($r in (Get-NetFirewallApplicationFilter -Program $p | Get-NetFirewallRule)) {{
    if ($r.Enabled -ne 'True' -or $r.Direction -ne 'Inbound') {{ continue }}
    $item = @{{ name = [string]$r.DisplayName; profile = [string]$r.Profile }}
    if ($r.Action -eq 'Block') {{ $out.block += $item }} else {{ $out.allow += $item }}
  }}
}}
$out | ConvertTo-Json -Depth 4 -Compress
"""


def _covers(profile_field: str, profile: str) -> bool:
    f = (profile_field or "").lower()
    return f in ("any", "") or profile.lower() in f


def evaluate(raw: dict[str, Any]) -> dict[str, Any]:
    """Zamienia surowy wynik PowerShella na status dla aplikacji (czysta funkcja - testowalna)."""
    cat = raw.get("category")
    out: dict[str, Any] = {"category": cat, "category_pl": CATEGORY_PL.get(cat or "", None),
                           "public": cat == "Public", "status": "unknown", "message": ""}
    if not cat:
        out["message"] = "Nie udało się ustalić sieci Wi-Fi tego komputera."
        return out
    if raw.get("firewall_on") is False:
        out.update(status="ok", message="Zapora Windows jest wyłączona w tej sieci.")
        return out
    profile = _PROFILE_OF.get(cat, cat)
    as_list = lambda v: v if isinstance(v, list) else ([v] if v else [])  # noqa: E731 - ConvertTo-Json spłaszcza 1 element
    block = [r for r in as_list(raw.get("block")) if _covers(r.get("profile", ""), profile)]
    allow = [r for r in as_list(raw.get("allow")) if _covers(r.get("profile", ""), profile)]
    if block:
        out.update(status="blocked", message="Zapora Windows blokuje Huba w tej sieci - telefony się nie połączą.")
    elif allow:
        out.update(status="ok", message="Zapora Windows wpuszcza telefony z tej sieci.")
    else:
        out.update(status="missing", message="Zapora Windows nie ma jeszcze zgody dla Huba - telefony mogą się nie połączyć.")
    return out


def check(lan_ip: Optional[str]) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"status": "unknown", "category": None, "category_pl": None, "public": False,
                "message": "Sprawdzanie zapory działa tylko w Windows."}
    if not lan_ip:
        return {"status": "unknown", "category": None, "category_pl": None, "public": False,
                "message": "Komputer nie jest podłączony do sieci Wi-Fi ani LAN."}
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", _encoded(_check_script(lan_ip, hub_programs()))],
            capture_output=True, text=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
        raw = json.loads((r.stdout or "").strip() or "{}")
    except Exception as e:  # PowerShell zablokowany, timeout, zły JSON
        log.info("Nie udało się sprawdzić zapory: %s", e)
        return {"status": "unknown", "category": None, "category_pl": None, "public": False,
                "message": "Nie udało się sprawdzić zapory Windows."}
    return evaluate(raw)


def fix_script(phone_port: int, programs: list[str]) -> str:
    lines = ["$ErrorActionPreference = 'SilentlyContinue'",
             f"Remove-NetFirewallRule -DisplayName {_ps_quote(RULE_NAME)}"]
    for p in programs:
        q = _ps_quote(p)
        lines.append(f"Get-NetFirewallApplicationFilter -Program {q} | Get-NetFirewallRule | "
                     "Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' } | Remove-NetFirewallRule")
        lines.append(f"New-NetFirewallRule -DisplayName {_ps_quote(RULE_NAME)} -Direction Inbound -Action Allow "
                     f"-Program {q} -Protocol TCP -LocalPort {int(phone_port)} -RemoteAddress LocalSubnet -Profile Any | Out-Null")
    lines.append("exit 0")
    return "\n".join(lines)


def fix_firewall(phone_port: int, timeout_s: float = 120) -> tuple[bool, str]:
    """Uruchamia naprawę z prawami administratora (okienko UAC). Zwraca (sukces, komunikat)."""
    if sys.platform != "win32":
        return False, "Naprawa zapory działa tylko w Windows."
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    SEE_MASK_NOCLOSEPROCESS = 0x40
    params = ("-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand "
              + _encoded(fix_script(phone_port, hub_programs())))
    info = SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(SHELLEXECUTEINFOW), fMask=SEE_MASK_NOCLOSEPROCESS,
                             lpVerb="runas", lpFile="powershell.exe", lpParameters=params, nShow=0)
    shell32, kernel32 = ctypes.windll.shell32, ctypes.windll.kernel32
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.GetLastError() == 1223:  # ERROR_CANCELLED - kliknięto „Nie” w UAC
            return False, "Anulowano - zapora nie została zmieniona."
        return False, "Nie udało się uruchomić naprawy zapory."
    try:
        kernel32.WaitForSingleObject(info.hProcess, int(timeout_s * 1000))
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    finally:
        kernel32.CloseHandle(info.hProcess)
    if code.value != 0:
        return False, f"Naprawa zapory zakończyła się błędem (kod {code.value})."
    log.info("Zapora: dodano regułę %r dla portu %s", RULE_NAME, phone_port)
    return True, "Gotowe - zapora wpuszcza telefony z Twojej sieci."


class NetMonitor:
    """Sprawdza sieć w tle (PowerShell trwa 1-3 s), żeby nie blokować startu ani zapytań."""

    def __init__(self) -> None:
        self.result: dict[str, Any] = {"status": "checking", "category": None, "category_pl": None,
                                       "public": False, "message": "Sprawdzam sieć…", "checked_at": None}
        self._lock = threading.Lock()
        self._busy = False

    def refresh(self, lan_ip: Optional[str], *, wait: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._busy:
                start = False
            else:
                self._busy = start = True
        if start:
            t = threading.Thread(target=self._run, args=(lan_ip,), name="netcheck", daemon=True)
            t.start()
            if wait:
                t.join(60)
        return self.result

    def _run(self, lan_ip: Optional[str]) -> None:
        try:
            res = check(lan_ip)
            res["checked_at"] = time.time()
            self.result = res
        finally:
            with self._lock:
                self._busy = False
