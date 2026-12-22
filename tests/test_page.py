"""Načíta okno appky v skutočnom WebView2 so stavom z jadra a overí, že sa vykreslí a prepínače volajú appku.
Spustenie: python tests/test_page.py"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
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
    def set_view3d(self, on): return self._set("view3d", on)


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
        js("document.getElementById('views').children[1].click()")
        check("3D: prepnute", until("Space.on || Space.broken", 10) and CALLS[-1] == ("view3d", True), CALLS[-1:])
        if js("Space.broken"):
            check("3D: bez grafiky ostane 2D", not js("document.getElementById('stage').classList.contains('d3')"))
        else:
            # vymyslený stav a posunutý čas v jednom kroku, aby ho medzitým neprepísal skutočný
            for calm in (False, True):
              mode = "3D bez animacii" if calm else "3D"
              r = js("""(() => { Space.still.force = CALM; const s = structuredClone(demo); s.view3d = true; render(s); Space.advance(6); const on = Space.stats();
                const tags = [...document.querySelectorAll('.tag b')].map((e) => e.textContent), gate = document.getElementById('gate').getBoundingClientRect(), top = document.elementFromPoint(gate.x + gate.width / 2, gate.y + gate.height / 2)?.closest('button')?.id;
                const t0 = performance.now(); Space.advance(2); const ms = (performance.now() - t0) / 120;
                s.enabled = false; s.status = 'off'; s.nearby = []; render(s); Space.advance(3); const off = Space.stats();
                const gl = document.getElementById('gl').getContext('webgl2'); return { on, off, tags, top, ms, error: gl.getError() }; })()""".replace("CALM", str(calm).lower()))
              check(f"{mode}: kable zapojene", r["on"]["gate"] == 1 and r["on"]["links"] == 5 and r["on"]["nodes"] == 8, r["on"])
              check(f"{mode}: menovky", {"Prenos hier", "Galaxy S25", "Tablet v obývačke"} <= set(r["tags"]), r["tags"])
              check(f"{mode}: konektor sa da stlacit", r["top"] == "gate", r["top"])
              check(f"{mode}: po vypnuti rozpojene", r["off"]["gate"] == 0 and r["off"]["links"] == 0, r["off"])
              check(f"{mode}: grafika bez chyby", r["error"] == 0, f"{r['ms']:.2f} ms na krok")
            js("(() => { Space.still.force = null; const s = structuredClone(demo); s.view3d = true; render(s); document.querySelector('.tag[data-openshare]').click(); })()")
            check("3D: priecinok otvori panel", js("document.getElementById('panel-share').classList.contains('show') && !!document.querySelector('#shareBox [data-mode]')"))
        js("document.getElementById('views').children[0].click()")
        check("2D: spat", until("!Space.on && !document.getElementById('stage').classList.contains('d3')", 8))
    except Exception as e:  # noqa: BLE001
        check("beh", False, repr(e))
    w.destroy()


threading.Timer(170, lambda: (print("ZLE  neskoncilo vcas", flush=True), os._exit(2))).start()
window = webview.create_window("wfs-test", url=str(UI / "ui" / "index.html"), js_api=Api(), hidden=True)
webview.start(run, window)
print("CHYBY:", len(BAD), flush=True)
os._exit(bool(BAD))
