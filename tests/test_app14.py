"""Novinky okna vo verzii 1.4: súbory pustené do okna a z Prieskumníka, texty, náhľady, hľadanie, QR kód a nová verzia.
Skutočnej ponuky Poslať do, registra, schránky ani internetu sa nedotkne. Spustenie: python tests/test_app14.py"""
import http.server
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
TMP = Path(tempfile.mkdtemp(prefix="wfs-app14-", dir=os.environ.get("WFS_TEST_DIR")))
os.environ["WIFISHARE_HOME"] = str(TMP / "home")
os.environ.pop("WIFISHARE_SENDTO", None)
SRC = Path(__file__).resolve().parents[1] / "wifishare"
sys.path.insert(0, str(SRC))
import app  # noqa: E402
import core  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty
import update  # noqa: E402

logging.getLogger().addHandler(logging.NullHandler())
FP, SECRET = "ab" * 32, "TAJNY-TEXT-7731"


class FastError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class FakeNode:
    def __init__(self, home=None, name="", on_event=lambda kind, data: None):
        self.on_event, self.running, self.error, self.log = on_event, False, None, []
        self.look, self.share_look, self.jpeg, self.fail = {}, True, b"\xff\xd8\xff\xe0abc", None

    def start(self, *a, **k): self.running = True
    def stop(self): self.running = False
    def set_shares(self, shares): pass
    def set_look(self, look): pass
    def paired(self): return [{"fp": FP, "name": "Telefón", "kind": "android", "online": True, "can": ["note", "thumb", "find", "qr"]}]
    def nearby(self): return []
    def clients(self): return []
    def transfers(self): return []
    def pairing(self): return None

    def _do(self, *what):
        self.log.append(what)
        if self.fail:
            raise FastError(self.fail)

    def upload(self, fp, sources, to): self._do("upload", fp, sources, to); return "t1"
    def note(self, fp, text): self._do("note", fp, text)
    def thumb(self, fp, path, max=256): self._do("thumb", fp, path, max); return self.jpeg
    def find(self, fp, path, text): self._do("find", fp, path, text); return {"items": [{"name": "a/b.jpg", "size": 1}], "cut": True}
    def qr_start(self): self._do("qr_start"); return {"text": f"wfs:1:192.168.0.12:2122:{'c' * 64}:{'d' * 32}", "left": 120}
    def qr_stop(self): self.log.append(("qr_stop",))


class Case(unittest.TestCase):
    def setUp(self):
        core.fast = types.SimpleNamespace(FastNode=FakeNode)
        core.firewall_rule_exists = lambda cfg: True
        core.CONFIG_PATH.unlink(missing_ok=True)
        self.ctl = core.Controller()
        self.ctl.cfg.enabled, self.ctl.cfg.ftp = True, False
        self.ctl.cfg.networks = {"Doma": {"allow": True, "folders": {}}}
        self.ctl.networks = [core.Network("Doma", "Wi-Fi", "Private", "127.0.0.1", 8)]
        self.ctl.reconcile()
        self.node, self.api = self.ctl.node, app.Api(self.ctl)
        self.dir = TMP / "data"
        shutil.rmtree(self.dir, ignore_errors=True)
        (self.dir / "Zložka").mkdir(parents=True)
        self.file = self.dir / "a%20b č.txt"
        self.file.write_text("x")
        (self.dir / "a b č.txt").write_text("iny subor")

    def wait(self, fn):
        end = time.time() + 5
        while time.time() < end:
            if fn():
                return
            time.sleep(.01)
        self.fail("čakanie vypršalo")


