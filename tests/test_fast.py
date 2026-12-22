"""Rýchly režim: dva uzly na 127.0.0.1, každý s vlastným domovom.

    python tests/test_fast.py                   všetko okrem mDNS
    python tests/test_fast.py Mdns              oznámenie a hľadanie na skutočnej sieti (druhý proces)
    python tests/test_fast.py --speed           rýchlosť jedného veľkého a tisíca malých súborov
"""
import base64
import ctypes
import hashlib
import ipaddress
import itertools
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "wifishare"))
import fast  # noqa: E402
import identity  # noqa: E402
import mdns  # noqa: E402
from fast import Closed, FastError, FastNode  # noqa: E402

NET = ipaddress.ip_network("127.0.0.0/8")
T0 = 1766400000
MODES = {"Čítanie": "read", "Vkladanie": "upload", "Všetko": "full"}


def until(fn, wait=8.0, what="podmienka"):
    end = time.monotonic() + wait
    while not (got := fn()):
        if time.monotonic() > end:
            raise AssertionError(f"do {wait} s nenastalo: {what}")
        time.sleep(0.01)
    return got


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write(path, data=b"x", mtime=T0):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


class Peer:
    """Uzol so zdieľaniami a záznamom udalostí."""

    def __init__(self, base, name, **times):
        self.dir = Path(base) / name
        self.home = self.dir / "home"
        self.home.mkdir(parents=True)
        self.events = []
        self.node = FastNode(self.home, name, lambda k, d: self.events.append((k, d)))
        for k, v in times.items():
            setattr(self.node, k, v)
        self.disk = {n: self.dir / m for n, m in MODES.items()}
        for d in self.disk.values():
            d.mkdir()
        self.shares = [SimpleNamespace(path=str(d), name=n, mode=MODES[n], enabled=True) for n, d in self.disk.items()]
        self.start()

    def start(self, port=0):
        self.node.start("127.0.0.1", NET, port, self.shares, advertise=False)
        assert self.node.running, self.node.error

    def kinds(self, kind):
        return [d for k, d in self.events if k == kind]


class Proxy:
    """Prepúšťa TCP a po `cut` bajtoch zo servera alebo na server spojenie pretrhne. Počíta spojenia."""

    def __init__(self, port, cut=None, up=False, delay=0.0):
        self.port, self.cut, self.up, self.delay, self.count = port, cut, up, delay, 0
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.addr = self.listener.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                a, _ = self.listener.accept()
            except OSError:
                return
            self.count += 1
            try:
                b = socket.create_connection(("127.0.0.1", self.port))
            except OSError:
                a.close()
                continue
            threading.Thread(target=self._both, args=(a, b), daemon=True).start()

    def _both(self, a, b):
        with a, b:
            back = threading.Thread(target=self._pump, args=(b, a, not self.up), daemon=True)
            back.start()
            self._pump(a, b, self.up)
            back.join()

    def _pump(self, x, y, watched):
        try:
            while data := x.recv(65536):
                if watched and self.cut is not None:
                    self.cut -= len(data)
                    if self.cut < 0:
                        self.cut = None
                        break
                if self.delay and watched:
                    time.sleep(self.delay)
                y.sendall(data)
        except OSError:
            pass
        for s in (x, y):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        self.listener.close()


class Raw:
    """Klient, ktorý môže porušiť protokol."""

    def __init__(self, server, client=None, ident=None):
        ctx = server._anon_ctx if not client and not ident else client._client_ctx if client else None
        if ident:
            ctx = server._client_context(False)
            ctx.load_cert_chain(ident.path)
        s = socket.create_connection(("127.0.0.1", server.port))
        self.wire = fast.Wire(ctx.wrap_socket(s), 5)
        try:
            self.info = self.ask({"op": "hello", "v": 1, "name": "Raw", "kind": "windows"})
        except Closed:
            self.wire.close()
            raise

    def ask(self, msg):
        self.wire.send(msg)
        return self.wire.read()

    def data(self, data, n=65536):
        for i in range(0, len(data), n):
            piece = data[i:i + n]
            self.wire._send(bytes([fast.DATA]) + len(piece).to_bytes(4) + piece)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.wire.close()


class Base(unittest.TestCase):
    TIMES = {}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wfs-", dir=os.environ.get("WFS_TEST_DIR")))
        self.addCleanup(shutil.rmtree, fast._long(str(self.tmp)), ignore_errors=True)
        self.a, self.b = Peer(self.tmp, "Počítač", **self.TIMES), Peer(self.tmp, "Druhý", **self.TIMES)
        self.addCleanup(self.a.node.stop)
        self.addCleanup(self.b.node.stop)

    def codes(self):
        """Pár (kód u A, kód u B), keď obaja porovnávajú."""
        def both():
            x, y = self.a.node.pairing(), self.b.node.pairing()
            return (x, y) if x and y and x["state"] == y["state"] == "compare" else None
        return until(both, what="porovnanie na oboch")

    def pair(self):
        a, b = self.a.node, self.b.node
        a.pair("127.0.0.1", b.port)
        x, y = self.codes()
        a.answer(True)
        b.answer(True)
        until(lambda: a.paired() and b.paired(), what="prepojenie")
        until(lambda: a.pairing() is None and b.pairing() is None)
        until(lambda: not any(t.name == "look" for t in threading.enumerate()), what="výmena vzhľadu")
        self.route(a, b, b.port)
        return x, y

    def route(self, node, other, port):
        """Najbližšie spojenie z `node` na `other` pôjde na tento port."""
        with node._lock:
            node._paired[other.fp].update(addr="127.0.0.1", port=port)
            wire = node._controls.pop(other.fp, None)
        if wire:
            node._hang_up(wire)

    def wait(self, peer, tid, seconds=40):
        def ended():
            return next((t for t in peer.node.transfers() if t["id"] == tid and t["state"] != "running"), None)
        return until(ended, seconds, "koniec prenosu")

    def code(self, code, fn, *args):
        with self.assertRaises(FastError) as c:
            fn(*args)
        self.assertEqual(c.exception.code, code)


