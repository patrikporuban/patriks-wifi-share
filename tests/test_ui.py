"""Logika okna a riadenia rýchleho režimu s náhradou za fast.FastNode. Spustenie: python tests/test_ui.py"""
import ftplib
import json
import logging
import os
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
TMP = Path(tempfile.mkdtemp(prefix="wfs-ui-", dir=os.environ.get("WFS_TEST_DIR")))
os.environ["WIFISHARE_HOME"] = str(TMP / "home")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wifishare"))
import core  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty

logging.disable(logging.CRITICAL)
FTP_PORT, FAST_PORT = 22301, 22302
FP = "ab" * 32


class FastError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class FakeNode:
    made = []
    fail_start = None

    def __init__(self, home, name, on_event=lambda kind, data: None):
        self.name, self.on_event = name, on_event
        self.fp, self.port, self.running, self.error = "ff" * 32, None, False, None
        self.look, self.share_look = {}, True
        self.log, self._paired, self._nearby, self._clients, self._pairing, self._transfers = [], [], [], [], None, []
        FakeNode.made.append(self)

    def start(self, ip, subnet, port, shares, advertise=True, discover=True):
        self.discover = discover
        self.log.append(("start", ip, str(subnet), port, [(s.name, s.mode, s.enabled) for s in shares]))
        self.error = FakeNode.fail_start
        self.running = not self.error

    def set_shares(self, shares):
        self.log.append(("set_shares", [(s.name, s.mode, s.enabled) for s in shares]))

    def stop(self):
        self.log.append(("stop",))
        self.running = False

    def set_name(self, name):
        self.log.append(("name", name))

    def set_look(self, look):
        self.log.append(("look", look))

    def nearby(self): return self._nearby
    def paired(self): return self._paired
    def clients(self): return self._clients
    def pairing(self): return self._pairing
    def transfers(self): return self._transfers
    def pair(self, addr, port=2122): self.log.append(("pair", addr, port))
    def answer(self, ok, code=None): self.log.append(("answer", ok, code))
    def dismiss(self): self.log.append(("dismiss",))
    def unpair(self, fp): self.log.append(("unpair", fp))
    def cancel(self, tid): self.log.append(("cancel", tid))
    def retry(self, tid): self.log.append(("retry", tid))
    def clear(self, tid): self.log.append(("clear", tid))

    def list(self, fp, path):
        if fp != FP:
            raise FastError("unpaired")
        return [{"name": "Photos", "dir": True, "mode": "read"}]

    def download(self, fp, paths, dest):
        self.log.append(("download", fp, paths, dest))
        return "t1"

    def upload(self, fp, sources, to):
        self.log.append(("upload", fp, sources, to))
        return "t2"

    def calls(self, kind):
        return [c for c in self.log if c[0] == kind]


def net(name="Doma"):
    return core.Network(name, "Wi-Fi", "Private", "127.0.0.1", 8)


class Case(unittest.TestCase):
    def setUp(self):
        FakeNode.fail_start = None
        core.fast = types.SimpleNamespace(FastNode=FakeNode)
        core.firewall_rule_exists = lambda cfg: True
        core.CONFIG_PATH.unlink(missing_ok=True)
        (TMP / "a").mkdir(exist_ok=True)
        (TMP / "b").mkdir(exist_ok=True)
        self.ctl = self.make()

    def make(self):
        ctl = core.Controller()
        c = ctl.cfg
        c.enabled, c.port, c.fast_port, c.password = True, FTP_PORT, FAST_PORT, "p"
        c.passive_from, c.passive_to = 22310, 22330
        c.networks = {"Doma": {"allow": True, "folders": {}}}
        c.shares = [core.Share(str(TMP / "a"), "A"), core.Share(str(TMP / "b"), "B", "upload")]
        ctl.networks = [net()]
        self.addCleanup(lambda: (ctl.srv.stop(), core.build_root([])))
        return ctl

    @property
    def node(self):
        return self.ctl.node

    def wait(self, fn):
        end = time.time() + 3
        while time.time() < end:
            if fn():
                return
            time.sleep(0.01)
        self.fail("čakanie vypršalo")


