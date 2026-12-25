"""Synchronizácia priečinkov v okne: čo smie stránka, život jadra, potvrdenie plánu, upozornenie a dva skutočné uzly.
Spustenie: python tests/test_app15.py"""
import ipaddress
import json
import logging
import os
import re
import shutil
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
TMP = Path(tempfile.mkdtemp(prefix="wfs-app15-", dir=os.environ.get("WFS_TEST_DIR")))
os.environ["WIFISHARE_HOME"] = str(TMP / "home")
os.environ["WIFISHARE_PIPE"] = f"wfs-test-{os.getpid()}"
os.environ.pop("WIFISHARE_SENDTO", None)
SRC = Path(__file__).resolve().parents[1] / "wifishare"
sys.path.insert(0, str(SRC))
import app  # noqa: E402
import core  # noqa: E402
import fast  # noqa: E402
import sync  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty

LOG = []
handler = logging.Handler()
handler.emit = lambda r: LOG.append(r.getMessage() + (str(r.exc_info[1]) if r.exc_info else ""))
logging.getLogger().addHandler(handler)
logging.getLogger("wifishare").setLevel(logging.DEBUG)
PC, PHONE = "ab" * 32, "cd" * 32
TOKEN = "0123456789abcdef"
PAGE = re.sub(r'\b_\(("[^"]*")\)', r"\1", (SRC / "ui" / "index.html").read_text("utf-8"))       # bez značiek prekladu


def until(fn, sec=20, what="podmienka"):
    end = time.monotonic() + sec
    while not (got := fn()):
        if time.monotonic() > end:
            raise AssertionError(f"do {sec} s nenastalo: {what}")
        time.sleep(.02)
    return got


class FakeNode:
    def __init__(self, home=None, name="", on_event=lambda kind, data: None):
        self.home, self.name, self.on_event, self.running, self.error = home, name, on_event, False, None
        self.look, self.share_look = {}, True

    def start(self, *a, **k): self.running = True
    def stop(self): self.running = False
    def set_shares(self, shares): pass
    def paired(self): return [{"fp": PC, "name": "Práca", "kind": "windows", "online": True, "can": []}, {"fp": PHONE, "name": "Telefón", "kind": "android", "online": True, "can": []}]
    def nearby(self): return []
    def clients(self): return []
    def transfers(self): return []
    def pairing(self): return None
    def list(self, fp, path): return [{"name": "Foto", "dir": True, "mode": "full"}, {"name": ".WFS-sync", "dir": True}]
    def find(self, fp, path, text): return {"items": [{"name": n} for n in ("a/b.txt", ".wfs-sync/x/versions/b.txt", "Foto/.wfs-sync", "wfs-sync.txt")], "cut": False}


def pair(**more):
    return {"id": "11111111", "fp": PC, "name": "Práca", "remote": "Foto", "local": str(TMP / "tu"), "state": "idle", "code": "", "last": 5, "counts": {"files": 3, "folders": 1, "problems": 2},
            "recent": {}, "done": 0, "total": 0, "plan": None, "conflicts": [{"path": "a", "copy": "b", "device": "x", "at": 1}], "problems": [["TAJNE.txt", "busy"]],
            "versions_local": str(TMP / "tu" / "verzie"), "versions_remote": "Foto/.wfs-sync"} | more


def plan(token=TOKEN):
    return {"token": token, "why": ["many"], "files": 9, "delete_local": 0, "delete_remote": 8, "replace_local": 0, "replace_remote": 0, "copy_local": 0, "copy_remote": 0, "conflicts": 0, "sample": [["remote", "delete", "TAJNE.txt"]]}


class FakeEngine:
    def __init__(self, *pairs): self.pairs, self.log = list(pairs), []
    def list(self): return [dict(p) for p in self.pairs]
    def add(self, *a): self.log.append(("add", *a)); return "22222222"
    def confirm(self, id, token): self.log.append(("confirm", id, token)); return self.pairs[0]["plan"]["token"] == token
    def __getattr__(self, name): return lambda *a: self.log.append((name, *a))