class Vectors(unittest.TestCase):
    def test_vectors(self):
        v = json.loads((HERE / "vectors.json").read_text("utf-8"))
        na, nb, p = bytes.fromhex(v["na"]), bytes.fromhex(v["nb"]), v["partial"]
        self.assertEqual(fast.pair_commit(na), v["commit"])
        self.assertEqual(fast.pair_code(v["fpA"], v["fpB"], na, nb), v["code"])
        self.assertEqual(fast.part_name(p["peer_fp"], p["target"], p["size"], p["mtime"]), p["name"])

    def test_paths(self):
        for good in ("a", "a/b.txt", "žltý kôň/á", "a.b.c", "COM", "COM10", "console", "NULA.txt", "x" * 255, "🙂",
                     ".wfs-", "/".join("a" * 64)):
            self.assertTrue(fast.split_path(good), good)
        for bad in ("/a", "a/", "a//b", ".", "..", "a/../b", "a\\b", "C:", "a:b", "a.txt::$DATA", "a\0", "a\x1f", "a\x85",
                    "a.", "a ", "nul", "NUL.txt", "con .txt", "Com1", "com¹.x", "LPT0", "conin$", "aux.tar.gz", "x" * 256,
                    "é" * 128, "a?", "a*", '"', "<", ">", "|", "/".join("a" * 65), "\ud800", ".wfs-0.part",
                    ".WFS-0123456789ABCDEF.PART", "a/.wfs-x.part/b"):
            with self.assertRaises(FastError, msg=repr(bad)) as c:
                fast.split_path(bad)
            self.assertEqual(c.exception.code, "badpath")

    def test_names(self):
        self.assertEqual(fast.clean_name("a\n\u202eb" + "c" * 60), "ab" + "c" * 38)
        self.assertEqual(fast.clean_name(5), "")
        self.assertLessEqual(len(mdns.label("ž" * 40).encode()), 58)
        n = {"n": base64.urlsafe_b64encode("Žltý KÔŇ".encode()).decode().rstrip("=")}
        for instance, txt, want in (("žltý kôň", n, "Žltý KÔŇ"), ("žltý kôň(1)", n, "Žltý KÔŇ(1)"), ("iný", n, "iný"),
                                    ("žltý kôň", {}, "žltý kôň"), ("a", {"n": "***"}, "a"), ("a", {"n": "_w"}, "a")):
            self.assertEqual(fast.shown_name(instance, txt), want)

    def test_identity(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("WFS_TEST_DIR")) as d:
            home = Path(d)
            one = identity.load(home)
            self.assertEqual(identity.load(home).fp, one.fp)
            self.assertTrue(identity.is_p256_cert(one.cert))
            for bad in (b"", one.cert[:-1], one.cert + b"\0", one.cert.replace(identity.OID_P256, identity.OID_P256[:-1] + b"\x06"),
                        one.cert.replace(b"\0\x04", b"\0\x05"), secrets.token_bytes(300), "text"):
                self.assertFalse(identity.is_p256_cert(bad))
            (home / identity.FILE).write_text("zle")
            self.assertNotEqual(identity.load(home).fp, one.fp)
            self.assertTrue((home / "identity.bad").exists())


class Three(Base):
    def test_ports_from_hello(self):
        """Bez mDNS sa späť dá zavolať len na port, ktorý druhá strana povedala v hello."""
        self.pair()
        a, b = self.a.node, self.b.node
        self.assertEqual(len(b.list(a.fp, "")), 3)
        a.stop()
        self.a.start()                                  # iný port
        self.assertEqual(len(a.list(b.fp, "")), 3)
        self.assertEqual(b._paired[a.fp]["seen_port"], a.port)
        self.assertEqual(len(b.list(a.fp, "")), 3)
        for bad in (0, -1, 65536, "2122", True, 21.5, None, [1]):
            with Raw(b, a) as r:
                self.assertEqual(r.info["port"], b.port)
                self.assertTrue(r.ask({"op": "hello", "v": 1, "name": "A", "kind": "windows", "port": bad})["paired"])
            self.assertEqual(b._paired[a.fp]["seen_port"], a.port, bad)
        self.assertEqual(FastNode(self.b.home, "Druhý")._paired[a.fp]["seen_port"], a.port)

    def test_all_directions_at_once(self):
        c = Peer(self.tmp, "Tretí")
        self.addCleanup(c.node.stop)
        peers = [self.a, self.b, c]
        for x, y in itertools.combinations(peers, 2):
            x.node.pair("127.0.0.1", y.node.port)
            until(lambda: all((p := n.node.pairing()) and p["state"] == "compare" for n in (x, y)))
            x.node.answer(True)
            y.node.answer(True)
            until(lambda: x.node.pairing() is None and y.node.pairing() is None)
        for i, p in enumerate(peers):
            self.assertEqual(len(p.node.paired()), 2)
            write(p.disk["Čítanie"] / "v.bin", secrets.token_bytes((5 + i) << 20))
            for n in range(40):
                write(p.disk["Čítanie"] / "m" / f"{n}.txt", secrets.token_bytes(3000))
        jobs = []
        for i, j in itertools.permutations(range(3), 2):
            x, y, out = peers[i], peers[j], peers[i].dir / f"od {j}"
            out.mkdir()
            jobs.append((x, x.node.download(y.node.fp, ["Čítanie"], str(out)), y.disk["Čítanie"], out / "Čítanie"))
            sent = x.dir / f"pre {j}" / f"od {i}"
            write(sent / "p.bin", secrets.token_bytes(3 << 20))
            jobs.append((x, x.node.upload(y.node.fp, [str(sent)], "Vkladanie"), sent, y.disk["Vkladanie"] / sent.name))
        for x, tid, src, dst in jobs:
            got = self.wait(x, tid)
            self.assertEqual((got["state"], got["errors"]), ("done", []), dst)
            for p in src.rglob("*"):
                if p.is_file():
                    self.assertEqual(sha(p), sha(dst / p.relative_to(src)))