class Lifecycle(Case):
    def test_discovery_switch(self):
        self.ctl.reconcile()
        self.assertTrue(self.node.discover, "predvolene sa hľadá")
        before = len(self.node.calls("start"))
        self.ctl.update(lambda c: setattr(c, "discover", False))
        self.assertFalse(self.node.discover)
        self.assertTrue(self.ctl.fast_running, "bez hľadania zdieľanie beží ďalej")
        self.assertIsNone(self.ctl.pair_address("127.0.0.2"), "ručne zadaná adresa funguje")
        self.ctl.update(lambda c: setattr(c, "discover", True))
        self.assertTrue(self.node.discover)
        self.assertEqual(len(self.node.calls("start")), before + 2)

    def test_runs_only_in_allowed_network(self):
        self.ctl.networks = [net("Vlak")]
        self.ctl.reconcile()
        self.assertEqual(self.node.log, [])
        self.ctl.networks = [net()]
        self.ctl.reconcile()
        self.assertEqual(self.node.calls("start"),
                         [("start", "127.0.0.1", "127.0.0.0/8", FAST_PORT, [("A", "read", True), ("B", "upload", True)])])
        self.assertTrue(self.ctl.srv.running and self.ctl.fast_running)
        self.ctl.reconcile()
        self.assertEqual(len(self.node.log), 1, "bez zmeny sa nič nereštartuje")
        self.ctl.networks = [net("Vlak")]
        self.ctl.reconcile()
        self.assertEqual(self.node.log[-1], ("stop",))
        self.assertFalse(self.ctl.fast_running)
        self.assertEqual(self.ctl.state()["status"], "paused")

    def test_switch_off_and_shutdown(self):
        self.ctl.reconcile()
        self.ctl.update(lambda c: setattr(c, "enabled", False))
        self.assertFalse(self.node.running)
        self.ctl.update(lambda c: setattr(c, "enabled", True))
        self.ctl.shutdown()
        self.assertFalse(self.node.running)
        self.ctl.reconcile()
        self.assertFalse(self.node.running or self.ctl.srv.running, "po ukončení sa už nič nespustí")
        self.assertTrue(core.Config.load().enabled)

    def test_share_change_keeps_connections(self):
        self.ctl.reconcile()
        self.ctl.update(lambda c: setattr(c.shares[0], "mode", "full"))
        self.ctl.update(lambda c: c.networks["Doma"]["folders"].update({str(TMP / "b"): "off"}))
        self.assertEqual(len(self.node.calls("start")), 1)
        self.assertEqual(self.node.calls("set_shares")[-1], ("set_shares", [("A", "full", True), ("B", "upload", False)]))

    def test_other_network_address_or_port_restarts(self):
        self.ctl.reconcile()
        self.ctl.networks = [core.Network("Doma", "Wi-Fi", "Private", "127.0.0.2", 8)]
        self.ctl.reconcile()
        self.assertEqual(self.node.calls("start")[-1][1], "127.0.0.2")

    def test_ftp_off(self):
        self.ctl.reconcile()
        self.ctl.update(lambda c: setattr(c, "ftp", False))
        s = self.ctl.state()
        self.assertFalse(self.ctl.srv.running)
        self.assertEqual((s["status"], s["network"], s["url"], s["ftp"]), ("on", "Doma", None, False))
        self.assertEqual(len(self.node.calls("start")), 1)
        self.ctl.update(lambda c: setattr(c, "ftp", True))
        self.assertTrue(self.ctl.srv.running)

    def test_port_in_use_keeps_ftp_and_retries(self):
        FakeNode.fail_start = "Port sa nedá použiť"
        self.ctl.reconcile()
        s = self.ctl.state()
        self.assertEqual((s["status"], s["fast"]["running"], s["fast"]["error"]), ("on", False, "Port sa nedá použiť"))
        self.ctl.reconcile()
        self.assertEqual(len(self.node.calls("start")), 1)
        FakeNode.fail_start, self.ctl._fast_retry = None, 0
        self.ctl.reconcile()
        self.assertTrue(self.ctl.state()["fast"]["running"])
        self.assertIsNone(self.ctl.state()["fast"]["error"])

    def test_ftp_alone_when_fast_is_missing_or_broken(self):
        class Broken:
            def __init__(self, *a): raise RuntimeError("x")

        class RaisesLater(FakeNode):
            def start(self, *a, **k): raise RuntimeError("x")
            def paired(self): raise RuntimeError("x")

        for module in (None, types.SimpleNamespace(FastNode=Broken), types.SimpleNamespace(FastNode=RaisesLater)):
            with self.subTest(module=module):
                core.fast = module
                ctl = self.make()
                ctl.reconcile()
                s = ctl.state()
                self.assertEqual((s["status"], s["paired"], s["pairing"], s["fast"]["running"]), ("on", [], None, False))
                self.assertTrue(s["fast"]["error"])
                f = ftplib.FTP_TLS(timeout=5)
                f.connect("127.0.0.1", FTP_PORT)
                f.login("share", "p"); f.prot_p()
                self.assertEqual(sorted(f.nlst()), ["A", "B"])
                f.quit()
                self.assertEqual(ctl.pair_address("127.0.0.5"), "off")
                ctl.set_look("theme", "dusk")
                ctl.set_device_name("X")
                ctl.shutdown()


