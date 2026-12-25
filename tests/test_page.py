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
os.environ["WIFISHARE_PIPE"] = f"wfs-test-{os.getpid()}"
os.environ["WIFISHARE_HOME"] = str(Path(tempfile.mkdtemp(prefix="wfs-page-", dir=os.environ.get("WFS_TEST_DIR"))) / "home")
UI = Path(__file__).resolve().parents[1] / "wifishare"
sys.path.insert(0, str(UI))
import webview  # noqa: E402

import app  # noqa: E402
import core  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty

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
        return [{"fp": k, "name": n, "kind": "windows" if k == "two" else "android", "online": k != "off", "can": can[k]} for k, n in (("one", "Jeden"), ("two", "Dva"), ("none", "Ziadny"), ("off", "Vypnuty"))]

    def nearby(self): return []
    def clients(self): return []
    def transfers(self): return []
    def pairing(self): return None
    def stop(self): pass

    def list(self, fp, path):
        if not path:
            return [{"name": n, "dir": True, "mode": m} for n, m in self.roots[fp]]
        if path == "Hudba":
            return [{"name": "<img src=x onerror=window.PWN=2>", "dir": True}, {"name": "Rock", "dir": True}, {"name": ".wfs-sync", "dir": True}, {"name": "a.mp3", "size": 1}]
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


class Sync:
    """Náhrada za jadro synchronizácie: páry sa menia len ručne z testu."""

    def __init__(self): self.pairs, self.log = [], []
    def list(self): return [dict(p) for p in self.pairs]
    def stop(self): pass

    def add(self, fp, remote, local):
        self.log.append(("add", fp, remote, local))
        self.pairs.append({"id": f"0000000{len(self.pairs)}", "fp": fp, "name": "Dva", "remote": remote, "local": local, "state": "running", "code": "", "last": 0, "counts": {}, "recent": {}, "done": 3, "total": 10,
                           "plan": None, "conflicts": [], "problems": [], "versions_local": local + "\\nie je"})
        return self.pairs[-1]["id"]

    def confirm(self, id, token):
        self.log.append(("confirm", id, token))
        p = next(p for p in self.pairs if p["id"] == id)
        if not p["plan"] or p["plan"]["token"] != token:
            return False
        p.update(plan=None, state="running")
        return True

    def pause(self, id, on): self.log.append(("pause", id, on)); next(p for p in self.pairs if p["id"] == id)["state"] = "paused" if on else "idle"
    def sync_now(self, id): self.log.append(("now", id))
    def remove(self, id): self.log.append(("remove", id)); self.pairs = [p for p in self.pairs if p["id"] != id]