class Pair(Base):
    TIMES = {"PAIR_TIME": 1.5, "PAIR_PAUSE": 0.3, "PAIR_BLOCK": 0.8}

    def test_accept(self):
        x, y = self.pair()
        self.assertEqual(x["code"], y["code"])
        self.assertRegex(x["code"], r"^\d{3} \d{3}$")
        self.assertEqual((x["name"], x["incoming"], y["name"], y["incoming"]), ("Druhý", False, "Počítač", True))
        self.assertEqual(self.a.node.paired()[0]["fp"], self.b.node.fp)
        self.assertEqual(len(self.b.kinds("pair_request")), 1)
        until(lambda: self.a.kinds("paired") and self.b.kinds("paired"))
        self.assertEqual({i["name"]: i["mode"] for i in self.a.node.list(self.b.node.fp, "")}, MODES)
        self.assertTrue(self.a.node.paired()[0]["online"])
        again = FastNode(self.a.home, "Počítač")
        self.assertEqual([d["fp"] for d in again.paired()], [self.b.node.fp])
        self.assertNotIn(x["code"].replace(" ", ""), json.dumps([e for e in self.a.events + self.b.events], default=str))

    def test_reject_and_pause(self):
        a, b = self.a.node, self.b.node
        for refuser, other in ((b, a), (a, b)):
            a.pair("127.0.0.1", b.port)
            self.codes()
            other.answer(True)
            refuser.answer(False)
            self.assertIsNone(refuser.pairing())
            self.assertEqual(until(lambda: (p := other.pairing()) and p["state"] == "failed" and p)["error"], "rejected")
            other.dismiss()
            a.pair("127.0.0.1", b.port)
            self.assertEqual(until(lambda: (p := a.pairing()) and p["state"] == "failed" and p)["error"], "busy")
            a.dismiss()
            self.assertIsNone(b.pairing())
            time.sleep(0.9)
        self.assertEqual(a.paired() + b.paired(), [])
        self.pair()

    def test_stranger_cannot_take_over_the_dialog(self):
        a, b = self.a.node, self.b.node
        c = Peer(self.tmp, "Cudzí")
        self.addCleanup(c.node.stop)
        cert = base64.b64encode(c.node.identity.cert).decode()
        na = secrets.token_bytes(32)
        ask = {"op": "pair", "cert": cert, "commit": fast.pair_commit(na)}
        a.pair("127.0.0.1", b.port)
        self.codes()
        with Raw(a) as r:
            self.assertEqual(r.ask(ask), {"err": "busy"})
            b.answer(False)
            until(lambda: a.pairing()["state"] == "failed")
            self.assertEqual(r.ask(ask), {"err": "busy"})
            a.dismiss()
            self.assertEqual(r.ask(ask), {"err": "busy"})
            time.sleep(0.35)
            self.assertIn("nonce", r.ask(ask))
            self.assertIsNone(a.pairing(), "pokus bez kódu nesmie byť vidno")
            a.answer(True)
            r.wire.send({"nonce": na.hex()})
            shown = until(a.pairing)
            a.answer(True, "000 000" if shown["code"] != "000 000" else "111 111")      # klik mienený pre iný kód
            self.assertEqual(a.pairing()["state"], "compare")
            a.answer(True, shown["code"])
            self.assertEqual(a.pairing()["state"], "waiting")
        until(lambda: a.pairing()["state"] == "failed")
        self.assertEqual(a.paired(), [])

    def test_timeout(self):
        a, b = self.a.node, self.b.node
        a.pair("127.0.0.1", b.port)
        self.codes()
        a.answer(True)
        self.assertEqual(a.pairing()["state"], "waiting")
        for n in (a, b):
            self.assertEqual(until(lambda: n.pairing()["state"] == "failed" and n.pairing())["error"], "timeout")
        b.answer(True)
        time.sleep(0.2)
        self.assertEqual(a.paired() + b.paired(), [])

    def test_bad_commitment(self):
        b = self.b.node
        with Raw(b) as r:
            na = secrets.token_bytes(32)
            cert = base64.b64encode(self.a.node.identity.cert).decode()
            self.assertIn("nonce", r.ask({"op": "pair", "cert": cert, "commit": fast.pair_commit(na)}))
            self.assertEqual(r.ask({"nonce": secrets.token_hex(32)}), {"err": "rejected"})
            with self.assertRaises(Closed):
                r.wire.read()
        self.assertFalse(self.b.kinds("pair_request"))
        with Raw(b) as r:
            self.assertEqual(r.ask({"op": "pair", "cert": cert, "commit": fast.pair_commit(na)}), {"err": "busy"})
        self.assertEqual(b.paired(), [])

    def test_cancel_while_waiting(self):
        a, b = self.a.node, self.b.node
        a.pair("127.0.0.1", b.port)
        self.codes()
        a.answer(True)
        a.answer(False)
        until(lambda: b.pairing()["state"] == "failed")
        self.assertIsNone(a.pairing())
        self.assertEqual(a.paired() + b.paired(), [])

    def test_offline_and_self(self):
        a = self.a.node
        for port, code in ((22199, "offline"), (a.port, "rejected")):
            a.pair("127.0.0.1", port)
            self.assertEqual(until(lambda: (p := a.pairing()) and p["state"] == "failed" and p)["error"], code)

    def test_both_at_once(self):
        a, b = self.a.node, self.b.node
        for _ in range(3):
            go = threading.Barrier(2)
            for x, y in ((a, b), (b, a)):
                threading.Thread(target=lambda x=x, y=y: (go.wait(), x.pair("127.0.0.1", y.port))).start()
            x, y = self.codes()
            self.assertEqual(x["code"], y["code"])
            low, high = (x, y) if a.fp < b.fp else (y, x)
            if low["incoming"]:                         # druhý stlačil, až keď prvý už čakal na kód
                self.assertFalse(high["incoming"])
            a.answer(True)
            b.answer(True)
            until(lambda: a.paired() and b.paired() and not a.pairing() and not b.pairing())
            self.route(a, b, b.port)
            a.unpair(b.fp)
            until(lambda: not b.paired(), what="zrušenie aj na druhej strane")