class State(Case):
    def test_devices_merged(self):
        self.ctl.reconcile()
        base = {"file": None, "share": None, "direction": None, "percent": None, "active": False}
        self.node._clients = [base | {"fp": FP, "name": "Tele\u202efón\n", "kind": "android", "ip": "192.168.0.5"}]
        self.ctl.srv.clients.list = lambda names: [
            base | {"ip": "192.168.0.5", "name": "x", "active": True, "file": "a.zip", "direction": "down"},
            base | {"ip": "192.168.0.6", "name": "PC"}]
        d = self.ctl.state()["devices"]
        self.assertEqual([(x["name"], x["fast"], x["active"], x["file"]) for x in d],
                         [("PC", False, False, None), ("Telefón", True, True, "a.zip")])

    def test_nearby_hides_paired_and_offline_after_stop(self):
        self.ctl.reconcile()
        self.node._paired = [{"fp": FP, "name": "T", "kind": "android", "online": True, "addr": "127.0.0.5", "paired_at": 1}]
        self.node._nearby = [{"id": FP[:16], "name": "T", "fp": FP, "addr": "127.0.0.5", "port": 2122, "kind": "android"},
                             {"id": "n1", "name": "", "fp": None, "addr": "127.0.0.6", "port": 2130, "kind": "windows"}]
        self.node._pairing = {"name": "Z", "incoming": True, "state": "compare", "code": "012 345", "error": None, "kind": "android"}
        s = self.ctl.state()
        self.assertEqual([d["name"] for d in s["nearby"]], ["127.0.0.6"])
        self.assertEqual(s["pairing"]["code"], "012 345")
        self.ctl.networks = []
        self.ctl.reconcile()
        s = self.ctl.state()
        self.assertEqual((s["nearby"], s["pairing"], [d["online"] for d in s["paired"]]), ([], None, [False]))
        json.dumps(s)

    def test_pairing_targets(self):
        self.assertEqual(self.ctl.pair_with("n1"), "off")
        self.ctl.reconcile()
        self.node._nearby = [{"id": "n1", "name": "N", "fp": None, "addr": "127.0.0.6", "port": 2130, "kind": "windows"}]
        self.assertIsNone(self.ctl.pair_with("n1"))
        self.assertEqual(self.ctl.pair_with("n2"), "gone")
        for text, want in ((" 127.0.0.7 ", None), ("127.0.0.7:2200", None), ("127.0.0.7:0", "badaddress"),
                           ("127.0.0.7:70000", "badaddress"), ("127.0.0.256", "badaddress"), ("pc.local", "badaddress"), ("", "badaddress"),
                           ("8.8.8.8", "outside"), (f"127.0.0.1:{FAST_PORT}", "self")):
            self.assertEqual(self.ctl.pair_address(text), want, text)
        self.assertEqual(self.node.calls("pair"), [("pair", "127.0.0.6", 2130), ("pair", "127.0.0.7", 2122), ("pair", "127.0.0.7", 2200)])


class Look(Case):
    def test_adopts_only_newer_valid(self):
        now = int(time.time())
        cfg = self.ctl.cfg
        adopt = lambda **k: self.ctl._on_fast_event("look", k)
        adopt(theme="dusk", background="waves", sounds=False, at=now)
        self.assertEqual((cfg.theme, cfg.background, cfg.sounds, cfg.look_at), ("dusk", "waves", False, now))
        adopt(theme="forest", at=now - 1)
        adopt(theme="forest", at=now + 90000)
        adopt(theme="forest", at="9")
        adopt(theme="forest")
        self.assertEqual(cfg.theme, "dusk")
        adopt(theme="<b>", background=["dots"], sounds="yes", at=now + 1, username="zly", shares=[])
        self.assertEqual((cfg.theme, cfg.background, cfg.sounds, cfg.username, len(cfg.shares)), ("dusk", "waves", False, "share", 2))
        cfg.share_look = False
        adopt(theme="forest", at=now + 5)
        self.assertEqual(cfg.theme, "dusk")

    def test_user_change_wins_and_is_pushed(self):
        self.ctl.cfg.look_at = int(time.time()) + 500       # druhé zariadenie má hodiny napred
        self.ctl.set_look("theme", "lagoon")
        look = self.node.calls("look")[-1][1]
        self.assertEqual((look["theme"], look["at"]), ("lagoon", self.ctl.cfg.look_at))
        self.assertGreater(look["at"], time.time() + 499)
        self.ctl.set_share_look(False)
        self.assertFalse(self.node.share_look)