def make_controller(node=FakeNode):
    core.fast = types.SimpleNamespace(FastNode=node, FastError=fast.FastError)
    core.firewall_rule_exists = lambda cfg: True
    core.CONFIG_PATH.unlink(missing_ok=True)
    shutil.rmtree(core.HOME / "sync", ignore_errors=True)
    ctl = core.Controller()
    ctl.cfg.enabled, ctl.cfg.ftp, ctl.cfg.discover, ctl.cfg.fast_port = True, False, False, 0
    ctl.cfg.networks, ctl.networks = {"Doma": {"allow": True, "folders": {}}}, [core.Network("Doma", "Wi-Fi", "Private", "127.0.0.1", 8)]
    return ctl


class Pages(unittest.TestCase):
    """Čo môže a nemôže stránka."""

    def setUp(self):
        LOG.clear()
        self.ctl = make_controller()
        self.addCleanup(self.ctl.shutdown)
        self.api = app.Api(self.ctl)
        (TMP / "tu").mkdir(exist_ok=True)

    def fake(self, *pairs):
        self.ctl.sync = FakeEngine(*pairs)
        return self.ctl.sync

    def pick(self, path):
        self.api._window = mock.Mock(create_file_dialog=lambda *a, **k: (str(path),) if path else None)
        return self.api.sync_pick()

    def test_local_folder_only_from_dialog(self):
        e = self.fake()
        self.assertEqual(self.api.sync_add(PC, "Foto", str(TMP)), {"error": "nolocal"})
        self.assertEqual(self.pick(None), {})
        got = self.pick(TMP / "tu")
        self.assertEqual(got["path"], str(TMP / "tu"))
        for wrong in (None, "", str(TMP / "tu"), got["id"][:-1], [got["id"]], 1):
            self.assertEqual(self.api.sync_add(PC, "Foto", wrong), {"error": "nolocal"})
        self.assertEqual(e.log, [])
        self.assertEqual(self.api.sync_add(PC, "Foto/Leto", got["id"]), {"id": "22222222"})
        self.assertEqual(e.log, [("add", PC, "Foto/Leto", str(TMP / "tu"))])
        self.assertEqual(self.api.sync_add(PC, "Foto", got["id"]), {"error": "nolocal"}, "výber platí raz")

    def test_only_paired_windows(self):
        e, got = self.fake(), self.pick(TMP / "tu")
        self.assertEqual(self.api.sync_add(PHONE, "Foto", got["id"]), {"error": "notpc"})
        for wrong in ("ef" * 32, None, [PC], {"a": 1}):
            self.assertEqual(self.api.sync_add(wrong, "Foto", got["id"]), {"error": "unpaired"})
        for wrong in ("", None, 5, ["Foto"], "x" * 5000):
            self.assertEqual(self.api.sync_add(PC, wrong, got["id"]), {"error": "badpath"})
        self.assertEqual(e.log, [])

    def test_real_refusals(self):
        """Dôvody, pre ktoré pár odmietne skutočné jadro, a že sa po nich dá vybrať iný priečinok."""
        add = lambda path, remote="Foto": self.api.sync_add(PC, remote, self.pick(path)["id"])
        self.assertEqual(add(core.HOME), {"error": "ownfolder"})
        self.assertEqual(add(TMP), {"error": "ownfolder"})
        self.assertEqual(add(TMP / "nie je"), {"error": "nolocal"})
        self.assertEqual(add(TMP / "tu", "Foto/.wfs-sync/x"), {"error": "badpath"})
        id = add(TMP / "tu")["id"]
        self.assertRegex(id, "^[0-9a-f]{8}$")
        (TMP / "tu" / "v").mkdir(exist_ok=True)
        self.assertEqual(add(TMP / "tu" / "v", "Iné"), {"error": "overlap"})
        self.assertEqual(self.api.sync_act("remove", id), {})
        self.assertEqual(self.ctl.state()["sync"], [])

    def test_actions(self):
        e = self.fake(pair())
        opened = []
        with mock.patch.object(app.os, "startfile", opened.append):
            for bad in (None, "", "22222222", ["11111111"], {"id": 1}, 7, "../../x"):
                for act in ("open", "pause", "remove", "now"):
                    self.assertEqual(self.api.sync_act(act, bad), {"error": "nopair"})
                self.assertEqual(self.api.sync_detail(bad), {"error": "nopair"})
                self.assertEqual(self.api.sync_confirm(bad, TOKEN), {"error": "nopair"})
            for act in ("stop", "__init__", None, ["open"], 3, {}):
                self.assertEqual(self.api.sync_act(act, "11111111"), {"error": "io"})
            self.assertEqual((e.log, opened), ([], []))
            self.assertEqual(self.api.sync_act("open", "11111111"), {})
            self.assertEqual(self.api.sync_act("versions", "11111111"), {"error": "noversions"})
            (TMP / "tu" / "verzie").mkdir()
            self.api.sync_act("versions", "11111111")
            self.assertEqual(opened, [str(TMP / "tu"), str(TMP / "tu" / "verzie")])
            e.pairs[0]["local"] = str(TMP / "nie je")
            self.assertEqual(self.api.sync_act("open", "11111111"), {"error": "nolocal"})
        for act in ("pause", "resume", "now", "remove"):
            self.assertEqual(self.api.sync_act(act, "11111111"), {})
        self.assertEqual(e.log, [("pause", "11111111", True), ("pause", "11111111", False), ("sync_now", "11111111"), ("remove", "11111111")])

    def test_confirm(self):
        e = self.fake(pair(state="waiting", plan=plan()))
        for wrong in (None, "", "x", TOKEN.upper(), TOKEN + "0", [TOKEN], 1, True):
            self.assertEqual(self.api.sync_confirm("11111111", wrong), {"error": "io"})
        self.assertEqual(e.log, [], "bez čísla plánu by jadro potvrdilo ten posledný")
        got = self.api.sync_confirm("11111111", "f" * 16)
        self.assertEqual((got["ok"], got["plan"]["token"]), (False, TOKEN), "zastarané číslo nič nepotvrdí a vráti platný plán")
        self.assertEqual(self.api.sync_confirm("11111111", TOKEN), {"ok": True})

    def test_state_is_small(self):
        self.fake(pair(state="waiting", plan=plan()), pair(id="33333333", name=""))
        a, b = self.ctl.state()["sync"]
        self.assertEqual((a["token"], a["conflicts"], a["problems"], a["files"], b["token"], b["name"]), (TOKEN, 1, 2, 3, None, "Neznáme zariadenie"))
        self.assertNotIn("TAJNE", json.dumps(self.ctl.state()), "zoznamy súborov sa posielajú len na požiadanie")
        self.assertEqual(self.api.sync_detail("11111111")["problems"], [["TAJNE.txt", "busy"]])

    def test_versions_hidden(self):
        self.ctl.reconcile()
        self.assertEqual([x["name"] for x in self.api.browse(PC, "")["items"]], ["Foto"])
        self.assertEqual([x["name"] for x in self.api.find(PC, "", "b")["items"]], ["a/b.txt", "wfs-sync.txt"])

    def test_no_names_in_log(self):
        e = self.fake(pair())
        e.sync_now = mock.Mock(side_effect=OSError(2, "chyba", "C:\\TAJNE.txt"))
        self.assertEqual(self.api.sync_act("now", "11111111"), {"error": "io"})
        self.assertFalse([x for x in LOG if "TAJNE" in x], LOG)

    def test_without_engine(self):
        self.ctl.sync = None
        self.assertEqual((self.ctl.state()["sync"], self.ctl.state()["can_sync"]), ([], False))
        self.assertEqual(self.api.sync_add(PC, "Foto", "x"), {"error": "off"})
        self.assertEqual(self.api.sync_act("now", "11111111"), {"error": "nopair"})