class Trust(Base):
    def test_unpair_closes_everything(self):
        self.pair()
        a, b = self.a.node, self.b.node
        write(self.b.disk["Čítanie"] / "v.bin", secrets.token_bytes(30 << 20))
        proxy = Proxy(b.port, delay=0.01)
        self.addCleanup(proxy.close)
        self.route(a, b, proxy.addr)
        with Raw(b, a) as idle:
            tid = a.download(b.fp, ["Čítanie/v.bin"], str(self.tmp))
            until(lambda: a.transfers()[0]["bytes_done"] > 0)
            self.assertEqual(b.clients()[0]["fp"], a.fp)
            b.unpair(a.fp)
            with self.assertRaises(Closed):
                idle.wire.read(2)
        until(lambda: not b._sessions, 2)
        self.assertEqual(self.wait(self.a, tid)["state"], "failed")
        self.assertEqual(b.paired(), [])
        if not a.paired():                              # b to stihlo povedať aj druhej strane
            a._remember(b.fp, b.identity.cert, "Druhý", "windows")
        self.route(a, b, b.port)
        self.code("unpaired", a.list, b.fp, "")

    def test_refused_client_learns_why(self):
        self.pair()
        a, b = self.a.node, self.b.node
        b._online = lambda fp: False                    # nepovie o tom druhej strane
        b.unpair(a.fp)
        for _ in range(5):
            self.code("unpaired", a.list, b.fp, "")
        self.assertEqual(len(a.paired()), 1)

    def test_remote_unpair(self):
        self.pair()
        with Raw(self.b.node, self.a.node) as r:
            self.assertEqual(r.ask({"op": "unpair"}), {"ok": True})
            with self.assertRaises(Closed):
                r.wire.read()
        self.assertEqual(self.b.node.paired(), [])
        self.assertEqual(self.b.kinds("unpaired")[0]["fp"], self.a.node.fp)

    def test_wrong_server(self):
        self.pair()
        a, b = self.a.node, self.b.node
        c = Peer(self.tmp, "Cudzí")
        self.addCleanup(c.node.stop)
        self.route(a, b, c.node.port)
        a._paired[b.fp]["seen"] = None
        self.code("mismatch", a.list, b.fp, "")
        self.assertTrue(any("iné zariadenie" in d["text"] for d in self.a.kinds("activity")))
        got = self.wait(self.a, a.download(b.fp, ["Čítanie/x"], str(self.tmp)))
        self.assertEqual((got["state"], got["errors"]), ("failed", [["", "mismatch"]]))

    def test_stranger_and_twins(self):
        """Neznámy certifikát neprejde ani s rovnakým menom; prepojené s rovnakým menom a divnými dátumami áno."""
        b = self.b.node
        twin = {"subject": "Android", "serial": 1}
        dates = (("19700101000000Z", "20480101000000Z"), ("19700101000000Z", "19710101000000Z"),
                 ("20450101000000Z", "20480101000000Z"))
        ids = [identity.create(self.tmp / f"{i}.pem", **twin, not_before=x, not_after=y) for i, (x, y) in enumerate(dates)]
        for i in ids:
            b._remember(i.fp, i.cert, "Telefón", "android")
        for i in ids:
            with Raw(b, ident=i) as r:
                self.assertTrue(r.info["paired"])
        stranger = identity.create(self.tmp / "x.pem", **twin)
        with self.assertRaises((Closed, ssl.SSLError, OSError)):
            Raw(b, ident=stranger)


