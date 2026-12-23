"""Načíta okno appky v skutočnom WebView2 so stavom z jadra a overí, že sa vykreslí a prepínače volajú appku.
Spustenie: python tests/test_page.py"""
import json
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

import app  # noqa: E402
import core  # noqa: E402

core.VERSION = "9.8.7"
CTL = core.Controller()         # nespustený: nič nezdieľa ani neohlasuje
CALLS, BAD = [], []


DATA = Path(os.environ["WIFISHARE_HOME"]).parent / "data"      # súbory, ktoré test pustí do okna
JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffdb004300" + "01" * 64 + "ffc0000b080001000101011100ffc4001400010000000000000000000000000000000affc40014100100000000000000000000000000000000ffda0008010100003f0037ffd9")


class Node:
    """Náhrada za rýchly režim: tri prepojené zariadenia, nič nejde do siete."""
    running, error, look, share_look = True, None, {}, True

    def __init__(self):
        self.log, self.thumbs, self.most, self.now = [], [], 0, 0
        self.roots = {"one": [("Foto", "read"), ("Prijaté", "upload")], "two": [("Hudba", "full"), ("Prijaté", "upload")], "none": [("Foto", "read")]}
        self.lock = threading.Lock()

    def paired(self):
        can = {"one": ["note", "thumb", "find", "qr"], "two": [], "none": [], "off": []}
        return [{"fp": k, "name": n, "kind": "android", "online": k != "off", "can": can[k]} for k, n in (("one", "Jeden"), ("two", "Dva"), ("none", "Ziadny"), ("off", "Vypnuty"))]

    def nearby(self): return []
    def clients(self): return []
    def transfers(self): return []
    def pairing(self): return None
    def stop(self): pass

    def list(self, fp, path):
        if not path:
            return [{"name": n, "dir": True, "mode": m} for n, m in self.roots[fp]]
        if path == "Foto":
            return [{"name": f"IMG_{i:03}.jpg", "size": 1000 + i, "mtime": 1} for i in range(200)]
        return [{"name": "Zmluva.pdf", "size": 5}, {"name": "Sub", "dir": True}]

    def thumb(self, fp, path, max=256):
        with self.lock:
            self.thumbs.append(path); self.now += 1; self.most = self.most if self.most > self.now else self.now
        time.sleep(.03)
        with self.lock:
            self.now -= 1
        if path.endswith("002.jpg"):          # v hlavičke obrovský obrázok
            i = JPEG.index(b"\xff\xc0")
            return JPEG[:i + 5] + b"\xff\xff\xff\xff" + JPEG[i + 9:]
        return b"<svg onload=x>" if path.endswith("001.jpg") else JPEG

    def find(self, fp, path, text):
        self.log.append(("find", path, text))
        self.finds = getattr(self, "finds", 0) + 1
        self.wide = max(getattr(self, "wide", 0), self.finds)
        time.sleep(.4)
        self.finds -= 1
        return {"items": [{"name": "Foto/Leto/more.jpg", "size": 3, "mtime": 1}, {"name": "Prijaté/Zmluva.pdf", "size": 5}, {"name": "Foto/<img src=x onerror=window.PWN=1>", "dir": True}], "cut": True}

    def note(self, fp, text): self.log.append(("note", fp, text))
    def upload(self, fp, paths, to): self.log.append(("upload", fp, sorted(map(os.path.basename, paths)), to)); return "t1"
    def download(self, fp, paths, dest): self.log.append(("download", fp, paths)); return "t2"
    def qr_start(self): self.log.append(("qr_start",)); return {"text": "wfs:1:192.168.0.12:2122:" + "a" * 64 + ":" + "b" * 32, "left": 120}
    def qr_stop(self): self.log.append(("qr_stop",))


class Api(app.Api):
    def __init__(self):
        super().__init__(CTL)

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


def devtools(w, method, **params):
    """Príkaz pre vývojárske rozhranie WebView2. Vie do stránky pustiť skutočné súbory bez ovládania myši a pracovnej plochy."""
    from System import Action, String
    from System.Threading.Tasks import Task
    done, out = threading.Event(), []

    def go():
        def end(task):
            out.append(None if task.IsFaulted else task.Result)
            done.set()
        w.native.webview.CoreWebView2.CallDevToolsProtocolMethodAsync(method, json.dumps(params)).ContinueWith(Action[Task[String]](end))
    w.native.Invoke(Action(go))
    return done.wait(10) and out[0] is not None