def syncs(w, js, until):
    """Synchronizácia: vytvorenie, potvrdenie plánu, zoznam a zrušenie."""
    engine = CTL.sync = Sync()
    # Čaká aj ochranu pred klikom, ktorý patril niečomu pod dialógom.
    click = lambda css: (time.sleep(.45), js(f"(() => {{ const b = document.querySelector({json.dumps(css)}); b?.click(); return !!b; }})()"))[1]
    title = lambda text: until(f"document.getElementById('sync').open && document.getElementById('syncTitle')?.textContent === {json.dumps(text)}", 6)
    text = lambda: js("document.getElementById('sync').textContent")
    until("(state.sync || []).length === 0 && state.can_sync", 5)
    js("panel(null); document.getElementById('syncBtn').click()")
    check("sync: panel z hlavneho okna", until("document.getElementById('panel-sync').classList.contains('show') && !!document.querySelector('[data-syncnew]')", 5))
    click("[data-syncnew]")
    check("sync: na vyber su len pocitace s Windows", title("S ktorým počítačom?") and js("[...document.querySelectorAll('[data-qdev]')].map((e) => e.dataset.qdev).join()") == "two")
    click("[data-qdev]")
    check("sync: len priecinky, ktore sa daju menit", until("document.querySelectorAll('[data-qfolder]').length === 1", 5) and js("document.querySelector('[data-qfolder]').textContent") == "Hudba" and not js("document.querySelector('[data-quse]')"), text())
    click("[data-qfolder]")
    check("sync: podpriecinky bez .wfs-sync a cudzi nazov ostal textom", until("document.querySelectorAll('[data-qfolder]').length === 2", 5) and ".wfs-sync" not in text() and not js("window.PWN || document.querySelector('[onerror]')"), text())
    click("[data-quse]")
    check("sync: zhrnutie", until("!!document.querySelector('[data-qgo]')", 5) and all(x in text() for x in ("nič sa nezmaže", "zmazanie prenesie", "30 dní, najviac 5 GB", ".wfs-sync", "len na jednom")), text())
    click("[data-qgo]")
    check("sync: bez miestneho priecinka sa nezacne", not engine.log)
    dialogs, real = [], API._pick
    API._pick = lambda kind, **k: (dialogs.append(kind), [str(DATA / "Zložka")])[1]
    click("[data-qlocal]")
    check("sync: miestny priecinok z okna Windows", until("document.querySelector('[data-qgo]').getAttribute('aria-disabled') === 'false'", 5) and len(dialogs) == 1 and str(DATA / "Zložka") in text())
    API._pick = real
    click("[data-qgo]")
    check("sync: vytvorene", until("!document.getElementById('sync').open && state.sync.length === 1", 5) and engine.log == [("add", "two", "Hudba", str(DATA / "Zložka"))], engine.log)
    check("sync: priebeh je vidno", until("document.getElementById('syncSay').textContent === 'Synchronizujem 4 z 10'", 5), js("document.getElementById('syncSay').textContent"))

    p = engine.pairs[0]
    evil = "<img src=x onerror=window.PWN=3>.txt"
    plan = lambda token, n: {"token": token * 16, "why": ["many", "empty_local"], "files": 40, "delete_local": 0, "delete_remote": n, "replace_local": 0, "replace_remote": 1, "copy_local": 0, "copy_remote": 0, "conflicts": 0, "sample": [["remote", "delete", evil]] * 3}
    p.update(state="waiting", plan=plan("a", 30))
    check("sync: cakanie je vidno v hlavnom okne", until("document.getElementById('syncSay').textContent === 'Synchronizácia čaká na teba' && document.getElementById('syncBtn').classList.contains('ask')", 5))
    js("panel(null); onSyncBalloon(); 1")
    check("sync: klik na upozornenie ukaze plan", title("Potvrdiť zmeny?") and "Naraz sa má zmazať" in text() and "je prázdny" in text() and "a ďalšie: 28" in text(), text())
    check("sync: ziadne tlacidlo nie je predvolene", js("document.activeElement.id") == "sync")
    check("sync: cudzie nazvy v plane ostali textom", evil in text() and not js("window.PWN || document.querySelector('[onerror]')"))
    js("document.querySelector('[data-planyes]').focus(); 1")
    p["plan"] = plan("b", 31)
    check("sync: zmeneny plan sa ukaze a tlacidlo strati vyber", until("syncDlg?.plan?.token[0] === 'b' && document.getElementById('sync').textContent.includes('Toto je nový zoznam')", 6) and js("document.activeElement.id") == "sync")
    js("document.querySelector('[data-planyes]').click()")
    time.sleep(.2)
    check("sync: klik hned po zmene planu sa neberie", len(engine.log) == 1, engine.log)
    js("busy = true; 1")          # okno ešte nevie, že plán je už iný
    p["plan"] = plan("c", 32)
    click("[data-planyes]")
    check("sync: potvrdi sa len to, co bolo na obrazovke", engine.log[-1] == ("confirm", "00000000", "b" * 16) and p["plan"], engine.log[-1])
    js("busy = false; 1")
    check("sync: po odmietnuti ukaze novy plan", until("syncDlg?.plan?.token[0] === 'c'", 6))
    click("[data-planyes]")
    check("sync: potvrdene", until("!document.getElementById('sync').open", 5) and engine.log[-1] == ("confirm", "00000000", "c" * 16) and p["state"] == "running", engine.log[-1])

    p.update(state="idle", last=int(time.time()), counts={"files": 5, "problems": 1}, problems=[[evil, "busy"]], conflicts=[{"path": "a", "copy": evil, "device": "x", "at": int(time.time())}])
    until("state.sync[0].problems === 1", 5)
    click('[data-syncmore="problems"]')
    check("sync: vynechane subory s dovodom", until("document.querySelector('.odd li')?.textContent.includes('Má ho otvorený iný program')", 5))
    click('[data-syncmore="conflicts"]')
    check("sync: subory v dvoch verziach", until("document.querySelectorAll('.odd li').length === 1 && document.querySelector('.odd li').textContent.includes('dnes o')", 5) and not js("window.PWN || document.querySelector('[onerror]')"))
    click('[data-syncact="versions"]')
    check("sync: starsie verzie este nie su", until("TOASTS.at(-1) === 'Zatiaľ tu žiadne staršie verzie nie sú'", 5), js("TOASTS.at(-1)"))
    click('[data-syncact="pause"]')
    check("sync: pozastavene", until("!!document.querySelector('[data-syncact=\"resume\"]')", 5) and engine.log[-1] == ("pause", "00000000", True))
    got = js("""(() => { const s = { fast: { running: true }, status: 'on' }, off = { fast: { running: false }, status: 'off' }, p = { name: 'X', last: 1, done: 0, total: 0, problems: 0 };
      const all = ['idle', 'running', 'waiting', 'paused', 'offline'].map((state) => syncText({ ...p, state, code: '' }, s)[0]); for (const code of Object.keys(SYNC_WHY)) all.push(syncText({ ...p, state: 'error', code }, s)[0]);
      return { all, other: syncText({ ...p, state: 'error', code: 'constructor' }, s)[0], off: syncText({ ...p, state: 'idle', code: '' }, off)[0], day: [when(new Date(2026, 11, 23, 8, 5) / 1000, new Date(2026, 11, 23, 9)), when(new Date(2026, 11, 22, 23, 59) / 1000, new Date(2026, 11, 23, 0, 1)), when(new Date(2025, 0, 2, 7, 30) / 1000, new Date(2026, 11, 23))] }; })()""")
    check("sync: kazdy stav a kod ma vlastne slova", len(set(got["all"])) == len(got["all"]) and all(got["all"]) and "o chvíľu" in got["other"] and "vypnuté" in got["off"], got["all"])
    check("sync: miestny cas", got["day"] == ["dnes o 8:05", "včera o 23:59", "2. 1. 2025 o 7:30"], got["day"])

    js("panel(null); openPeer('two'); 1")
    until("!!document.querySelector('[data-leave]')", 5)
    click("[data-leave]")
    check("sync: zrusenie prepojenia ju spomenie", until("document.getElementById('devLeave').textContent.includes('Zastaví sa aj synchronizácia: Zložka')", 5), js("document.getElementById('devLeave').textContent"))
    click("[data-stay]")
    click("[data-devsync]")
    check("sync: panel zo zariadenia", until("document.getElementById('panel-sync').classList.contains('show') && !peer", 5))
    click('[data-syncact="leave"]')
    check("sync: otazka pred zrusenim", js("document.querySelector('.rmtext').textContent.includes('ostanú na oboch počítačoch') && document.activeElement.dataset.syncact") == "stay" and engine.log[-1][0] != "remove")
    click('[data-syncact="remove"]')
    check("sync: zrusene", until("state.sync.length === 0", 5) and engine.log[-1] == ("remove", "00000000"), engine.log[-1])
    js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); 1")
    check("sync: Escape zavrie panel", until("!document.querySelector('.panel.show')", 5))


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
    return ok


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