class Files(Base):
    def setUp(self):
        super().setUp()
        self.pair()
        self.peer = self.b.node.fp
        self.out = self.tmp / "out"
        self.out.mkdir()

    def test_modes(self):
        a, fp = self.a.node, self.peer
        for name, mode in MODES.items():
            write(self.b.disk[name] / "old.txt", b"stare")
            full, put = mode == "full", mode != "read"
            self.assertEqual([i["name"] for i in a.list(fp, name)], ["old.txt"])
            self.code("exists", a.mkdir, fp, name) if put else self.code("denied", a.mkdir, fp, f"{name}/d")
            if put:
                a.mkdir(fp, f"{name}/d")
                self.code("exists", a.mkdir, fp, f"{name}/d")
            for fn, args in ((a.delete, (f"{name}/old.txt",)), (a.rename, (f"{name}/old.txt", f"{name}/new.txt"))):
                if not full:
                    self.code("denied", fn, fp, *args)
            src = write(self.tmp / "src" / "old.txt", b"nove", T0 + 5)
            fresh = write(self.tmp / "src" / f"{mode}.txt", b"ahoj")
            got = self.wait(self.a, a.upload(fp, [str(src), str(fresh)], name))
            self.assertEqual((self.b.disk[name] / "old.txt").read_bytes(), b"nove" if full else b"stare")
            self.assertEqual((self.b.disk[name] / f"{mode}.txt").exists(), put)
            self.assertEqual(got["state"], "done" if full else "failed")
            if not full:
                self.assertEqual(got["errors"], [["", "denied"]] if not put else [[f"{name}/old.txt", "exists"]])
            if full:
                a.rename(fp, f"{name}/old.txt", f"{name}/new.txt")
                self.code("exists", a.rename, fp, f"{name}/new.txt", f"{name}/full.txt")
                self.code("denied", a.rename, fp, f"{name}/new.txt", "Vkladanie/new.txt")
                a.delete(fp, f"{name}/d")
                self.code("notfound", a.delete, fp, f"{name}/d")
                self.code("denied", a.delete, fp, name)
                self.code("denied", a.rename, fp, name, "X")

    def test_folder_both_ways(self):
        src = self.b.disk["Čítanie"] / "Fotky"
        for i in range(700):
            write(src / f"d{i % 7}" / f"súbor {i}.txt", secrets.token_bytes(i), T0 + i)
        write(src / "veľký.bin", secrets.token_bytes(9 << 20))
        write(src / "prázdny")
        (src / "nič" / "tu").mkdir(parents=True)
        a = self.a.node

        def same(x, y):
            files = {str(p.relative_to(x)): p for p in x.rglob("*")}
            self.assertEqual(set(files), {str(p.relative_to(y)) for p in y.rglob("*")})
            for rel, p in files.items():
                if p.is_file():
                    self.assertEqual((sha(p), int(p.stat().st_mtime)), (sha(y / rel), int((y / rel).stat().st_mtime)))
        got = self.wait(self.a, a.download(self.peer, ["Čítanie/Fotky"], str(self.out)))
        self.assertEqual((got["state"], got["files"], got["files_done"], got["skipped"], got["errors"]), ("done", 702, 702, 0, []))
        self.assertEqual(got["bytes"], got["bytes_done"])
        same(src, self.out / "Fotky")
        got = self.wait(self.a, a.download(self.peer, ["Čítanie/Fotky"], str(self.out)))
        self.assertEqual((got["state"], got["skipped"], got["bytes_done"]), ("done", 702, got["bytes"]))
        got = self.wait(self.a, a.upload(self.peer, [str(self.out / "Fotky")], "Vkladanie"))
        self.assertEqual((got["state"], got["files_done"], got["errors"]), ("done", 702, []))
        same(src, self.b.disk["Vkladanie"] / "Fotky")
        got = self.wait(self.a, a.upload(self.peer, [str(self.out / "Fotky")], "Vkladanie"))
        self.assertEqual((got["state"], got["skipped"]), ("done", 702))
        seen = self.b.node.clients()[0]             # raz dole, raz hore; preskočené súbory sa nerátajú
        self.assertEqual((seen["fp"], seen["bytes"]), (a.fp, 2 * got["bytes"]))
        until(lambda: len(self.a.kinds("transfer_done")) == 4)

    def test_download_never_overwrites(self):
        write(self.b.disk["Čítanie"] / "a.txt", b"nove", T0 + 9)
        write(self.out / "a.txt", b"moje")
        for n, skipped in ((1, 0), (2, 1)):
            got = self.wait(self.a, self.a.node.download(self.peer, ["Čítanie/a.txt"], str(self.out)))
            self.assertEqual((got["state"], got["skipped"]), ("done", skipped))
        self.assertEqual((self.out / "a.txt").read_bytes(), b"moje")
        self.assertEqual((self.out / "a (2).txt").read_bytes(), b"nove")
        self.assertEqual(len(list(self.out.iterdir())), 2)

    def _cut(self, up):
        a, b = self.a.node, self.b.node
        data = secrets.token_bytes(24 << 20)
        proxy = Proxy(b.port, cut=11 << 20, up=up)
        self.addCleanup(proxy.close)
        self.route(a, b, proxy.addr)
        if up:
            write(self.tmp / "v.bin", data)
            got = self.wait(self.a, a.upload(self.peer, [str(self.tmp / "v.bin")], "Vkladanie"))
            result = self.b.disk["Vkladanie"] / "v.bin"
        else:
            write(self.b.disk["Čítanie"] / "v.bin", data)
            got = self.wait(self.a, a.download(self.peer, ["Čítanie/v.bin"], str(self.out)))
            result = self.out / "v.bin"
        self.assertEqual((got["state"], got["errors"]), ("done", []))
        self.assertGreater(proxy.count, 1)
        self.assertEqual(sha(result), hashlib.sha256(data).hexdigest())
        self.assertEqual([p.name for p in result.parent.iterdir()], ["v.bin"])
        net = next(iter(a._transfers.values())).net
        self.assertLess(net, len(data) + (4 << 20), "prenieslo sa znova viac, než bolo treba")

    def test_resume_download(self):
        self._cut(False)

    def test_resume_upload(self):
        self._cut(True)

    def test_no_progress_ends(self):
        """Server, ktorý ide vždy od nuly a potom zavrie, nedrží prenos donekonečna."""
        a, b = self.a.node, self.b.node
        a.WAITS = (0.05,) * 5
        write(self.b.disk["Čítanie"] / "v.bin", secrets.token_bytes(6 << 20))
        real, tries = fast.Wire.send_file, []

        def broken(wire, file, left, progress):
            tries.append(left)
            file.seek(0)
            real(wire, file, 1 << 20, progress)
            wire.flush()
            raise Closed("skúška")
        fast.Wire.send_file = broken
        self.addCleanup(setattr, fast.Wire, "send_file", real)
        with unittest.mock.patch.object(fast, "_part_size", lambda *_: 0):
            got = self.wait(self.a, a.download(self.peer, ["Čítanie/v.bin"], str(self.out)), 15)
        self.assertEqual((got["state"], got["errors"]), ("failed", [["Čítanie/v.bin", "io"]]))
        self.assertLess(len(tries), 8)

    def test_changed_during_resume(self):
        a, b = self.a.node, self.b.node
        src = write(self.b.disk["Čítanie"] / "v.bin", secrets.token_bytes(20 << 20))
        proxy = Proxy(b.port, delay=0.005)
        self.addCleanup(proxy.close)
        self.route(a, b, proxy.addr)
        tid = a.download(self.peer, ["Čítanie/v.bin"], str(self.out))
        until(lambda: a.transfers()[0]["bytes_done"] > 2 << 20)
        a.cancel(tid)
        self.assertEqual(a.transfers()[0]["state"], "cancelled")
        a._transfers[tid].thread.join(5)
        self.assertEqual(len(list(self.out.glob(".wfs-*.part"))), 1)
        time.sleep(0.2)
        new = secrets.token_bytes(5 << 20)
        write(src, new, T0 + 60)
        self.route(a, b, b.port)
        a.retry(tid)
        got = self.wait(self.a, tid)
        self.assertEqual((got["state"], got["bytes"], got["bytes_done"]), ("done", len(new), len(new)))
        self.assertEqual([p.name for p in self.out.iterdir()], ["v.bin"])
        self.assertEqual((self.out / "v.bin").read_bytes(), new)

    def test_cancel_retry_clear(self):
        a, b = self.a.node, self.b.node
        data = secrets.token_bytes(20 << 20)
        write(self.b.disk["Čítanie"] / "v.bin", data)
        write(self.tmp / "u.bin", data)
        for up in (False, True):
            proxy = Proxy(b.port, delay=0.005, up=up)
            self.route(a, b, proxy.addr)
            tid = a.upload(self.peer, [str(self.tmp / "u.bin")], "Všetko") if up \
                else a.download(self.peer, ["Čítanie/v.bin"], str(self.out))
            until(lambda: next(t for t in a.transfers() if t["id"] == tid)["bytes_done"] > 3 << 20)
            a.cancel(tid)
            proxy.close()
            self.route(a, b, b.port)
            a.retry(tid)
            t = a._transfers[tid]
            until(lambda: t.net > 0)
            got = self.wait(self.a, tid)
            self.assertEqual((got["state"], got["bytes_done"]), ("done", len(data)))
            self.assertLess(t.net, len(data) + (6 << 20))
            self.assertEqual(sha(self.b.disk["Všetko"] / "u.bin" if up else self.out / "v.bin"), hashlib.sha256(data).hexdigest())
            a.clear(tid)
        self.assertEqual(a.transfers(), [])
        os.unlink(self.out / "v.bin")
        proxy = Proxy(b.port, delay=0.005)
        self.addCleanup(proxy.close)
        self.route(a, b, proxy.addr)
        tid = a.download(self.peer, ["Čítanie/v.bin"], str(self.out))
        until(lambda: a.transfers()[0]["bytes_done"] > 1 << 20)
        a.clear(tid)
        until(lambda: not list(self.out.iterdir()), what="zmazanie rozpracovaného súboru")

    def test_stop_in_the_middle(self):
        a, b = self.a.node, self.b.node
        write(self.b.disk["Čítanie"] / "v.bin", secrets.token_bytes(40 << 20))
        for who in (b, a):
            proxy = Proxy(b.port, delay=0.005)
            self.addCleanup(proxy.close)
            self.route(a, b, proxy.addr)
            tid = a.download(self.peer, ["Čítanie/v.bin"], str(self.out))
            until(lambda: a.transfers()[-1]["bytes_done"] > 1 << 20)
            began = time.monotonic()
            who.stop()
            self.assertLess(time.monotonic() - began, 1.0)
            self.assertFalse(who.running)
            if who is b:
                until(lambda: not b._sessions, 2)
                self.b.start()
                self.route(a, b, b.port)
                self.assertEqual(self.wait(self.a, tid)["state"], "done")
                a.clear(tid)
                os.unlink(self.out / "v.bin")
        self.assertEqual(a.transfers()[-1]["errors"], [["", "offline"]])

    def test_restart_same_port(self):
        port = self.b.node.port
        for _ in range(5):
            with Raw(self.b.node, self.a.node):
                self.b.node.stop()
                self.b.start(port)
        other = Peer(self.tmp, "Tretí")
        other.node.start("127.0.0.1", NET, port, other.shares, advertise=False)
        self.assertFalse(other.node.running)
        self.assertIn(str(port), other.node.error)
        other.node.stop()

    def test_shares_change_live(self):
        a, b = self.a.node, self.b.node
        write(self.b.disk["Všetko"] / "a.txt")
        with Raw(b, a) as r:
            self.assertEqual(len(r.ask({"op": "list", "path": ""})["items"]), 3)
            self.b.shares[2].mode = "read"
            self.b.shares[0].enabled = False
            b.set_shares(self.b.shares)
            self.assertEqual([i["mode"] for i in r.ask({"op": "list", "path": ""})["items"]], ["upload", "read"])
            self.assertEqual(r.ask({"op": "delete", "path": "Všetko/a.txt"}), {"err": "denied"})
            self.assertEqual(r.ask({"op": "list", "path": "Čítanie"}), {"err": "notfound"})

    def test_upload_race(self):
        """Súbor, ktorý sa v upload zdieľaní objaví počas prenosu, ostane nedotknutý."""
        target = self.b.disk["Vkladanie"] / "x.txt"
        with Raw(self.b.node, self.a.node) as r:
            plan = r.ask({"op": "put", "dir": "Vkladanie", "files": [{"p": "x.txt", "size": 4, "mtime": T0}]})
            self.assertEqual(plan["need"], [[0, 0]])
            target.write_bytes(b"skorsi")
            r.wire.send({"f": 0})
            r.data(b"nova")
            self.assertEqual(r.wire.read(), {"done": True, "failed": [[0, "exists"]]})
        self.assertEqual(target.read_bytes(), b"skorsi")
        self.assertEqual(len(list(target.parent.iterdir())), 1)

    def test_stale_writer(self):
        """Visiace spojenie, ktoré prerušila sieť, nezablokuje pokračovanie, živé áno."""
        self.b.node.STALE = 0.6
        ask = {"op": "put", "dir": "Všetko", "files": [{"p": "x.bin", "size": 100_000, "mtime": T0}]}
        with Raw(self.b.node, self.a.node) as old, Raw(self.b.node, self.a.node) as new:
            self.assertEqual(old.ask(ask)["need"], [[0, 0]])
            old.wire.send({"f": 0})
            old.data(b"a" * 40_000)
            self.assertEqual(new.ask(ask)["deny"], [[0, "busy"]])
            self.assertEqual(new.wire.read(), {"done": True, "failed": []})
            time.sleep(0.8)
            self.assertEqual(new.ask(ask)["need"], [[0, 40_000]])
            new.wire.send({"f": 0})
            new.data(b"a" * 60_000)
            self.assertEqual(new.wire.read()["failed"], [])
        self.assertEqual((self.b.disk["Všetko"] / "x.bin").read_bytes(), b"a" * 100_000)

    def test_links(self):
        outside = self.tmp / "vonku"
        write(outside / "tajne.txt", b"tajne")
        root = self.b.disk["Všetko"]
        write(root / "dnu" / "a.txt")
        junction(root / "von", outside)
        junction(root / "sem", root / "dnu")
        junction(root / "dnu" / "kruh", root)
        a, fp = self.a.node, self.peer
        self.assertEqual({i["name"] for i in a.list(fp, "Všetko")}, {"dnu", "sem"})
        with Raw(self.b.node, a) as r:
            for path in ("Všetko/von", "Všetko/von/tajne.txt"):
                self.assertEqual(r.ask({"op": "list", "path": path}), {"err": "badpath"})
            r.wire.send({"op": "get", "files": [{"path": "Všetko/von/tajne.txt", "offset": 0, "size": 5, "mtime": T0}]})
            self.assertEqual((r.wire.read(), r.wire.read()), ({"f": 0, "err": "badpath"}, {"done": True}))
            got = r.ask({"op": "put", "dir": "Všetko/von", "files": [{"p": "x", "size": 1, "mtime": T0}]})
            self.assertEqual((got["deny"], r.wire.read()["done"]), ([[0, "badpath"]], True))
            self.assertEqual(r.ask({"op": "delete", "path": "Všetko/von/tajne.txt"}), {"err": "badpath"})
            self.assertEqual([i["name"] for i in r.ask({"op": "tree", "path": "Všetko"})["items"]], ["dnu", "dnu/a.txt"])
        a.delete(fp, "Všetko/von")
        a.delete(fp, "Všetko/dnu")
        self.assertEqual((outside / "tajne.txt").read_bytes(), b"tajne")
        self.assertFalse((root / "dnu").exists())
        # rovnaká ochrana na strane klienta: cieľ sťahovania má v sebe odkaz von
        write(self.b.disk["Čítanie"] / "D" / "k" / "x.txt")
        (self.out / "D").mkdir()
        junction(self.out / "D" / "k", outside)
        got = self.wait(self.a, a.download(fp, ["Čítanie/D"], str(self.out)))
        self.assertEqual(got["errors"], [["Čítanie/D/k/x.txt", "badpath"]])
        self.assertFalse((outside / "x.txt").exists())

    def test_short_names(self):
        long = write(self.b.disk["Všetko"] / "dlhé meno súboru.txt", b"abc")
        buf = ctypes.create_unicode_buffer(1000)
        ctypes.windll.kernel32.GetShortPathNameW(str(long), buf, 1000)
        short = Path(buf.value).name
        if "~" not in short:
            self.skipTest("disk nemá krátke mená")
        self.code("badpath", self.a.node.delete, self.peer, f"Všetko/{short}")
        self.assertTrue(long.exists())

    def test_nested_share_and_home(self):
        """Priečinok, v ktorom leží iné zdieľanie alebo domov appky, sa nedá zmazať a kľúč nevidno."""
        self.b.shares.append(SimpleNamespace(path=str(self.b.dir), name="Všade", mode="full", enabled=True))
        self.b.node.set_shares(self.b.shares)
        a, fp = self.a.node, self.peer
        self.assertNotIn("home", [i["name"] for i in a.list(fp, "Všade")])
        self.code("notfound", a.list, fp, "Všade/home")
        for name in ("read", "home"):
            with self.assertRaises(FastError):
                a.delete(fp, f"Všade/{name}")
        self.assertTrue((self.b.home / "identity.pem").exists() and self.b.disk["Čítanie"].exists())

    def test_locked_and_missing_source(self):
        good = [write(self.tmp / "s" / f"{i}.txt", b"x" * i) for i in range(5)]
        k = fast.kernel32
        h = k.CreateFileW(str(good[2]), 0x80000000, 0, None, 3, 0, None)        # nikto iný ho neotvorí
        try:
            got = self.wait(self.a, self.a.node.upload(self.peer, [str(self.tmp / "s"), str(self.tmp / "niet")], "Všetko"))
        finally:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(h))
        self.assertEqual(got["state"], "failed")
        self.assertEqual(sorted(got["errors"]), [["Všetko/s/2.txt", "io"], ["niet", "notfound"]])
        self.assertEqual(len(list((self.b.disk["Všetko"] / "s").iterdir())), 4)
        self.a.node.retry(got["id"])
        self.assertEqual(self.wait(self.a, got["id"])["state"], "done")

    def test_hostile_server_names(self):
        with self.assertRaises(Closed):
            self._items([{"items": [], "more": True}])
        bad = []
        items = [{"name": n, "dir": False, "size": 1, "mtime": 1} for n in ("ok", "../x", "a/../../x", "C:x", "nul", "a//b")]
        self.assertEqual([i["name"] for i in self._items([{"items": items, "more": False}], bad)], ["ok"])
        self.assertEqual(len(bad), 5)

    @staticmethod
    def _items(frames, bad=None):
        frames = iter(frames)
        return FastNode._read_items(SimpleNamespace(read=lambda t=None: next(frames)), tree=True, bad=bad)

    def test_slow_client_blocks_nobody(self):
        self.b.node.HANDSHAKE = 1.0
        mute = [socket.create_connection(("127.0.0.1", self.b.node.port)) for _ in range(5)]
        began = time.monotonic()
        self.assertEqual(len(self.a.node.list(self.peer, "")), 3)
        self.assertLess(time.monotonic() - began, 0.6)
        until(lambda: sum(s.fp is None for s in self.b.node._sessions) == 0, 3, "zavretie mlčiacich")
        for s in mute:
            s.close()

    def test_sweep(self):
        root = self.b.disk["Všetko"]
        old = write(root / "a" / ".wfs-0123456789abcdef.part", b"x", int(time.time()) - 8 * 86400)
        new = write(root / ".wfs-0123456789abcdef.part", b"x", int(time.time()))
        self.assertEqual({i["name"] for i in self.a.node.list(self.peer, "Všetko")}, {"a"})
        self.b.node._sweep(threading.Event())
        self.assertEqual((old.exists(), new.exists()), (False, True))


