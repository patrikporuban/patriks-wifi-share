"""Spojenie appky s pluginom pre Total Commander: skutočná rúra a dva uzly na 127.0.0.1.
Spustenie: python tests/test_commander.py"""
import ctypes
import msvcrt
import os
import secrets
import struct
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fast as tf  # noqa: E402
import commander  # noqa: E402
import fast  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty

DEV = "/Druhý"


def big(path, size):
    """Veľký súbor, ktorý na disku nezaberá miesto. (truncate() by na Windows naozaj zapisoval nuly.)"""
    k = ctypes.windll.kernel32
    with open(path, "wb") as f:
        h, n = ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())), ctypes.c_ulong()
        assert k.DeviceIoControl(h, 0x900C4, None, 0, None, 0, ctypes.byref(n), None), "FSCTL_SET_SPARSE"
        assert k.SetFilePointerEx(h, ctypes.c_longlong(size), None, 0) and k.SetEndOfFile(h), "SetEndOfFile"


class Client:
    """To isté, čo robí plugin."""

    def __init__(self, name):
        for _ in range(100):
            try:
                self.f = open(name, "r+b", buffering=0)
                return
            except OSError:
                time.sleep(0.02)
        raise AssertionError("rúra nejde otvoriť")

    def read(self, n):
        out = b""
        while len(out) < n:
            part = self.f.read(n - len(out))
            if not part:
                raise EOFError
            out += part
        return out

    def frame(self):
        return self.read(struct.unpack("<I", self.read(4))[0])

    def send(self, *fields):
        self.f.write(commander.pack("1", *fields))

    def answer(self, progress=lambda done, size: None):
        while True:
            a = self.frame().decode("utf-16-le", "surrogatepass")[:-1].split("\0")
            if a[0] != "p":
                return a
            progress(int(a[1]), int(a[2]))

    def ask(self, *fields):
        self.send(*fields)
        return self.answer()

    def close(self):
        self.f.close()


class Rig(tf.Base):
    """Dva prepojené uzly a rúra. Používa ho aj test_wfx.py."""

    def setUp(self):
        super().setUp()
        self.pair()
        self.name = "\\\\.\\pipe\\WiFiShare-test-" + secrets.token_hex(6)
        self.server = commander.Server(lambda: self.a.node, self.name)
        self.assertTrue(self.server.start())
        self.addCleanup(self.server.stop)
        self.c = self.client()
        self.out = self.tmp / "von"
        self.out.mkdir()
        self.full, self.up, self.ro = (self.b.disk[n] for n in ("Všetko", "Vkladanie", "Čítanie"))

    def client(self):
        c = Client(self.name)
        self.addCleanup(c.close)
        return c

    def ok(self, *f):
        a = self.c.ask(*f)
        self.assertEqual(a[0], "ok", a)
        return a[1:]

    def bad(self, code, *f):
        a = self.c.ask(*f)
        self.assertEqual(a[:2], ["err", code], a)
        self.assertTrue(a[2])

    def names(self, path):
        a = self.ok("list", path)
        return {a[i + 3]: (a[i], int(a[i + 1]), int(a[i + 2])) for i in range(0, len(a), 4)}

    def clean(self):
        """Nikde nezostal pomocný súbor."""
        left = [p for d in (self.out, self.full, self.up, self.ro) for p in d.rglob("*") if ".wfs" in p.name]
        self.assertEqual(left, [])