class Paths(Case):
    def test_only_existing_absolute(self):
        f = str(self.file)
        bad = ["a.txt", r"..\a", "C:", "C:x", "\\", "", f + "\0", r"\\.\C:\Windows", r"\\?\C:\Windows", "\\\\", r"\\s", 5, None, ["x"],
               str(self.dir / "nie je"), "file:///C:/Windows", "C:\\" + "a" * 40000]
        self.assertEqual(core.usable_paths(bad), [])
        self.assertEqual(core.usable_paths([*bad, f, f.upper(), str(self.dir)]), [f, str(self.dir)])

    def test_parcels(self):
        p = core.Parcels()
        self.assertIsNone(p.add(["C:\\nie je tu"], offer=True))
        self.assertIsNone(p.brief(p.offered))
        a = p.add([str(self.file)], offer=True)
        self.assertEqual((a["count"], a["names"]), (1, [self.file.name]))
        b = p.add([str(self.dir)], offer=True)
        self.assertIsNone(p.get(a["id"]), "nová zásielka z Prieskumníka nahradí starú")
        for _ in range(9):
            p.add([str(self.file)])
        self.assertLessEqual(len(p.items), 5)
        self.assertTrue(p.get(b["id"]), "ponúknutá ostane")
        p.drop(b["id"])
        self.assertIsNone(p.offered)
        self.assertNotIn(str(self.dir), json.dumps(a), "stránka nedostane cestu")

    def test_dropped_files(self):
        state = app.webview.dom._dnd_state
        state["paths"][:] = [(self.file.name, str(self.file)), ("Zložka", str(self.dir / "Zložka")), ("stary.txt", str(self.dir))]
        p = self.api.drop_files([self.file.name, "Zložka"])
        self.assertEqual(self.ctl.parcels.get(p["id"]), [str(self.file), str(self.dir / "Zložka")], "názov s %20 sa nezmení")
        self.assertEqual(state["paths"], [], "nič neostane na ďalšie pustenie")
        self.assertIsNone(self.ctl.state()["parcel"], "pustené súbory sa v okne Kam poslať neponúkajú")
        self.assertEqual(self.api.drop_files(["x"]), {"error": "nofiles"})
        self.assertEqual(self.api.drop_files("x"), {"error": "nofiles"})
        self.assertEqual(self.api.send_parcel(p["id"], FP, "Prijaté/Sub"), {"id": "t1"})
        self.assertEqual(self.node.log[-1], ("upload", FP, [str(self.file), str(self.dir / "Zložka")], "Prijaté/Sub"))
        self.assertEqual(self.ctl.cfg.last_folder, {}, "podpriečinok nie je voľba zdieľaného priečinka")
        self.assertEqual(self.api.send_parcel(p["id"], FP, "Prijaté"), {"error": "nofiles"}, "zásielka platí raz")

    def test_last_folder(self):
        for to in ("Prijaté", "Hudba"):
            self.api.send_parcel(self.ctl.parcels.add([str(self.file)])["id"], FP, to)
        self.assertEqual(core.Config.load().last_folder, {FP: "Hudba"})
        self.node.fail = "offline"
        p = self.ctl.parcels.add([str(self.file)])
        self.assertEqual(self.api.send_parcel(p["id"], FP, "Prijaté"), {"error": "offline"})
        self.assertTrue(self.ctl.parcels.get(p["id"]), "po chybe sa dá skúsiť znova")
        self.node.on_event("unpaired", {"fp": FP})
        self.wait(lambda: not self.ctl.cfg.last_folder)