class Look(Base):
    def test_both_directions(self):
        self.pair()
        a, b, now = self.a.node, self.b.node, int(time.time())
        time.sleep(0.3)
        look = {"theme": "lagoon", "background": "waves", "sounds": False, "at": now - 50}
        a.set_look(look)
        self.assertEqual(until(lambda: self.b.kinds("look"))[-1], look)
        self.assertEqual(b.look, look)
        newer = look | {"theme": "dusk", "at": now - 20}
        b.set_look(newer)
        self.assertEqual(until(lambda: self.a.kinds("look"))[-1], newer)
        with Raw(b, a) as r:
            def send(**kw):
                return r.ask({"op": "look", "look": newer | kw})["look"]
            self.assertEqual(send(theme="royal"), newer)                            # rovnaký čas: platí server
            self.assertEqual(send(at=now + 90000, theme="royal"), newer)            # priveľmi v budúcnosti
            self.assertEqual(send(at=now - 10, theme="neon", sounds=True), newer | {"at": now - 10, "sounds": True})
            b.share_look = False
            self.assertEqual(r.ask({"op": "look", "look": newer | {"at": now}}), {"err": "denied"})
        with Raw(b, a) as r:
            self.assertNotIn("look", r.info)

    def test_offline_device_catches_up(self):
        self.pair()
        a, b, now = self.a.node, self.b.node, int(time.time())
        port = b.port
        b.stop()
        a.set_look({"theme": "forest", "background": "none", "sounds": True, "at": now - 5})
        self.b.start(port)
        a.list(b.fp, "")
        self.assertEqual(until(lambda: self.b.kinds("look"))[-1]["theme"], "forest")


