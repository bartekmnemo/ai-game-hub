"""Opcjonalny Cloudflare Quick Tunnel (cloudflared) + webhook z adresem tunelu."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import sys
from typing import Optional

import httpx

from .config import TunnelCfg

log = logging.getLogger("hub.tunnel")
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


class Tunnel:
    def __init__(self, cfg: TunnelCfg, port: int):
        self.cfg = cfg
        self.port = port
        self.url: Optional[str] = None
        self.error: Optional[str] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._reader: Optional[asyncio.Task] = None

    def _binary(self) -> Optional[str]:
        return self.cfg.cloudflared_path or shutil.which("cloudflared")

    async def start(self) -> None:
        exe = self._binary()
        if not exe:
            self.error = "Nie znaleziono cloudflared (zainstaluj: winget install Cloudflare.cloudflared albo podaj tunnel.cloudflared_path)."
            log.error(self.error)
            return
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._proc = await asyncio.create_subprocess_exec(
            exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, creationflags=flags)
        self._reader = asyncio.create_task(self._read_output())

    async def _read_output(self) -> None:
        assert self._proc and self._proc.stdout
        async for raw in self._proc.stdout:
            line = raw.decode("utf-8", "replace")
            m = URL_RE.search(line)
            if m and not self.url:
                self.url = m.group(0)
                log.info("Tunel aktywny: %s", self.url)
                await self._notify()
        if not self.url:
            self.error = "cloudflared zakończył działanie bez adresu tunelu."

    async def _notify(self) -> None:
        if not self.cfg.webhook_url or not self.url:
            return
        headers = {"Authorization": f"Bearer {self.cfg.webhook_secret}"} if self.cfg.webhook_secret else {}
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(self.cfg.webhook_url, json={"url": self.url}, headers=headers)
                log.info("Webhook tunelu: HTTP %s", r.status_code)
        except Exception as e:
            log.warning("Webhook tunelu nie powiódł się: %s", e)

    async def stop(self) -> None:
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), 5)
            except asyncio.TimeoutError:
                self._proc.kill()
        if self._reader:
            self._reader.cancel()
