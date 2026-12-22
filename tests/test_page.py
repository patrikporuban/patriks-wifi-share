"""Načíta okno appky v skutočnom WebView2 so stavom z jadra a overí, že sa vykreslí a prepínače volajú appku.
Spustenie: python tests/test_page.py"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["WIFISHARE_HOME"] = str(Path(tempfile.mkdtemp(prefix="wfs-page-", dir=os.environ.get("WFS_TEST_DIR"))) / "home")
UI = Path(__file__).resolve().parents[1] / "wifishare"
sys.path.insert(0, str(UI))
import webview  # noqa: E402

import core  # noqa: E402

core.VERSION = "9.8.7"
CTL = core.Controller()         # nespustený: nič nezdieľa ani neohlasuje
CALLS, BAD = [], []


class Api:
    def get_state(self):
        return CTL.state()

    def _set(self, name, on):
        CALLS.append((name, on))
        setattr(CTL.cfg, name, on)
        return CTL.state()

    def set_ftp(self, on): return self._set("ftp", on)
    def set_ftp_plain(self, on): return self._set("ftp_plain", on)
    def set_discover(self, on): return self._set("discover", on)


def check(what, ok, info=""):
    print("OK  " if ok else "ZLE ", what, info, flush=True)
    if not ok:
        BAD.append(what)


def run(w):
    js = w.evaluate_js

    def until(code, sec=20):
        end = time.time() + sec
        while time.time() < end:
            if js(code):
                return True
            time.sleep(.1)
        return False

    try:
        t0 = time.time()          # prvý štart WebView2 na čistom počítači trvá aj pol minúty
        check("okno nastartovalo", w.events.shown.wait(60) and w.events.loaded.wait(60), f"{time.time() - t0:.1f} s")
        check("okno sa vykreslilo", until("document.getElementById('ver').textContent === 'Verzia 9.8.7'"), js("document.getElementById('ver').textContent"))
        check("nazov zariadenia", js("document.getElementById('fName').value") == CTL.cfg.device_name)
        for sw, name in (("disc", "discover"), ("ftpPlain", "ftp_plain"), ("ftp", "ftp")):
            before = getattr(CTL.cfg, name)
            check(f"{name}: predvolene", js(f"document.getElementById('{sw}').getAttribute('aria-checked')") == str(before).lower() and before == (name != "ftp_plain"))
            js(f"document.getElementById('{sw}').click()")
            check(f"{name}: prepnute", until(f"document.getElementById('{sw}').getAttribute('aria-checked') === '{str(not before).lower()}'", 8) and CALLS[-1] == (name, not before), CALLS[-1:])
        check("ukazkove udaje sa v appke neukazu", "Galaxy S25" not in js("document.body.innerText") and not js("rows.length"))
    except Exception as e:  # noqa: BLE001
        check("beh", False, repr(e))
    w.destroy()


threading.Timer(170, lambda: (print("ZLE  neskoncilo vcas", flush=True), os._exit(2))).start()
window = webview.create_window("wfs-test", url=str(UI / "ui" / "index.html"), js_api=Api(), hidden=True)
webview.start(run, window)
print("CHYBY:", len(BAD), flush=True)
os._exit(bool(BAD))