class Mdns(unittest.TestCase):
    """Skutočné rozhranie, vymyslené meno, vlastný typ služby. Iné zariadenia test neoslovuje."""
    TYPE = "_wfstest._tcp"

    @classmethod
    def setUpClass(cls):
        import networks
        nets = networks.current_networks()
        if not nets:
            raise unittest.SkipTest("bez siete")
        cls.ip = nets[0].ip

    def other(self, *args):
        p = subprocess.Popen([sys.executable, __file__, "--advertise", self.ip, *args], stdin=subprocess.PIPE)
        self.addCleanup(lambda: (p.stdin.close(), p.wait(10)))
        return p

    def test_register_find_withdraw(self):
        d = mdns.Discovery(self.ip, service=self.TYPE)
        d.start()
        self.addCleanup(d.stop)
        name = f"Skúška {secrets.token_hex(2)}"

        def find(port):
            return next((x for x in d.devices() if x["port"] == port), None)
        one = self.other(name, "22101")
        got = until(lambda: find(22101), 10, "nájdenie")
        self.assertEqual(got["name"].lower(), name.lower())
        self.assertIn(self.ip, got["addrs"])
        self.assertEqual(got["txt"], {"v": "1", "id": "0123456789abcdef", "kind": "windows"})
        two = self.other(name, "22102")                         # rovnaké meno: Windows pridá príponu
        self.assertNotEqual(until(lambda: find(22102), 10, "rovnaké meno")["name"].lower(), name.lower())
        for p, port in ((two, 22102), (one, 22101)):
            p.stdin.close()
            until(lambda: not find(port), 10, "zmiznutie")
            self.assertEqual(p.wait(10), 0)
        crash = self.other(name, "22103")
        until(lambda: find(22103), 10, "nájdenie")
        crash.kill()
        until(lambda: not find(22103), 10, "zmiznutie po páde")

    def test_vanished_without_goodbye(self):
        """Vybitý mobil sa neodhlási. Zo zoznamu zmizne, keď dvakrát neodpovie."""
        d = mdns.Discovery(self.ip, service=self.TYPE)
        d.ASK_AFTER, d.ANSWER = 1, 1
        d.start()
        self.addCleanup(d.stop)
        d._seen(f"Duch {secrets.token_hex(2)}.{self.TYPE}.local", 22105, [self.ip], {"v": "1"})
        self.assertEqual(len(d.devices()), 1)
        until(lambda: not d.devices(), 25, "zmiznutie bez rozlúčky")

    def test_many_cycles(self):
        for i in range(15):
            d = mdns.Discovery(self.ip, service=self.TYPE)
            d.start()
            d.advertise(f"Cyklus {i}", 22104, {"v": "1"})
            time.sleep(0.04 * (i % 4))
            began = time.monotonic()
            d.stop()
            self.assertLess(time.monotonic() - began, 0.6)
        until(lambda: not mdns._live, 5, "uvoľnenie všetkých operácií")

    def test_nodes_find_each_other(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("WFS_TEST_DIR"), ignore_cleanup_errors=True) as d:
            net = ipaddress.ip_network(f"{self.ip}/24", strict=False)
            a, b = (FastNode(Path(d) / n, n) for n in ("Skúšobný ÚČET A", "Skúšobný ÚČET B"))
            try:
                a.start(self.ip, net, 22110, [])
                b.start(self.ip, net, 22111, [])
                for x, y in ((a, b), (b, a)):
                    got = until(lambda: next((n for n in x.nearby() if n["id"] == y.fp[:16]), None), 10)
                    self.assertEqual((got["addr"], got["port"], got["kind"], got["fp"]), (self.ip, y.port, "windows", None))
                    self.assertEqual(got["name"], y.name)
                    self.assertFalse(any(n["id"] == x.fp[:16] for n in x.nearby()))
                b.set_name("Iné Meno")
                until(lambda: any(n["name"] == "Iné Meno" for n in a.nearby()), 10, "nové meno")
                b.stop()
                until(lambda: not any(n["id"] == b.fp[:16] for n in a.nearby()), 10, "zmiznutie")
            finally:
                a.stop()
                b.stop()