class Events(Case):
    def test_events(self):
        asked, done, changed = [], [], []
        self.ctl.on_pair_request = asked.append
        self.ctl.on_transfer_done = lambda: done.append(1)
        self.ctl.on_change = lambda: changed.append(1)
        self.node.on_event("activity", {"kind": "down", "text": "↓ A/x"})
        self.node.on_event("look", None)
        self.node.on_event("pair_request", {"name": "Tel\x07efón " + "x" * 80, "kind": "android"})
        self.node.on_event("transfer_done", {"state": "failed"})
        self.node.on_event("transfer_done", {"state": "done"})
        self.wait(lambda: done)
        self.assertEqual(asked, [("Telefón " + "x" * 80)[:40]])
        self.assertEqual(core.activity.list()[0]["text"], "↓ A/x")
        self.wait(lambda: len(changed) == 4)
        self.assertEqual(len(done), 1)

    def test_event_while_controller_is_locked(self):
        """Udalosť z vlákna, na ktoré čaká stop(), nesmie zablokovať riadenie."""
        self.ctl.reconcile()
        with self.ctl._lock:
            t = time.time()
            self.node.on_event("look", {"theme": "dusk", "at": 5})
            self.assertLess(time.time() - t, 0.2)
        self.wait(lambda: self.ctl.cfg.theme == "dusk")


class ConfigAndFirewall(Case):
    def test_old_config(self):
        core.CONFIG_PATH.write_text(json.dumps({"enabled": True, "port": 2122, "theme": "dusk", "shares": [{"path": "X", "name": "x", "mode": "full"}],
                                                "networks": {"Doma": {"allow": True, "folders": {}}}, "neznáme": 1}), "utf-8")
        c = core.Config.load()
        self.assertEqual((c.port, c.fast_port, c.ftp, c.share_look, c.look_at, c.theme), (2122, 2123, True, True, 0, "dusk"))
        self.assertTrue(c.device_name)
        c.save()
        self.assertEqual(core.Config.load(), c)

    def test_firewall_command(self):
        c = core.Config(port=2121, password="tajne")
        cmd = core.firewall_command(c)
        self.assertIn("localport=2121,2122,60000-60050 ", cmd)
        self.assertIn("remoteip=localsubnet", cmd)
        self.assertNotIn("tajne", cmd)

    def test_firewall_detection(self):
        c = core.Config()
        out = "Rule Name:        WiFi Share (FTP)\nLokálny port:     {}\nVzdialená IP:   LocalSubnet\nEdge traversal: No\n"
        for ports, ftp, ok in (("2121,60000-60050", True, False), ("2121,2122,60000-60050", True, True), ("2121,2122,60000-60020", True, False),
                               ("2122", True, False), ("2122", False, True), ("2121,60000-60050", False, False), ("Any", True, False), ("2000-3000,60000-60050", True, True)):
            c.ftp = ftp
            self.assertEqual(core.firewall_allows(c, out.format(ports)), ok, (ports, ftp))
        self.assertFalse(core.firewall_allows(c, ""))