def langs(js, until):
    """Jazyk: okno sa načíta znova, ostane v Nastaveniach a appka ho ďalej počúva."""
    for code, title, version, net in (("en", "Settings", "Version 9.8.7", "Networks"), ("cs", "Nastavení", "Verze 9.8.7", "Sítě"), ("sk", "Nastavenia", "Verzia 9.8.7", "Siete")):
        js(f"document.querySelector('[data-lang={code}]').click()")
        check(f"jazyk {code}: okno prelozene", until(f"document.documentElement.lang === '{code}' && document.getElementById('ver')?.textContent === '{version}' && document.getElementById('panel-set').classList.contains('show')", 20),
              js("[document.documentElement.lang, document.getElementById('ver')?.textContent]"))
        check(f"jazyk {code}: ulozeny", CTL.cfg.language == code == app.lang.code and json.loads(core.CONFIG_PATH.read_text("utf-8"))["language"] == code, CTL.cfg.language)
        check(f"jazyk {code}: nadpis a tlacidla", title in js("document.querySelector('#panel-set h2').textContent") and js("document.querySelector('[data-panel=net]').textContent") == net)
        check(f"jazyk {code}: nic bez prekladu", js("[...UNKNOWN]") == [], js("[...UNKNOWN]"))
        before = CTL.cfg.discover
        js("document.getElementById('disc').click()")
        check(f"jazyk {code}: prepinace funguju", until(f"document.getElementById('disc').getAttribute('aria-checked') === '{str(not before).lower()}'", 8) and CTL.cfg.discover != before)
    check("jazyk: neznamy sa neprijme", not js("(async () => { window.LR = await api.set_language('de'); })()") and until("window.LR === false", 8) and CTL.cfg.language == "sk")