def advertise(ip, name, port):
    d = mdns.Discovery(ip, service=Mdns.TYPE)
    d.advertise(name, int(port), {"v": "1", "id": "0123456789abcdef", "kind": "windows"})
    sys.stdin.read()
    d.stop(3)


class Speed(Base):
    def test_speed(self):
        self.pair()
        a, fp, src = self.a.node, self.b.node.fp, self.b.disk["Čítanie"]
        out = self.tmp / "out"
        out.mkdir()
        s, t = socket.socketpair()
        n, began = 0, time.perf_counter()
        threading.Thread(target=lambda: ([s.sendall(bytes(CH)) for _ in range(400)], s.close()), daemon=True).start()
        while got := t.recv(CH):
            n += len(got)
        print(f"\nholé TCP na tomto počítači   {n / 1e6 / (time.perf_counter() - began):6.0f} MB/s")
        block = secrets.token_bytes(1 << 20)
        with open(src / "v.bin", "wb") as f:
            for i in range(120):
                f.write(block)
        for i in range(1000):
            write(src / "m" / f"{i}.bin", secrets.token_bytes(8192))
        for label, run in (("sťahovanie 120 MB", lambda: a.download(fp, ["Čítanie/v.bin"], str(out))),
                           ("nahrávanie 120 MB", lambda: a.upload(fp, [str(out / "v.bin")], "Vkladanie")),
                           ("sťahovanie 1000 × 8 KB", lambda: a.download(fp, ["Čítanie/m"], str(out))),
                           ("nahrávanie 1000 × 8 KB", lambda: a.upload(fp, [str(out / "m")], "Vkladanie"))):
            began, cpu = time.perf_counter(), time.process_time()
            got = self.wait(self.a, run(), 120)
            took = time.perf_counter() - began
            self.assertEqual(got["state"], "done", got)
            print(f"{label:28} {got['bytes'] / 1e6 / took:6.0f} MB/s  {took:.2f} s, procesor {time.process_time() - cpu:.2f} s")


CH = 256 * 1024

if __name__ == "__main__":
    if sys.argv[1:2] == ["--advertise"]:
        advertise(*sys.argv[2:])
    elif sys.argv[1:2] == ["--speed"]:
        unittest.main(argv=[sys.argv[0], "Speed"])
    else:
        names = sys.argv[1:] or ["Vectors", "Pair", "Three", "Trust", "Files", "Look"]
        unittest.main(argv=[sys.argv[0], *names], verbosity=1)