class Notice(unittest.TestCase):
    def setUp(self):
        self.ctl = make_controller()
        self.addCleanup(self.ctl.shutdown)
        self.told = 0
        self.ctl.on_sync_waiting = lambda: setattr(self, "told", self.told + 1)

    def news(self, *pairs):
        """Počet upozornení po tejto zmene."""
        before, done = self.told, threading.Event()
        self.ctl.sync = FakeEngine(*pairs)
        self.ctl.on_change = done.set
        self.ctl._sync_changed()
        self.assertTrue(done.wait(5))
        return self.told - before

    def test_once_per_plan(self):
        wait = lambda token, id="11111111": pair(id=id, state="waiting", plan=plan(token))
        self.assertEqual(self.news(pair()), 0)
        self.assertEqual(self.news(wait("a" * 16)), 1)
        self.assertEqual(self.news(wait("a" * 16)), 0)
        self.assertEqual(self.news(wait("b" * 16)), 0, "plán sa počas čakania len zmenil")
        self.assertEqual(self.news(wait("b" * 16), wait("a" * 16, "33333333")), 1, "iný pár")
        self.assertEqual(self.news(pair(state="running")), 0)
        self.assertEqual(self.news(wait("c" * 16)), 1, "nový plán po dokončení predošlého")
        self.ctl.SYNC_AGAIN = -1
        self.assertEqual(self.news(wait("d" * 16)), 1, "po hodine sa ozve aj zmenený plán")
        self.assertEqual(self.news(wait("d" * 16)), 0)

    def test_changes_are_merged(self):
        seen, gate = [], threading.Event()
        self.ctl.on_change = lambda: (seen.append(1), gate.wait(5))
        for _ in range(500):
            self.ctl._sync_changed()
        until(lambda: seen)
        gate.set()
        time.sleep(.2)
        self.assertLess(len(seen), 5)

    def test_tray(self):
        a = app.App.__new__(app.App)
        a.tray, a.window, a.ctl = mock.Mock(), mock.Mock(), mock.Mock()
        a.api, a._sound = mock.Mock(), lambda n: None
        a._on_sync_waiting()
        text = " ".join(a.tray.notify.call_args[0])
        self.assertIn("Synchronizácia", text)
        a._balloon_clicked()
        self.assertIn("onSyncBalloon", a.window.evaluate_js.call_args[0][0])
        a._on_note("Tel")
        a._balloon_clicked()
        self.assertNotIn("onSyncBalloon", a.window.evaluate_js.call_args[0][0], "klik na iné upozornenie synchronizáciu neotvorí")


