"""WiFi Share – upozornenie na novú verziu. Raz za deň sa opýta GitHubu, nič nesťahuje ani neinštaluje."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request

ASK = "https://api.github.com/repos/patrikporuban/patriks-wifi-share/releases/latest"
PAGE = "https://github.com/patrikporuban/patriks-wifi-share/releases/latest"      # jediná adresa, ktorú appka otvorí
DAY = 86400
TIMEOUT, TOTAL, LIMIT = 10, 20, 512 * 1024

log = logging.getLogger("wifishare")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def parse(text) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"v?([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})", text) if isinstance(text, str) else None
    return tuple(int(n) for n in m.groups()) if m else None


def newer(found, own) -> bool:
    a, b = parse(found), parse(own)
    return bool(a and b and a > b)


def fetch(url: str = ASK, timeout: float = TIMEOUT, total: float = TOTAL) -> bytes:
    """Odpoveď najviac LIMIT bajtov. Posiela sa len všeobecný User-Agent, bez verzie a bez údajov o počítači."""
    request = urllib.request.Request(url, headers={"User-Agent": "WiFi-Share", "Accept": "application/json"})
    end, out = time.monotonic() + total, b""
    with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as r:
        while chunk := r.read1(65536):
            out += chunk
            if len(out) > LIMIT or time.monotonic() > end:
                raise ValueError("odpoveď je priveľká alebo pomalá")
    return out


def latest(raw: bytes) -> str | None:
    """Číslo vydania z odpovede. Nič iné z nej appka nepoužije, ani adresu."""
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    v = parse(data.get("tag_name"))
    return ".".join(map(str, v)) if v else None


class Checker:
    """Pýta sa najviac raz za deň, aj keď sa appka medzitým spúšťa znova alebo sa otázka nepodarí."""

    def __init__(self, ctl, own: str, packaged: bool, ask=fetch, now=time.time):
        self.ctl, self.own, self.ask, self.now = ctl, own, ask, now
        self.able = bool(packaged and parse(own))
        self._stop = threading.Event()

    def due(self) -> bool:
        cfg, now = self.ctl.cfg, self.now()
        at = cfg.update_at if type(cfg.update_at) in (int, float) else 0
        return self.able and cfg.update_notice is True and not 0 <= now - at < DAY

    def step(self) -> bool:
        if not self.due():
            return False
        self.ctl.update(lambda c: setattr(c, "update_at", int(self.now())))       # zapíše sa pred otázkou
        try:
            found = latest(self.ask())
        except Exception as e:  # noqa: BLE001 – bez internetu sa nič nedeje, skúsi sa o deň
            log.info("Nová verzia sa nedá zistiť: %s", type(e).__name__)
            return True
        self.ctl.update(lambda c: setattr(c, "update_latest", found or ""))
        return True

    def run(self) -> None:
        self._stop.wait(20)                       # najprv nech sa rozbehne zdieľanie
        while not self._stop.is_set():
            try:
                if self.ctl.networks:             # bez siete by sa dnešná otázka minula naprázdno
                    self.step()
            except Exception:  # noqa: BLE001
                log.exception("Nová verzia")
            self._stop.wait(600)

    def start(self) -> None:
        if self.able:
            threading.Thread(target=self.run, daemon=True, name="update").start()

    def stop(self) -> None:
        self._stop.set()