class SecondInstance(Case):
    def ask(self, data, end=True):
        a, b = socket.socketpair()
        with a, b:
            t = threading.Thread(target=lambda: (self.try_send(a, data), end and a.shutdown(socket.SHUT_WR)))
            t.start()
            out = app.read_request(b)
            b.close()
            t.join(5)
        return out

    @staticmethod
    def try_send(s, data):
        try:
            s.sendall(data)
        except OSError:
            pass

    def test_format(self):
        ok = app.IPC_SEND + json.dumps([str(self.file)]).encode()
        self.assertEqual(self.ask(b""), [], "prázdne spojenie len ukáže okno")
        self.assertEqual(self.ask(ok), [str(self.file)])
        for bad in (b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", app.IPC_SEND, app.IPC_SEND[:5], ok[:-1], ok + b"x", b" " + ok, app.IPC_SEND + b"{}", app.IPC_SEND + b"[]",
                    app.IPC_SEND + b'"C:\\\\x"', app.IPC_SEND + b'[["C:"]]', app.IPC_SEND + b"[1]", app.IPC_SEND + b"[" * 200000, app.IPC_SEND + "[\"č\"]".encode(),
                    app.IPC_SEND + json.dumps(["C:\\a"] * (core.PATHS_MAX + 1)).encode(), app.IPC_SEND + b'["' + b"a" * (app.IPC_MAX + 10) + b'"]'):
            self.assertIsNone(self.ask(bad), bad[:40])

    def test_slow_client_is_dropped(self):
        with mock.patch.object(app, "IPC_TIME", .3):
            t = time.time()
            self.assertIsNone(self.ask(app.IPC_SEND, end=False))
            self.assertLess(time.time() - t, 2)

    def serve(self):
        """Prijímacia časť App bez okna, na vlastnom porte."""
        a = app.App.__new__(app.App)
        a.ctl, a.shown = self.ctl, []
        a.show = lambda: a.shown.append(1)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(8)
        self.addCleanup(s.close)
        threading.Thread(target=a._ipc_listen, args=(s,), daemon=True).start()
        return a, s.getsockname()

    def test_offers_but_never_sends(self):
        a, addr = self.serve()
        app.ask_running([], addr)
        self.wait(lambda: len(a.shown) == 1)
        self.assertIsNone(self.ctl.state()["parcel"])
        app.ask_running([str(self.file), str(self.dir), "nie"], addr)
        self.wait(lambda: len(a.shown) == 2)
        p = self.ctl.state()["parcel"]
        self.assertEqual((p["count"], p["names"]), (2, [self.file.name, "data"]))
        self.assertEqual(self.node.log, [], "bez kliknutia sa nič nepošle")
        with socket.create_connection(addr) as s:
            s.sendall(b"GET / HTTP/1.1\r\n\r\n")
            s.settimeout(5)
            try:
                s.recv(1)
            except OSError:
                pass
        time.sleep(.1)
        self.assertEqual(len(a.shown), 2, "stránka v prehliadači okno nevyvolá")

    def test_many_and_long_paths(self):
        a, addr = self.serve()
        long = [str(self.dir / ("č" * 200 + str(i))) for i in range(3000)]
        app.ask_running([*long, str(self.file)], addr)             # nad IPC_MAX, do príkazového riadka by sa to ani nezmestilo
        self.assertEqual((a.shown, self.ctl.state()["parcel"]), ([], None))
        most = [str(self.dir / f"{i}") for i in range(32767 // len(str(self.dir)))]        # toľko sa zmestí
        app.ask_running([*most, str(self.file)], addr)
        self.wait(lambda: a.shown)
        self.assertEqual(self.ctl.state()["parcel"]["count"], 1)
        self.ctl.parcels.drop(self.ctl.parcels.offered)
        app.ask_running([p[:3] + "x" * 32000 for p in long[:1]] + [str(self.file)], addr)
        self.wait(lambda: self.ctl.state()["parcel"])
        self.assertEqual(self.ctl.state()["parcel"]["count"], 1)

    def test_no_running_instance(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); addr = s.getsockname(); s.close()
        app.ask_running(["C:\\x"], addr)

    def test_main_passes_arguments(self):
        for argv, want in ((["x", "--send", "C:\\a", "--tray"], ["C:\\a", "--tray"]), (["x", "C:\\a"], []), (["x"], [])):
            sock = mock.Mock(); sock.bind.side_effect = OSError
            with mock.patch.object(sys, "argv", argv), mock.patch.object(app.socket, "socket", lambda: sock), mock.patch.object(app, "ask_running") as ask, \
                    mock.patch.object(app.ctypes.windll.shell32, "SetCurrentProcessExplicitAppUserModelID"), mock.patch.object(core, "setup_logging"):
                app.main()
            ask.assert_called_once_with(want)


class SendTo(Case):
    def read(self, link):
        # WScript.Shell by nestačil: cestu s písmenami mimo jazyka systému neprečíta a vráti prázdny cieľ
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $f=Get-Item -LiteralPath $env:LNK; "
                            "$l=(New-Object -ComObject Shell.Application).NameSpace($f.DirectoryName).ParseName($f.Name).GetLink; $l.Path; $l.Arguments"],
                           capture_output=True, encoding="utf-8", env=os.environ | {"LNK": str(link)}, timeout=60)
        return r.stdout.splitlines()

    def test_never_the_real_folder(self):
        self.assertEqual(core.send_to_dir(), core.HOME / "SendTo")
        with mock.patch.dict(os.environ, {"WIFISHARE_SENDTO": str(TMP / "s")}):
            self.assertEqual(core.send_to_dir(), TMP / "s")

    def test_entry(self):
        folder = TMP / "Poslať do 漢字"
        link = folder / "Patrik's WiFi Share.lnk"
        core.set_send_to(True, folder)
        target, args = self.read(link)
        self.assertEqual(Path(target).name.lower(), "pythonw.exe")
        self.assertEqual(args, f'"{SRC / "app.py"}" --send')
        exe = shutil.copy(sys.executable, TMP / "Patriks WiFi Share.exe")
        with mock.patch.object(core, "PACKAGED", True), mock.patch.object(sys, "executable", str(exe)):
            core.set_send_to(True, folder)
        target, args = self.read(link)
        self.assertEqual((os.path.realpath(target), args), (os.path.realpath(exe), "--send"))
        (folder / "cudzi.lnk").write_text("x")
        core.set_send_to(False, folder)
        core.set_send_to(False, folder)
        self.assertEqual([p.name for p in folder.iterdir()], ["cudzi.lnk"], "zmaže sa len vlastná položka")

    def test_setting(self):
        self.assertFalse(self.ctl.state()["send_to"], "zo zdrojových súborov vypnuté")
        with mock.patch.object(core, "PACKAGED", True):
            self.assertTrue(self.ctl.state()["send_to"], "v zabalenom programe zapnuté")
        link = core.HOME / "SendTo" / "Patrik's WiFi Share.lnk"
        self.assertTrue(self.api.set_send_to(True)["send_to"])
        self.assertTrue(link.exists())
        self.assertFalse(self.api.set_send_to(False)["send_to"])
        self.assertFalse(link.exists())
        with mock.patch.object(core, "PACKAGED", True):
            self.assertFalse(core.Config.load().send_to_on, "vypnuté ostane vypnuté")
        with mock.patch.object(core, "set_send_to", side_effect=OSError):
            s = self.api.set_send_to(True)
        self.assertEqual((s["failed"], s["send_to"]), ("sendto", False))