def news(w, js, until):
    """Pustenie súborov, texty, náhľady, hľadanie a QR kód, s náhradou za rýchly režim."""
    node = CTL.node = Node()
    CTL._fast_sig = ("Doma", "127.0.0.1", None, 1)
    CTL.cfg.enabled = True
    webview.dom._dnd_state["num_listeners"] = 1          # to isté robí App
    opened, clip = [], []
    app.webbrowser.open = opened.append
    core.clipboard_set, core.clipboard_get = clip.append, lambda *a: (clip.append("citane"), "zo schranky")[1]
    (DATA / "Zložka").mkdir(parents=True)
    (DATA / "a%20b č.txt").write_text("x")
    home = js("location.href")
    js("window.TOASTS = []; toast = ((o) => (m) => { TOASTS.push(m); o(m); })(toast); 1")
    check("okno: prepojene zariadenia", until("rows.length === 4 && document.querySelectorAll('#devices [data-dev]').length === 4"))

    def drag(where, *steps):
        """where = výraz so súradnicami [x, y] v okne"""
        x, y = js(where)
        data = {"items": [], "files": [str(DATA / "a%20b č.txt"), str(DATA / "Zložka")], "dragOperationsMask": 1}
        return all(devtools(w, "Input.dispatchDragEvent", type=t, x=x, y=y, data=data) for t in steps or ("dragEnter", "dragOver", "drop"))

    def box(css):
        return f"(() => {{ const r = document.querySelector({json.dumps(css)}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + Math.min(r.height / 2, 30)]; }})()"

    def sent(what, sec=6):
        end = time.time() + sec
        while time.time() < end:
            if what in node.log:
                return True
            time.sleep(.05)
        return False
    both, card = ["Zložka", "a%20b č.txt"], lambda key: f'#devices [data-peer="{key}"]'
    drag(box(card("one")), "dragEnter", "dragOver")
    check("tahanie: oznacene je prave jedno zariadenie", js("[...document.querySelectorAll('.drop')].map((e) => rows[+e.dataset.dev]?.key).join()") == "one")
    check("tahanie: napisane, kam to pojde", until("document.getElementById('aim').textContent === 'Poslať na zariadenie Jeden, priečinok Prijaté'", 5), js("document.getElementById('aim').textContent"))
    drag(box("#gate"), "dragOver")
    check("tahanie: mimo zariadeni nic oznacene", js("document.querySelectorAll('.drop').length") == 0)
    drag(box("#gate"), "drop")
    check("tahanie: po pusteni mimo skonci", until("!document.body.classList.contains('dragging')", 4))
    check("pustenie mimo nic neposle a nic neotvori", not node.log and js("location.href") == home and not opened, node.log)
    drag(box(card("one")))
    check("jediny priecinok: subor aj zlozka sa poslu", sent(("upload", "one", both, "Prijaté")), node.log)
    drag(box(card("none")))
    check("ziadny priecinok: povie to", until("TOASTS.at(-1)?.includes('nezdieľa žiadny priečinok, ktorý prijíma súbory')", 5), js("TOASTS.at(-1)"))
    drag(box(card("off")))
    check("offline: povie to", until("TOASTS.at(-1) === 'Vypnuty je offline'", 5), js("TOASTS.at(-1)"))
    drag(box(card("two")))
    check("viac priecinkov: vyber", until("document.getElementById('send').open && document.querySelectorAll('[data-sendfolder]').length === 2", 5))
    js("document.querySelector('[data-sendfolder=\"1\"]').click()")
    check("vyber: klik hned po zobrazeni sa neberie", len(node.log) == 1, node.log)
    time.sleep(.6)
    js("document.querySelector('[data-sendfolder=\"1\"]').click()")
    check("vyber: posle do zvoleneho", sent(("upload", "two", both, "Prijaté")) and until("!document.getElementById('send').open", 5), node.log)
    drag(box(card("two")))
    check("vyber: pamata si poslednu volbu", until("document.querySelector('[data-last] b')?.textContent === 'Prijaté' && document.activeElement?.dataset.sendfolder === '1'", 5))
    js("document.querySelector('[data-sendclose]').click()")
    check("vyber: zrusenie nic neposle", until("!document.getElementById('send').open", 5) and len(node.log) == 2 and not CTL.parcels.items, node.log)

    CTL.parcels.add([str(DATA / "Zložka")], offer=True)
    js("pull(); 1")
    check("Prieskumnik: okno sa spyta kam", until("document.getElementById('sendTitle')?.textContent === 'Kam poslať?' && document.getElementById('send').innerText.includes('Zložka')", 5) and len(node.log) == 2)
    time.sleep(.6)
    js("document.querySelector('[data-senddev=\"off\"]').click()")
    check("Prieskumnik: offline zariadenie povie preco", until("document.querySelector('#send .err').textContent === 'Zariadenie nie je dostupné'", 5))
    js("document.querySelector('[data-senddev=\"one\"]').click()")
    check("Prieskumnik: po kliknuti posle", sent(("upload", "one", ["Zložka"], "Prijaté")) and until("!document.getElementById('send').open", 5), node.log)

    js("openPeer('one')")
    check("panel: hladanie a text", until("!!document.getElementById('findText') && !!document.querySelector('#devTools [data-note]')", 5))
    js("browse('Foto'); 1")
    until("peer.items?.length === 200", 5)
    for _ in range(20):                       # skryté okno samo nekreslí a stránka by nezistila, čo je vidno; snímka kreslenie vynúti
        shot = devtools(w, "Page.captureScreenshot", format="jpeg", quality=10)
        if js("document.querySelectorAll('.pic img').length >= 3"):
            break
    check("nahlady: viditelne riadky", js("document.querySelectorAll('.pic img').length >= 3"), (shot, js("Thumbs.stats()")))
    time.sleep(.5)
    check("nahlady: len viditelne a najviac jeden naraz", len(node.thumbs) < 60 and node.most == 1, (len(node.thumbs), node.most))
    check("nahlady: co nie je JPEG, ostane bez obrazka", js("""(() => { const r = [...document.querySelectorAll('.file')].find((e) => e.textContent.includes('IMG_001')); return !r.querySelector('img') && ![...document.querySelectorAll('.file')].find((e) => e.textContent.includes('IMG_002')).querySelector('img') && [...document.querySelectorAll('.pic img')].every((i) => i.src.startsWith('data:image/jpeg;base64,') && i.naturalWidth); })()"""))
    js("document.getElementById('panel-dev').scrollTop = 4000; 1")
    time.sleep(.1)
    js("browse('Prijaté')")
    time.sleep(.3)
    n = len(node.thumbs)
    time.sleep(.5)
    check("nahlady: po odchode z priecinka sa uz nepyta", len(node.thumbs) == n and js("Thumbs.stats().queue") == 0)
    drag(box("#panel-dev h2"), "dragEnter", "dragOver")
    check("tahanie: cielom je panel", js("[...document.querySelectorAll('.drop')].map((e) => e.id).join()") == "panel-dev")
    js("browse('Prijaté/Sub')")
    until("peer.items", 5)
    drag(box("#panel-dev h2"))
    check("panel: posle do otvoreneho priecinka", sent(("upload", "one", both, "Prijaté/Sub")), node.log)

    js("browse('').then(() => { const i = document.getElementById('findText'); i.value = 'more'; i.dispatchEvent(new InputEvent('input', { bubbles: true })); }); 1")
    check("hladanie: vysledky s priecinkom", until("document.querySelectorAll('[data-goto]').length === 3", 6) and js("document.querySelector('[data-goto] span').textContent") == "Foto / Leto", node.log[-1])
    check("hladanie: neuplne vysledky", js("document.getElementById('devList').innerText.includes('Nie sú tu všetky výsledky')"))
    js("['a', 'b', 'c', 'd', 'more'].forEach((x) => findIn(x)); 1")
    ok = until("peer.hits.text === 'more' && document.querySelectorAll('[data-goto]').length === 3", 6)
    asked = [x[2] for x in node.log if x[0] == "find"]
    check("hladanie: bezi jedno naraz a preskoci, co uz neplati", ok and node.wide == 1 and asked == ["more", "a", "more"], (asked, node.wide))
    js("document.querySelector('[data-pick=\"1\"]').click(); api.download = async (fp, paths) => { window.GOT = paths; return {}; }; document.querySelector('[data-get]').click()")
    check("hladanie: vybrane sa daju stiahnut", until("window.GOT?.join() === 'Prijaté/Zmluva.pdf'", 4), js("window.GOT"))
    js("document.querySelector('[data-goto=\"1\"]').click()")
    check("hladanie: klik otvori priecinok so suborom", until("peer.path === 'Prijaté' && peer.items && document.activeElement?.innerText.includes('Zmluva.pdf')", 5), js("peer.path"))

    js("document.querySelector('[data-note]').click()")
    check("text: schranka sa bez kliknutia necita", js("!!document.getElementById('noteText')") and not clip)
    js("document.querySelector('[data-notepaste]').click()")
    check("text: vlozenie zo schranky", until("document.getElementById('noteText').value === 'zo schranky'", 5) and clip == ["citane"])
    js("render(state); document.querySelector('[data-notesend]').click()")
    check("text: poslany", sent(("note", "one", "zo schranky")) and until("!document.getElementById('noteText')", 5), node.log[-1])
    js("panel(null)")
    CTL._on_fast_event("note", {"fp": "one", "name": "<b>Jeden", "text": "Pozri <img src=x onerror=window.PWN=1> https://example.com/a?b=1"})
    js("pull(); 1")
    check("prijaty text: karta", until("!document.getElementById('inbox').hidden", 5) and js("document.querySelector('#inbox .text').textContent").startswith("Pozri <img src=x") and js("document.querySelector('#inbox .to').innerText").endswith("https://example.com/a?b=1\nOtvoriť"), js("document.getElementById('inbox').innerText"))
    check("prijaty text: nic sa neotvorilo ani neskopirovalo", not opened and clip == ["citane"])
    js("document.querySelector('[data-notelink]').click(); document.querySelector('[data-notecopy]').click()")
    check("prijaty text: otvorit a kopirovat az po kliknuti", until("TOASTS.at(-1) === 'Text skopírovaný'", 5) and opened == ["https://example.com/a?b=1"] and clip[1:] == ["Pozri <img src=x onerror=window.PWN=1> https://example.com/a?b=1"], (opened, clip))
    js("document.querySelector('[data-noteclose]').click()")
    check("prijaty text: zavriet", until("document.getElementById('inbox').hidden", 5) and not CTL.notes.items)
    check("cudzi text ostal textom", js("!window.PWN && !document.querySelector('[onerror]')"))

    js("showQr(); 1")
    check("QR: kod a odpocet", until("!!document.querySelector('#pair .qr svg') && /^Platí ešte 1\\d\\d s$/.test(document.getElementById('qrLeft').textContent)", 5), js("document.getElementById('qrLeft')?.textContent"))
    js("onShown(false)")
    check("QR: schovane okno ho zrusi", until("!document.getElementById('pair').open", 5) and sent(("qr_stop",)))
    js("onShown(true); showQr(); 1")
    until("document.getElementById('pair').open", 5)
    CTL._on_fast_event("paired", {"fp": "one", "name": "Jeden"})
    js("pull(); 1")
    check("QR: po prepojeni sa zavrie sam", until("!document.getElementById('pair').open && TOASTS.at(-1) === 'Jeden je prepojené'", 5))
    time.sleep(.5)
    js("showQr(); 1")
    until("!!qr", 5)
    node.qr_live = lambda: False                 # kód sa použil zlým dôkazom, prepojenie neprišlo
    check("QR: mrtvy kod neostane na obrazovke", until("!document.getElementById('pair').open && TOASTS.at(-1).startsWith('Kód už neplatí, môžeš')", 6), js("TOASTS.at(-1)"))
    del node.qr_live
    time.sleep(.5)
    js("showQr(); 1")
    until("!!qr", 5)
    js("qr.until = performance.now() + 100; 1")
    check("QR: po case sa zavrie sam", until("!document.getElementById('pair').open && !qr", 5))

    js("set3 = 1; call('set_view3d', true)")
    if until("Space.on", 8):
        js("Space.advance(6); 1")
        spot = """(() => { Space.advance(1); const c = document.getElementById('gl').getBoundingClientRect(); for (let y = 0; y < c.height; y += 6) for (let x = 0; x < c.width; x += 6) if (document.elementFromPoint(c.x + x, c.y + y)?.id === 'gl' && Space.at(c.x + x, c.y + y)?.[1] === 'one') return [c.x + x, c.y + y]; return [0, 0]; })()"""
        drag(spot, "dragEnter", "dragOver")
        check("3D: oznacene zariadenie", js("[...document.querySelectorAll('.tag.drop')].map((e) => e.dataset.peer).join()") == "one")
        n = len(node.log)
        drag(spot)
        time.sleep(1.5)
        check("3D: pustenie na zariadenie posle", ("upload", "one", both, "Prijaté") in node.log[n:], node.log[n:])
        js("call('set_view3d', false)")
    else:
        check("3D: grafika nie je, pustenie sa neskusalo", js("Space.broken"))
    check("stranka ostala na mieste", js("location.href") == home and not webview.dom._dnd_state["paths"])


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
        news(w, js, until)
    except Exception as e:  # noqa: BLE001
        check("beh", False, repr(e))
    w.destroy()


threading.Timer(170, lambda: (print("ZLE  neskoncilo vcas", flush=True), os._exit(2))).start()
API = Api()
window = webview.create_window("wfs-test", url=str(UI / "ui" / "index.html"), js_api=API, hidden=True)
API._window = window
webview.start(run, window)
print("CHYBY:", len(BAD), flush=True)
os._exit(bool(BAD))