class Texts(unittest.TestCase):
    """Okno má vlastné slová na každý stav a kód, ktoré jadro pozná."""
    ENGINE = (SRC / "sync.py").read_text("utf-8")

    def table(self, name):
        return set(re.findall(r"\b(\w+): (?=[\"`(])", re.search(rf"const {name} = {{(.*?)}};", PAGE, re.S)[1]))

    def test_states_and_codes(self):
        states = {"idle", "running", "waiting", "paused", "offline", "error"}
        self.assertLessEqual(set(re.findall(r'_set\(p, "(\w+)"', self.ENGINE)), states)
        body = PAGE[PAGE.index("function syncText("):PAGE.index("function syncHtml(")]
        self.assertEqual({s for s in states - {"idle"} if f'"{s}"' not in body}, set(), "idle je posledná možnosť")
        codes = set(re.findall(r'Abort\("(\w+)"', self.ENGINE)) - {"stopped", "offline", "timeout"} | {"mismatch", "unpaired", "nospace", "io"}
        self.assertGreater(len(codes), 6)
        self.assertEqual(codes - self.table("SYNC_WHY"), set())

    def test_plan_reasons_and_items(self):
        reasons = set(re.findall(r'(?:why|ask)\.add\("(\w+)"', self.ENGINE)) | {"empty_local", "empty_remote"}
        self.assertEqual(reasons, {"many", "empty_local", "empty_remote", "other_local", "other_remote"})
        self.assertEqual(reasons - self.table("PLAN_WHY"), set())
        items = {"link", "badpath", "exists"} | {"busy", "denied", "io"}
        self.assertEqual(items - self.table("SYNC_ITEM"), set())

    def test_refusals(self):
        own = set(re.findall(r'"error": "(\w+)"', (SRC / "app.py").read_text("utf-8"))) - {"empty", "gone"}
        self.assertEqual({c for c in own | {"overlap", "ownfolder", "badpath", "unpaired"} if not re.search(rf"\b{c}: \"", PAGE)}, set())