class Texts(Case):
    def test_links(self):
        f = lambda t: [(x["url"], x["host"]) for x in core.links_in(t)]
        self.assertEqual(f("https://example.com/a?b=1#c"), [("https://example.com/a?b=1#c", "example.com")])
        self.assertEqual(f("pozri (http://a.sk/x_(y)), a https://b.sk."), [("http://a.sk/x_(y)", "a.sk"), ("https://b.sk", "b.sk")])
        self.assertEqual(f("https://google.com@zly.sk/"), [("https://google.com@zly.sk/", "zly.sk")])
        self.assertEqual(f("https://аpple.com")[0][1][:4], "xn--")
        for t in ("javascript:alert(1)", "file:///C:/Windows", "ms-settings:x", "ftp://a.sk", "https://", "http://a:99999/", "xhttps://a.sk", "http://[zle", "\\\\server\\x"):
            self.assertEqual(f(t), [], t)
        self.assertEqual(len(f(" ".join(f"http://a{i}.sk" for i in range(50)))), 5)

    def test_received(self):
        told, log_out = [], []
        handler = logging.Handler(); handler.emit = lambda r: log_out.append(r.getMessage())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.ctl.on_note = told.append
        self.node.on_event("note", {"fp": FP, "name": "Tele\u202efón", "text": f"{SECRET}\r\n\x07http://a.sk/\u202e"})
        for bad in (None, 5, "", " \n", "\x00"):
            self.node.on_event("note", {"fp": FP, "name": "x", "text": bad})
        self.wait(lambda: self.ctl._events.empty() and told)
        time.sleep(.05)
        self.assertEqual(told, ["Telefón"])
        s = self.ctl.state()
        self.assertEqual([n["name"] for n in s["notes"]], ["Telefón"])
        self.assertNotIn(SECRET, json.dumps(s))
        n = s["notes"][0]["id"]
        self.assertEqual(self.api.read_note(n), {"text": f"{SECRET}\nhttp://a.sk/", "links": [{"url": "http://a.sk/", "host": "a.sk"}]})
        self.ctl.update(lambda c: None)
        for p in core.HOME.rglob("*"):
            if p.is_file():
                self.assertNotIn(SECRET.encode(), p.read_bytes(), p)
        self.assertNotIn(SECRET, "\n".join(log_out))
        with mock.patch.object(app.webbrowser, "open") as opened, mock.patch.object(core, "clipboard_set") as copied:
            for i in (1, -1, "0", True, None):
                self.api.open_note_link(n, i)
            self.api.open_note_link("x", 0)
            opened.assert_not_called()
            copied.assert_not_called()
            self.api.open_note_link(n, 0)
            opened.assert_called_once_with("http://a.sk/")
            self.api.copy_note(n)
            copied.assert_called_once_with(f"{SECRET}\nhttp://a.sk/")
        self.assertEqual(self.api.close_note(n)["notes"], [])
        self.assertEqual(self.api.read_note(n), {"error": "gone"})

    def test_tray_does_not_show_the_text(self):
        a = app.App.__new__(app.App)
        a.ctl, a.tray, a._sound = self.ctl, mock.Mock(), lambda name: None
        a._on_note("😀" * 40)
        message, title = a.tray.notify.call_args[0]
        self.assertLess(len(title.encode("utf-16-le")) // 2, 64)
        self.assertLess(len(message.encode("utf-16-le")) // 2, 256)

    def test_memory_is_bounded(self):
        for i in range(200):
            self.ctl.notes.add("x", str(i))
        self.assertEqual((len(self.ctl.notes.items), self.ctl.notes.items[-1]["text"]), (core.NOTES_KEPT, "199"))

    def test_send(self):
        self.assertEqual(self.api.send_note(FP, " a\r\nb "), {})
        self.assertEqual(self.node.log[-1], ("note", FP, " a\nb "))
        self.assertEqual(self.api.send_note(FP, "č" * 32768), {})
        n = len(self.node.log)
        self.assertEqual(self.api.send_note(FP, "č" * 32769), {"error": "toolong"})
        for t in ("", " \n", None, 5):
            self.assertEqual(self.api.send_note(FP, t), {"error": "empty"})
        self.assertEqual(len(self.node.log), n)
        self.node.fail = "busy"
        self.assertEqual(self.api.send_note(FP, "a"), {"error": "busy"})

    def test_clipboard_only_on_request(self):
        for got, want in (("a\r\nb", {"text": "a\nb"}), ("", {"error": "noclip"}), ("č" * 65537, {"error": "toolong"}), (OSError(), {"error": "clipboard"})):
            with mock.patch.object(core, "clipboard_get", side_effect=[got]):
                self.assertEqual(self.api.read_clipboard(), want)

    def test_real_clipboard_functions(self):
        """Vo vlastnej stanici okien, ktorá má vlastnú schránku; používateľovej sa nedotkne."""
        code = f"""
import ctypes, sys; sys.dont_write_bytecode = True
from ctypes import c_void_p as P, c_wchar_p as W, c_uint as N
sys.path.insert(0, {str(SRC)!r})
u = ctypes.WinDLL("user32", use_last_error=True)
u.CreateWindowStationW.restype = u.CreateDesktopW.restype = P
u.CreateWindowStationW.argtypes = [W, N, N, P]; u.CreateDesktopW.argtypes = [W, P, P, N, N, P]
u.SetProcessWindowStation.argtypes = u.SetThreadDesktop.argtypes = [P]
ws = u.CreateWindowStationW(None, 0, 0x37f, None)
if not ws or not u.SetProcessWindowStation(ws): print("BEZ STANICE"); sys.exit()
k = ctypes.WinDLL("kernel32"); k.CreateMutexW.restype = P; k.WaitForSingleObject.argtypes = [P, N]
k.WaitForSingleObject(k.CreateMutexW(None, 0, "wfs-test-clipboard"), 40000)     # stanica bez mena je jedna pre celé prihlásenie, súbežné testy by si prepisovali schránku
d = u.CreateDesktopW("wfs", None, None, 0, 0x1ff, None)
if not d or not u.SetThreadDesktop(d): print("BEZ STANICE"); sys.exit()
import core
u.OpenClipboard(None); u.EmptyClipboard(); u.CloseClipboard()       # stanicu môže mať po minulom behu otvorenú iný program
out = [core.clipboard_get()]
for t in ("Ahoj", "Žltý kôň\\n😀 漢字", "x" * 100000):
    core.clipboard_set(t); out.append(core.clipboard_get())
print(ascii([out[0], out[1], out[2], len(out[3])]))
"""
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        if "BEZ STANICE" in r.stdout:
            self.skipTest("vlastná stanica okien sa nedá vytvoriť")
        self.assertEqual(r.stdout.strip(), ascii(["", "Ahoj", "Žltý kôň\r\n😀 漢字", core.NOTE_MAX + 1]), r.stderr)


class ThumbsFindQr(Case):
    def test_thumb(self):
        r = self.api.thumb(FP, "a.jpg")
        self.assertRegex(r["src"], r"^data:image/jpeg;base64,[A-Za-z0-9+/]+=*$")
        self.node.jpeg = b"<svg onload=alert(1)>"
        self.assertEqual(self.api.thumb(FP, "a.jpg"), {"error": "notfound"})
        self.node.jpeg = b"\xff\xd8\xff" + b"x" * 262144
        self.assertEqual(self.api.thumb(FP, "a.jpg"), {"error": "notfound"})
        self.node.fail = "busy"
        self.assertEqual(self.api.thumb(FP, "a.jpg"), {"error": "busy"})

    def test_find(self):
        self.assertEqual(self.api.find(FP, "A", " tatry "), {"items": [{"name": "a/b.jpg", "size": 1}], "cut": True})
        self.assertEqual(self.node.log[-1], ("find", FP, "A", "tatry"))
        self.assertEqual(self.api.find(FP, "A", "  ")["items"], [])
        self.assertEqual(len(self.node.log), 1)

    def test_qr(self):
        self.assertIsNone(self.ctl.state()["qr"])
        self.assertTrue(self.ctl.state()["fast"]["qr"])
        r = self.api.qr_start()
        self.assertEqual(r["left"], 120)
        self.assertTrue(r["svg"].startswith("<svg") and 'fill="#ffffff"' in r["svg"].replace("#fff\"", "#ffffff\"") and "<script" not in r["svg"])
        size = int(re.search(r'viewBox="0 0 (\d+) \1"', r["svg"])[1])
        self.assertEqual((size - 8 - 17) % 4, 0, "okraj štyroch bodov")
        self.assertNotIn("d" * 32, json.dumps([r, self.ctl.state()]), "tajomstvo je len v obrázku")
        self.assertEqual(self.ctl.state()["qr"], {"state": "shown"})
        self.api.qr_stop()
        self.api.qr_stop()
        self.assertEqual([c[0] for c in self.node.log], ["qr_start", "qr_stop"])
        self.assertIsNone(self.ctl.state()["qr"])

    def test_qr_ends(self):
        self.api.qr_start()
        self.node.on_event("paired", {"fp": FP, "name": "Tablet"})
        self.wait(lambda: self.ctl.state()["qr"] == {"state": "paired", "name": "Tablet"})
        self.assertEqual(self.node.log[-1], ("qr_stop",))
        self.api.qr_stop()
        self.api.qr_start()
        self.ctl._qr["until"] = 0
        self.assertIsNone(self.ctl.state()["qr"], "po čase už neplatí")
        self.api.qr_start()
        a = app.App.__new__(app.App)
        a.api, a.window = self.api, mock.Mock()
        a._tell_shown(False)
        self.assertEqual(self.node.log[-1], ("qr_stop",), "schované okno kód zruší")
        self.api.qr_start()
        self.ctl.update(lambda c: setattr(c, "enabled", False))
        self.assertIsNone(self.ctl.state()["qr"])
        self.assertEqual(self.api.qr_start(), {"error": "off"})

    def test_used_code(self):
        live = [True]
        self.node.qr_live = lambda: live[0]
        self.api.qr_start()
        self.assertEqual(self.ctl.state()["qr"], {"state": "shown"})
        live[0] = False
        self.assertEqual(self.ctl.state()["qr"], {"state": "shown"}, "prepojenie sa ohlási až chvíľu po použití")
        self.ctl._qr["used"] -= 2
        self.assertEqual(self.ctl.state()["qr"], {"state": "dead"})
        self.api.qr_stop()
        live[0] = True
        self.api.qr_start()
        self.assertEqual(self.ctl.state()["qr"], {"state": "shown"})

    def test_old_engine_offers_nothing(self):
        with mock.patch.object(FakeNode, "qr_start", create=True):
            del FakeNode.qr_start
            self.assertFalse(self.ctl.state()["fast"]["qr"])


class Server(http.server.BaseHTTPRequestHandler):
    seen, reply = [], (200, {}, b"{}")

    def do_GET(self):
        Server.seen.append((self.path, dict(self.headers)))
        code, headers, body = Server.reply
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *a): pass


class Update(Case):
    def test_versions(self):
        for a, b, want in (("1.4.0", "1.3.9", True), ("1.10.0", "1.9.0", True), ("v2.0.0", "1.9.9", True), ("1.3.0", "1.3.0", False), ("1.2.9", "1.3.0", False),
                           ("1.4", "1.3.0", False), ("1.4.0-beta", "1.3.0", False), ("", "1.3.0", False), (None, "1.3.0", False), ("1.4.0", "", False), ("９.0.0", "1.0.0", False)):
            self.assertEqual(update.newer(a, b), want, (a, b))
        self.assertEqual(update.latest(b'{"tag_name":"v1.05.2","html_url":"http://zly.sk"}'), "1.5.2")
        for raw in (b'{"tag_name":"v9.0.0","draft":true}', b'{"tag_name":"v9.0.0","prerelease":true}', b"[]", b'{"tag_name":["1.2.3"]}'):
            self.assertIsNone(update.latest(raw))

    def test_fetch(self):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_port}/latest"
        Server.reply = (200, {}, b'{"tag_name":"v9.1.0"}')
        self.assertEqual(update.latest(update.fetch(url)), "9.1.0")
        headers = Server.seen[-1][1]
        self.assertEqual(headers["User-Agent"], "WiFi-Share")
        self.assertLessEqual(set(headers), {"User-Agent", "Accept", "Accept-Encoding", "Host", "Connection"})
        for reply in ((302, {"Location": url + "2"}, b""), (200, {}, b"x" * (update.LIMIT + 1)), (500, {}, b"")):
            Server.reply, before = reply, len(Server.seen)
            with self.assertRaises(Exception):
                update.fetch(url)
            self.assertEqual(len(Server.seen), before + 1, "presmerovanie sa nenasleduje")

    def test_addresses_are_fixed(self):
        self.assertEqual(update.ASK, "https://api.github.com/repos/patrikporuban/patriks-wifi-share/releases/latest")
        with mock.patch.object(app.webbrowser, "open") as opened:
            self.api.open_release()
        opened.assert_called_once_with("https://github.com/patrikporuban/patriks-wifi-share/releases/latest")

    def test_once_a_day(self):
        now, asked = [1_800_000_000], []
        def ask():
            asked.append(1)
            if len(asked) == 2:
                raise OSError
            return b'{"tag_name":"v9.0.0"}'
        make = lambda own="1.3.0", packaged=True: update.Checker(self.ctl, own, packaged, ask, lambda: now[0])
        self.assertFalse(make(packaged=False).step(), "zo zdrojových súborov sa nepýta")
        self.assertFalse(make(own="").step(), "bez čísla verzie sa nepýta")
        c = make()
        self.assertTrue(c.step())
        self.assertFalse(c.step() or make().step())
        with mock.patch.object(core, "VERSION", "1.3.0"):
            self.assertEqual(self.ctl.state()["update"], "9.0.0")
            self.assertEqual(core.Config.load().update_latest, "9.0.0")
            now[0] += 86401
            self.assertTrue(c.step())
            self.assertFalse(c.step(), "ani po chybe sa nepýta skôr")
            self.assertEqual(self.ctl.state()["update"], "9.0.0")
            self.assertIsNone(self.api.set_update_notice(False)["update"])
            now[0] += 86401
            self.assertFalse(c.step(), "vypnuté sa nepýta")
        with mock.patch.object(core, "VERSION", "9.0.0"):
            self.assertIsNone(self.api.set_update_notice(True)["update"], "po aktualizácii upozornenie zmizne")
        self.assertEqual(len(asked), 2)