class AppApi(Case):
    def setUp(self):
        super().setUp()
        import app
        self.app, self.api = app, app.Api(self.ctl)
        self.picked = None
        self.asked = []
        self.api._window = types.SimpleNamespace(create_file_dialog=lambda kind, **k: (self.asked.append((kind, k)), self.picked)[1])

    def test_look_lists_match_page(self):
        self.assertEqual(tuple(self.app.THEMES), core.THEME_IDS)

    def test_browse_and_transfers(self):
        self.assertEqual(self.api.browse(FP, ""), {"error": "off"})
        self.ctl.reconcile()
        self.assertEqual(self.api.browse(FP, "")["items"][0]["name"], "Photos")
        self.assertEqual(self.api.browse("00", ""), {"error": "unpaired"})
        self.assertEqual(self.api.download(FP, ["Photos"]), {}, "zrušený výber nič nespustí")
        self.picked = (str(TMP),)
        self.assertEqual(self.api.download(FP, ["Photos/a", "Photos/b"]), {"id": "t1"})
        self.assertEqual(self.node.calls("download"), [("download", FP, ["Photos/a", "Photos/b"], str(TMP))])
        self.picked = (str(TMP / "x"), str(TMP / "y"))
        self.assertEqual(self.api.upload(FP, "Inbox", False), {"id": "t2"})
        self.assertTrue(self.asked[-1][1]["allow_multiple"])
        self.assertEqual(self.node.calls("upload")[0][2:], ([str(TMP / "x"), str(TMP / "y")], "Inbox"))
        for act in ("cancel", "retry", "clear", "delete"):
            self.assertEqual(self.api.transfer(act, "t1"), {})
        self.assertEqual([c[0] for c in self.node.log[-3:]], ["cancel", "retry", "clear"])

    def test_pairing_needs_real_true(self):
        self.ctl.reconcile()
        for v in (True, False, 1, "true", None):
            self.api.pair_answer(v)
        self.assertEqual([c[1] for c in self.node.calls("answer")], [True, False, False, False, False])
        self.assertEqual(self.node.calls("answer")[0][2], "")          # áno bez zobrazeného kódu nič nepotvrdí
        self.api.pair_answer(True, "123 456")
        self.assertEqual(self.node.calls("answer")[-1][1:], (True, "123 456"))

    def test_settings(self):
        self.ctl.reconcile()
        self.assertEqual(self.api.set_device_name("  Môj\n počítač ")["device_name"], "Môj počítač")
        self.assertEqual(self.node.calls("name"), [("name", "Môj počítač")])
        self.assertTrue(self.api.set_device_name("")["device_name"])
        self.assertFalse(self.api.set_ftp(False)["ftp"])
        self.assertFalse(self.api.set_share_look(False)["share_look"])
        self.api.set_credentials("u", "p", FAST_PORT)
        self.assertEqual(self.ctl.cfg.port, FTP_PORT, "port rýchleho režimu sa nedá dať FTP")
        self.api.unpair(FP)
        self.assertEqual(self.node.calls("unpair"), [("unpair", FP)])

    def test_page_calls_exist(self):
        page = (Path(self.app.HERE) / "ui" / "index.html").read_text("utf-8")
        used = set(re.findall(r"\bapi\.(\w+)\(", page)) | set(re.findall(r'\bcall\("(\w+)"', page))
        self.assertEqual([n for n in sorted(used) if not hasattr(self.app.Api, n)], [])
        mock_api = page[page.index("function mockApi()"):page.index("function boot(")]
        self.assertEqual([n for n in sorted(used) if not re.search(rf"\b{n}:", mock_api)], [], "ukážka v prehliadači pozná každú funkciu")

    def test_demo_has_every_state_key(self):
        page = (Path(self.app.HERE) / "ui" / "index.html").read_text("utf-8")
        demo = page[page.index("let demo = {"):page.index("const demoFiles")]
        self.assertEqual([k for k in self.ctl.state() if not re.search(rf"\b{k}:", demo)], [])

    def test_page_uses_no_outside_address(self):
        """Okno nič nenačítava z internetu a adresu stránky s verziou otvára len app.py."""
        for name in ("index.html", "space.js"):
            text = (Path(self.app.HERE) / "ui" / name).read_text("utf-8").split("ukážka v prehliadači")[0]
            self.assertEqual(set(re.findall(r"https?://[\w.]+", text)), {"http://www.w3.org"} if name == "index.html" else set())


class MeterTest(unittest.TestCase):
    def test_rate(self):
        now = [100.0]
        with mock.patch.object(core.time, "monotonic", lambda: now[0]):
            m = core.Meter()
            self.assertIsNone(m.rate("a", 0))
            self.assertIsNone(m.rate("a", None))
            for i in range(1, 11):
                now[0] += 0.5
                r = m.rate("a", i * 5_000_000)
            self.assertAlmostEqual(r, 10_000_000, delta=100_000)
            now[0] += 0.5
            self.assertIsNone(m.rate("a", 0))              # počítadlo začalo odznova, nie záporná rýchlosť


if __name__ == "__main__":
    try:
        unittest.main(exit=False, verbosity=1)
    finally:
        core.build_root([])
        import shutil
        logging.shutdown()
        shutil.rmtree(TMP, ignore_errors=True)