class Commander(Rig):
    def test_browse(self):
        self.assertEqual(self.ok("devices")[:2], ["Druhý", "1"])
        self.assertEqual(set(self.names(DEV)), set(tf.MODES))
        tf.write(self.full / "ž ô 漢 😃.txt", b"12345", tf.T0)
        (self.full / "prázdny").mkdir()
        self.assertEqual(self.names(DEV + "/Všetko"), {"ž ô 漢 😃.txt": ("f", 5, tf.T0), "prázdny": ("d", 0, 0)})
        tf.write(self.full / "s/.wfs-sync/1/versions/a.txt")
        self.assertEqual(self.names(DEV + "/Všetko/s"), {}, "verzie zo synchronizácie nevidno")
        self.bad("notempty", "rmdir", DEV + "/Všetko/s")
        self.assertTrue((self.full / "s/.wfs-sync/1/versions/a.txt").exists())
        for path in ("/Iné", "/", ""):
            self.bad("device", "list", path)
        self.bad("notfound", "list", DEV + "/Všetko/nie je")
        self.assertIn(self.c.ask("list", DEV + "/Všetko/../..")[1], ("badpath", "notfound"))

    def test_names(self):
        d = [{"fp": "3", "name": "a/b"}, {"fp": "1", "name": "PC"}, {"fp": "2", "name": "pc"}, {"fp": "4", "name": ".. "}]
        self.assertEqual({k: v["fp"] for k, v in commander.device_names(d).items()},
                         {"PC": "1", "pc (2)": "2", "a_b": "3", "Zariadenie": "4"})

    def test_copy(self):
        data = os.urandom(3_000_000)
        src = tf.write(self.tmp / "src" / "žltá.bin", data, tf.T0 + 7)
        there, back = DEV + "/Všetko/nový/žltá.bin", self.out / "späť.bin"
        self.ok("put", str(src), there, "0")
        self.assertEqual((self.full / "nový/žltá.bin").read_bytes(), data)
        self.ok("get", there, str(back), "0")
        self.assertEqual((back.read_bytes(), int(back.stat().st_mtime)), (data, tf.T0 + 7))
        for size in (0, 1):
            f = tf.write(self.tmp / "src" / f"{size}", b"x" * size)
            self.ok("put", str(f), f"{DEV}/Vkladanie/{size}", "0")
            self.ok("get", f"{DEV}/Vkladanie/{size}", str(self.out / str(size)), "0")
            self.assertEqual((self.out / str(size)).stat().st_size, size)
        self.clean()

    def test_never_replaces_unasked(self):
        src, mine = tf.write(self.tmp / "src" / "a.txt", b"nove", tf.T0 + 9), tf.write(self.out / "a.txt", b"moje")
        for d in (self.full, self.up):
            tf.write(d / "A.txt", b"stare")
        for d in ("Všetko", "Vkladanie"):
            self.bad("exists", "put", str(src), f"{DEV}/{d}/a.txt", "0")
        self.bad("exists", "get", DEV + "/Všetko/A.txt", str(mine), "0")
        self.assertEqual((mine.read_bytes(), (self.full / "A.txt").read_bytes()), (b"moje", b"stare"))
        self.assertEqual(self.c.ask("put", str(src), DEV + "/Vkladanie/a.txt", "1")[0], "err", "sem sa len pridáva")
        self.assertEqual((self.up / "A.txt").read_bytes(), b"stare")
        self.ok("put", str(src), DEV + "/Všetko/a.txt", "1")
        self.assertEqual([(p.name, p.read_bytes()) for p in self.full.iterdir()], [("A.txt", b"nove")])
        self.ok("get", DEV + "/Všetko/A.txt", str(mine), "1")
        self.assertEqual(mine.read_bytes(), b"nove")
        self.clean()

    def test_failed_get_keeps_old_file(self):
        tf.write(self.full / "a.txt", b"nove")
        mine = tf.write(self.out / "a.txt", b"moje")
        self.ok("list", DEV + "/Všetko")
        with mock.patch.object(self.a.node, "_get", side_effect=fast.Stop("nospace")):
            self.bad("nospace", "get", DEV + "/Všetko/a.txt", str(mine), "1")
        self.assertEqual(mine.read_bytes(), b"moje")
        self.clean()

    def test_modes(self):
        src = tf.write(self.tmp / "src" / "a.txt", b"x")
        tf.write(self.ro / "r.txt")
        tf.write(self.up / "u.txt")
        self.bad("denied", "put", str(src), DEV + "/Čítanie/a.txt", "0")
        for f in ("Čítanie/r.txt", "Vkladanie/u.txt"):
            self.bad("denied", "delete", f"{DEV}/{f}")
            self.bad("denied", "rename", f"{DEV}/{f}", f"{DEV}/{f}x", "0")
        for op in ("delete", "rmdir", "mkdir"):      # samotné zariadenie ani zdieľaný priečinok
            self.bad("denied", op, DEV)
            self.bad("denied", op, DEV + "/Všetko")
        self.assertTrue((self.ro / "r.txt").exists() and (self.up / "u.txt").exists())

    def test_delete_only_what_was_asked(self):
        """Zariadenie maže priečinky aj s obsahom, Total Commander čaká, že neprázdny ostane."""
        tf.write(self.full / "d/a.txt")
        self.bad("notempty", "rmdir", DEV + "/Všetko/d")
        self.bad("denied", "delete", DEV + "/Všetko/d")
        self.assertTrue((self.full / "d/a.txt").exists())
        self.ok("delete", DEV + "/Všetko/d/a.txt")
        self.ok("rmdir", DEV + "/Všetko/d")
        self.assertFalse((self.full / "d").exists())
        self.ok("mkdir", DEV + "/Všetko/nový")
        self.assertTrue((self.full / "nový").is_dir())

    def test_rename(self):
        P = DEV + "/Všetko/"
        tf.write(self.full / "a.txt", b"a"), tf.write(self.full / "b.txt", b"b"), (self.full / "d").mkdir()
        self.bad("exists", "rename", P + "a.txt", P + "b.txt", "0")
        self.bad("exists", "rename", P + "a.txt", P + "d", "1")
        self.ok("rename", P + "a.txt", P + "b.txt", "1")
        self.ok("rename", P + "b.txt", P + "B.txt", "0")
        self.assertEqual({p.name: p.is_dir() or p.read_bytes() for p in self.full.iterdir()}, {"B.txt": b"a", "d": True})
        self.bad("notfound", "rename", P + "nie je", P + "B.txt", "1")
        self.assertEqual((self.full / "B.txt").read_bytes(), b"a", "pôvodný sa vrátil")
        self.clean()

    def test_cancel(self):
        """Zavretá rúra prenos zruší a nič po ňom nezostane ani tu, ani v cieli."""
        big(self.full / "velky.bin", 900 << 20)
        c = self.client()
        c.send("get", DEV + "/Všetko/velky.bin", str(self.out / "v.bin"), "0")
        seen = []
        while not seen or not seen[-1]:
            a = c.frame().decode("utf-16-le")[:-1].split("\0")
            self.assertEqual(a[0], "p", a)
            seen.append(int(a[1]))
        c.close()
        tf.until(lambda: not any(t.name == "commander-copy" for t in threading.enumerate()), 20)
        tf.until(lambda: not list(self.out.iterdir()), 5, "upratané")
        self.ok("devices")

    def test_wire_is_reused_and_survives_loss(self):
        for n in range(30):
            tf.write(self.full / f"{n}.txt", b"%d" % n)
        with mock.patch.object(self.a.node, "_connect", wraps=self.a.node._connect) as m:
            for n in range(30):
                self.ok("get", f"{DEV}/Všetko/{n}.txt", str(self.out / f"{n}.txt"), "0")
                if n == 14:
                    for s in list(self.b.node._sessions):
                        s.abort()
        self.assertEqual(m.call_count, 2)
        self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, {f"{n}.txt": b"%d" % n for n in range(30)})

    def test_thumb(self):
        from PIL import Image
        Image.new("RGB", (400, 200), (255, 0, 0)).save(self.full / "a.png")
        self.assertEqual(self.ok("thumb", DEV + "/Všetko/a.png", "100"), ["100", "50"])
        px = self.c.frame()
        self.assertEqual(len(px), 100 * 50 * 4)
        self.assertTrue(px[0] < 9 and px[1] < 9 and px[2] > 245, px[:4])
        tf.write(self.full / "b.txt")
        self.assertEqual(self.c.ask("thumb", DEV + "/Všetko/b.txt", "100")[0], "err")

    def test_garbage(self):
        for raw in (b"", b"\0\0\0\0", b"\xff" * 8, struct.pack("<I", 6) + b"abcdef", struct.pack("<I", 5) + b"abcde",
                    commander.pack("2", "devices")):
            c = self.client()
            if raw:
                c.f.write(raw)
            c.close()
        for f in (("x",), ("run",), ("list",), ("list", "a", "b"), ("__init__", "a", "b")):
            self.bad("unsupported", *f)
        for f in (("get", DEV + "/Všetko/a", "rel.txt", "0"), ("put", "rel.txt", DEV + "/Všetko/a", "0")):
            self.bad("badpath", *f)
        self.ok("devices")

    def test_app_without_node_and_other_user(self):
        with mock.patch.object(self.server, "node", lambda: None):
            self.bad("off", "devices")
        self.assertFalse(commander.Server(lambda: None, self.name).start(), "to isté meno druhý raz nejde")
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "$p=New-Object IO.Pipes.NamedPipeClientStream('.',$env:N,[IO.Pipes.PipeDirection]::InOut); $p.Connect(3000);"
                              "$p.GetAccessControl().GetSecurityDescriptorSddlForm('Access');"
                              # Vstavaného správcu Windows vypíše skratkou LA, preto rovnakým prevodom prejde aj to, čo čakáme.
                              "(New-Object Security.AccessControl.RawSecurityDescriptor $env:WANT).GetSddlForm('Access')"],
                             env=os.environ | {"N": self.name.rpartition("\\")[2], "WANT": f"D:P(D;;FA;;;NU)(A;;FA;;;{commander.user_sid()})"},
                             capture_output=True, text=True, timeout=30).stdout.split()
        self.assertEqual(len(out), 2, out)
        self.assertEqual(out[0], out[1])


if __name__ == "__main__":
    unittest.main()