class RealNodes(unittest.TestCase):
    """Okno so skutočným rýchlym režimom oproti druhému uzlu, len na 127.0.0.1."""

    def test_everything(self):
        import ipaddress
        import fast
        import ref_peer
        from PIL import Image
        core.fast = fast
        core.firewall_rule_exists = lambda cfg: True
        core.CONFIG_PATH.unlink(missing_ok=True)
        ctl = core.Controller()
        self.addCleanup(ctl.shutdown)
        ctl.cfg.enabled, ctl.cfg.ftp, ctl.cfg.discover, ctl.cfg.fast_port = True, False, False, 0
        ctl.cfg.networks, ctl.networks = {"Doma": {"allow": True, "folders": {}}}, [core.Network("Doma", "Wi-Fi", "Private", "127.0.0.1", 8)]
        ctl.reconcile()
        api = app.Api(ctl)
        base = TMP / "druhy"
        for d in ("home", "Foto", "Vklad"):
            (base / d).mkdir(parents=True)
        Image.new("RGB", (900, 600), "#336699").save(base / "Foto" / "Vysoké Tatry.jpg")
        (base / "Foto" / "zly.jpg").write_text("nie je obrazok")
        events, other = [], fast.FastNode(base / "home", "Druhý", lambda k, d: events.append((k, d)))
        other.start("127.0.0.1", ipaddress.ip_network("127.0.0.0/8"), 0, [core.Share(str(base / "Foto"), "Foto"), core.Share(str(base / "Vklad"), "Vklad", "upload")], advertise=False, discover=False)
        self.addCleanup(other.stop)

        def until(fn, sec=15):
            end = time.time() + sec
            while not fn():
                self.assertLess(time.time(), end, "čakanie vypršalo")
                time.sleep(.02)
        other.pair("127.0.0.1", ctl.node.port)
        until(lambda: all((n.pairing() or {}).get("state") == "compare" for n in (ctl.node, other)))
        for n in (ctl.node, other):
            n.answer(True, n.pairing()["code"])
        until(lambda: ctl.node.paired() and other.paired())
        until(lambda: api.browse(other.fp, "").get("items"))
        until(lambda: "find" in ctl.state()["paired"][0]["can"])
        self.assertEqual({x["name"]: x["mode"] for x in api.browse(other.fp, "")["items"]}, {"Foto": "read", "Vklad": "upload"})

        self.assertEqual(api.send_note(other.fp, "Ahoj\nhttps://a.sk"), {})
        until(lambda: [d["text"] for k, d in events if k == "note"] == ["Ahoj\nhttps://a.sk"])
        other.note(ctl.node.fp, "späť https://b.sk/x")
        until(lambda: ctl.state()["notes"])
        self.assertEqual(api.read_note(ctl.state()["notes"][0]["id"])["links"], [{"url": "https://b.sk/x", "host": "b.sk"}])

        self.assertTrue(api.thumb(other.fp, "Foto/Vysoké Tatry.jpg")["src"].startswith("data:image/jpeg;base64,/9j/"))
        self.assertEqual(api.thumb(other.fp, "Foto/zly.jpg"), {"error": "notfound"})
        r = api.find(other.fp, "", "TATRY")
        self.assertEqual(([x["name"] for x in r["items"]], r["cut"]), (["Foto/Vysoké Tatry.jpg"], False))
        self.assertEqual([x["name"] for x in api.find(other.fp, "Foto", "vysoke")["items"]], ["Vysoké Tatry.jpg"])

        (TMP / "poslat").mkdir()
        (TMP / "poslat" / "a%20b č.txt").write_text("obsah")
        sent = api.send_parcel(ctl.parcels.add([str(TMP / "poslat"), str(TMP / "poslat" / "a%20b č.txt")])["id"], other.fp, "Vklad")
        until(lambda: next(t for t in ctl.state()["transfers"] if t["id"] == sent["id"])["state"] == "done")
        self.assertEqual(sorted(str(p.relative_to(base / "Vklad")) for p in (base / "Vklad").rglob("*.txt")), ["a%20b č.txt", "poslat\\a%20b č.txt"])

        text, start = [], ctl.node.qr_start
        ctl.node.qr_start = lambda: (r := start(), text.append(r["text"]))[0]
        self.assertIn("svg", api.qr_start())
        ref_peer.pair_qr(text[0], ref_peer.Home(TMP / "skener"))
        until(lambda: (ctl.state()["qr"] or {}).get("state") == "paired")
        self.assertEqual(len(ctl.state()["paired"]), 2)
        api.qr_stop()

        api.qr_start()                          # niekto pošle zlý dôkaz: kód je použitý a okno sa to dozvie
        with self.assertRaises(Exception):
            ref_peer.pair_qr(text[1], ref_peer.Home(TMP / "zly"), proof="0" * 64)
        until(lambda: (ctl.state()["qr"] or {}).get("state") == "dead")
        self.assertEqual(len(ctl.state()["paired"]), 2)


class Settings(Case):
    def test_old_config(self):
        core.CONFIG_PATH.write_text(json.dumps({"enabled": True, "theme": "dusk", "last_folder": ["x"], "shares": []}), "utf-8")
        c = core.Config.load()
        self.assertEqual((c.theme, c.send_to, c.last_folder, c.update_notice, c.update_at, c.update_latest), ("dusk", None, {}, True, 0, ""))
        c.save()
        self.assertEqual(core.Config.load(), c)

    def test_requirements(self):
        self.assertIn("segno==", (SRC / "requirements.txt").read_text())


if __name__ == "__main__":
    try:
        ok = unittest.main(exit=False, verbosity=1).result.wasSuccessful()
    finally:
        logging.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(not ok)