class Real(unittest.TestCase):
    """Dva skutočné uzly na 127.0.0.1 a skutočné jadro, všetko cez Api."""

    def setUp(self):
        LOG.clear()
        self.base = Path(tempfile.mkdtemp(prefix="dva-", dir=TMP))
        self.tu, self.tam, self.citat = (self.base / d for d in ("tu", "tam", "citat"))
        for d in (self.tu, self.tam, self.citat, self.base / "home"):
            d.mkdir()
        self.ctl = make_controller(fast.FastNode)
        core.fast = fast
        self.addCleanup(self.ctl.shutdown)
        self.ctl.reconcile()
        self.api = app.Api(self.ctl)
        self.told = 0
        self.ctl.on_sync_waiting = lambda: setattr(self, "told", self.told + 1)
        self.other = fast.FastNode(self.base / "home", "Druhý", lambda k, d: None)
        self.addCleanup(self.other.stop)
        self.start_other(0)
        self.other.pair("127.0.0.1", self.ctl.node.port)
        until(lambda: all((n.pairing() or {}).get("state") == "compare" for n in (self.ctl.node, self.other)))
        for n in (self.ctl.node, self.other):
            n.answer(True, n.pairing()["code"])
        until(lambda: self.api.browse(self.other.fp, "").get("items"), what="prepojenie")
        if self.ctl.sync:
            p = mock.patch.multiple(type(self.ctl.sync), REMOTE=.5, REMOTE_MAX=.5, SETTLE=.2, QUIET=.2, RETRY=1, RETRY_MAX=1)
            p.start()
            self.addCleanup(p.stop)
            self.ctl.sync.start()

    def start_other(self, port):
        self.other.start("127.0.0.1", ipaddress.ip_network("127.0.0.0/8"), port, [core.Share(str(self.tam), "Tam", "full"), core.Share(str(self.citat), "Čítanie")], advertise=False, discover=False)

    def add(self, remote="Tam"):
        self.api._window = mock.Mock(create_file_dialog=lambda *a, **k: [str(self.tu)])
        got = self.api.sync_add(self.other.fp, remote, self.api.sync_pick()["id"])
        self.assertIn("id", got)
        return got["id"]

    def pair(self):
        return self.ctl.state()["sync"][0]

    def idle(self, n):
        same = lambda: {p.name: p.read_bytes() for p in self.tu.iterdir() if p.is_file()} == {p.name: p.read_bytes() for p in self.tam.iterdir() if p.is_file()}
        until(lambda: self.pair()["state"] == "idle" and self.pair()["files"] == n and same(), what=f"zhoda, {self.pair()}")

    def fill(self, folder, n=20):
        for i in range(n):
            (folder / f"SUBOR-{i}.txt").write_text(str(i))

    def test_whole_way(self):
        self.fill(self.tu)
        (self.tam / "odtiaľ.txt").write_text("tam")
        id = self.add()
        self.idle(21)
        self.assertGreater(self.pair()["last"], 0)
        self.assertNotIn(".wfs-sync", [x["name"] for x in self.api.browse(self.other.fp, "Tam")["items"]])
        self.assertTrue((self.tam / ".wfs-sync").is_dir())

        (self.tu / "novy.txt").write_text("n")
        self.idle(22)
        self.assertEqual(self.told, 0)

        for i in range(15):                     # veľa zmazaných naraz čaká
            (self.tu / f"SUBOR-{i}.txt").unlink()
        until(lambda: self.pair()["token"], what="plán")
        until(lambda: self.told == 1, what="upozornenie")
        time.sleep(1.5)
        self.assertEqual((self.told, len(list(self.tam.glob("*.txt")))), (1, 22), "bez potvrdenia sa nič nezmaže")
        old = self.api.sync_detail(id)["plan"]
        self.assertEqual((old["why"], old["delete_remote"], old["delete_local"]), (["many"], 15, 0))

        (self.tu / "SUBOR-15.txt").unlink()     # plán na obrazovke už neplatí
        until(lambda: self.pair()["token"] not in (None, old["token"]), what="nový plán")
        got = self.api.sync_confirm(id, old["token"])
        self.assertEqual((got["ok"], got["plan"]["delete_remote"]), (False, 16))
        self.assertEqual(len(list(self.tam.glob("*.txt"))), 22)
        self.assertEqual(self.api.sync_confirm(id, got["plan"]["token"]), {"ok": True})
        self.idle(6)
        self.assertEqual(len(list((self.tam / ".wfs-sync").rglob("SUBOR-*.txt"))), 16, "zmazané ostali medzi verziami")

        self.assertEqual(self.api.sync_act("pause", id), {})
        (self.tu / "pauza.txt").write_text("p")
        time.sleep(1.5)
        self.assertEqual((self.pair()["state"], (self.tam / "pauza.txt").exists()), ("paused", False))
        self.api.sync_act("resume", id)
        self.idle(7)
        self.assertEqual(self.api.sync_act("remove", id), {})
        self.assertEqual(self.ctl.state()["sync"], [])
        self.assertEqual((len(list(self.tu.glob("*.txt"))), len(list(self.tam.glob("*.txt")))), (7, 7))
        self.assertTrue(list((self.tam / ".wfs-sync").rglob("SUBOR-*.txt")), "aj verzie ostali")
        self.assertFalse([x for x in LOG if "SUBOR" in x or "odtiaľ" in x], "v denníku nie sú názvy súborov")

    def test_silent_when_off(self):
        """Vypnuté zdieľanie a cudzia sieť: žiadne spojenie, po návrate sa pokračuje samo."""
        self.fill(self.tu, 3)
        id = self.add()
        self.idle(3)
        dialed, real = [], self.ctl.node._dial
        self.ctl.node._dial = lambda *a, **k: (dialed.append(a[:2]), real(*a, **k))[1]
        off_on = ((lambda: self.ctl.update(lambda c: setattr(c, "enabled", False)), lambda: self.ctl.update(lambda c: setattr(c, "enabled", True))),
                  (lambda: (setattr(self.ctl, "networks", [core.Network("Vlak", "Wi-Fi", "Public", "127.0.0.1", 8)]), self.ctl.reconcile()),
                   lambda: (setattr(self.ctl, "networks", [core.Network("Doma", "Wi-Fi", "Private", "127.0.0.1", 8)]), self.ctl.reconcile())))
        for n, (off, on) in enumerate(off_on):
            off()
            time.sleep(.3)
            dialed.clear()
            (self.tu / f"potom{n}.txt").write_text("x")
            self.assertEqual(self.api.sync_act("now", id), {})
            time.sleep(2.5)
            self.assertEqual((dialed, (self.tam / f"potom{n}.txt").exists()), ([], False))
            on()
            self.idle(4 + n)
            self.assertTrue(dialed, "kontrola, že sa spojenia naozaj počítajú")

    def test_node_restart(self):
        self.fill(self.tu, 3)
        self.add()
        self.idle(3)
        for n in range(3):
            self.ctl.reconcile(force=True)
            (self.tu / f"r{n}.txt").write_text("x")
            self.idle(4 + n)

    def test_quit_during_transfer(self):
        with open(self.tu / "velky.bin", "wb") as f:
            f.truncate(3 << 30)
        self.add()
        until(lambda: self.pair()["state"] == "running" and any(p.stat().st_size > 1 << 20 for p in (self.tam / ".wfs-sync").rglob(".wfs-*")), what="začatý prenos")
        began = time.monotonic()
        self.ctl.shutdown()
        took = time.monotonic() - began
        self.assertLess(took, 3)
        self.assertFalse((self.tam / "velky.bin").exists())
        self.assertFalse([t.name for t in threading.enumerate() if t.name.startswith("sync-")], "po konci nič nebeží")
        print(f"koniec počas prenosu {took:.2f} s", end=" ", flush=True)

    def test_errors(self):
        id = self.add("Čítanie")
        until(lambda: self.pair()["code"] == "denied", what="odmietnuté")
        self.api.sync_act("remove", id)
        self.add("Nie je")
        until(lambda: self.pair()["code"] == "remote_missing", what="chýba tam")
        self.api.unpair(self.other.fp)
        until(lambda: self.pair()["code"] == "unpaired", what="neprepojené")
        self.assertEqual(self.pair()["name"], "Neznáme zariadenie")

    def test_starts_with_app(self):
        """Jadro sa spustí s appkou a páry si pamätá."""
        self.fill(self.tu, 2)
        self.add()
        self.idle(2)
        self.ctl.shutdown()
        with mock.patch.object(core.Controller, "_loop"), mock.patch.object(core.Controller, "_watch_addresses"):
            again = core.Controller()
            self.addCleanup(again.shutdown)
            self.assertFalse(again.sync.running)
            again.run_background()
        self.assertTrue(again.sync.running)
        self.assertEqual(again.state()["sync"][0]["remote"], "Tam")
        again.shutdown()
        self.assertFalse(again.sync.running)


def tearDownModule():
    logging.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