def phone_scene():
    """Tá istá 3D scéna v stránke telefónu: nakreslí sa a všetky slová má od appky."""
    assets = UI.parent / "android/app/src/main/assets"
    html = (assets / "space.html").read_text("utf-8").replace("{{nonce}}", "skuska").replace("{{space}}", (UI / "ui" / "space.js").read_text("utf-8"))
    p = webview.create_window("wfs-test-telefon", html=html, hidden=True)
    try:
        if not check("telefon 3D: stranka", p.events.loaded.wait(30)):
            return
        words = [f"slovo{i}" + (" {0}" if i == 7 else "") for i in range(9)]
        look = dict.fromkeys(("read", "write", "bg", "part", "plate", "link"), "#445566")
        state = {"status": "on", "enabled": True, "reach": True, "wide": 1.3, "calm": True, "look": look, "words": words,
                 "shares": [{"path": m, "name": "p-" + m, "mode": m, "enabled": m != "full", "exists": True} for m in ("read", "upload", "full")],
                 "devices": [], "rows": [], "paired": [], "nearby": [{"id": "x", "kind": "windows", "name": "<Stolný> {0}"}],
                 "pairing": {"state": "compare", "name": "Iný", "kind": "android"}}
        r = p.evaluate_js("""(() => { try { put(%s); if (Space.broken) return "bez grafiky"; Space.advance(1);
            return { text: [...document.querySelectorAll('.tag')].map((e) => e.textContent), label: [...document.querySelectorAll('.tag')].map((e) => e.getAttribute('aria-label')).filter(Boolean),
                     gate: document.getElementById('gate').getAttribute('aria-label') }; } catch (e) { return String(e); } })()""" % json.dumps(state))
        check("telefon 3D: slova od appky", r == "bez grafiky" or isinstance(r, dict) and {"p-readslovo1", "p-uploadslovo2", "p-fullslovo4", "<Stolný> {0}slovo6", "Inýslovo8"} <= set(r["text"])
              and "slovo7 <Stolný> {0}" in r["label"] and r["gate"] == "slovo0", r)
    finally:
        p.destroy()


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
              check(f"{mode}: kable zapojene", r["on"]["gate"] == 1 and r["on"]["links"] == 6 and r["on"]["nodes"] == 8, r["on"])
              check(f"{mode}: menovky", {"Prenos hier", "Galaxy S25", "Tablet v obývačke"} <= set(r["tags"]), r["tags"])
              check(f"{mode}: konektor sa da stlacit", r["top"] == "gate", r["top"])
              check(f"{mode}: po vypnuti rozpojene", r["off"]["gate"] == 0 and r["off"]["links"] == 0, r["off"])
              check(f"{mode}: grafika bez chyby", r["error"] == 0, f"{r['ms']:.2f} ms na krok")
            js("(() => { Space.still.force = null; const s = structuredClone(demo); s.view3d = true; render(s); document.querySelector('.tag[data-openshare]').click(); })()")
            check("3D: priecinok otvori panel", js("document.getElementById('panel-share').classList.contains('show') && !!document.querySelector('#shareBox [data-mode]')"))
        js("document.getElementById('views').children[0].click()")
        check("2D: spat", until("!Space.on && !document.getElementById('stage').classList.contains('d3')", 8))
        news(w, js, until)
        syncs(w, js, until)
        langs(js, until)
        phone_scene()
    except Exception as e:  # noqa: BLE001
        check("beh", False, repr(e))
    w.destroy()


threading.Timer(240, lambda: (print("ZLE  neskoncilo vcas", flush=True), os._exit(2))).start()
API = Api()
window = webview.create_window("wfs-test", url=str(UI / "ui" / "index.html") + "?lang=sk", js_api=API, hidden=True)
API._window = window
webview.start(run, window)
print("CHYBY:", len(BAD), flush=True)
os._exit(bool(BAD))
