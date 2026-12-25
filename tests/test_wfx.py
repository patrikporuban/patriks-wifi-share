"""Zostavený plugin pre Total Commander, volaný presne tak, ako ho volá Total Commander.
Najprv: totalcmd/build.ps1. Spustenie: python tests/test_wfx.py [cesta k WiFiShare.wfx64]"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from ctypes import wintypes as w
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commander as tc  # noqa: E402
import test_fast as tf  # noqa: E402
import commander  # noqa: E402
import core  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty

DLL = sys.argv.pop(1) if len(sys.argv) > 1 and sys.argv[1].endswith("wfx64") else \
    os.path.join(tempfile.gettempdir(), "wifishare-plugin", "out", "WiFiShare.wfx64")
OK, EXISTS, NOTFOUND, READERROR, WRITEERROR, USERABORT, NOTSUPPORTED = range(7)
OVERWRITE, MOVE = 1, 4
NONE = ctypes.c_void_p(-1).value
PROGRESS = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_int, w.LPWSTR, w.LPWSTR, ctypes.c_int)
LOG = ctypes.WINFUNCTYPE(None, ctypes.c_int, ctypes.c_int, w.LPWSTR)
REQUEST = ctypes.WINFUNCTYPE(w.BOOL, ctypes.c_int, ctypes.c_int, w.LPWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_int)
P = "\\Druhý\\Všetko\\"

dll = ctypes.WinDLL(DLL, use_last_error=True)
S, I = w.LPWSTR, ctypes.c_int
FIND = ctypes.POINTER(w.WIN32_FIND_DATAW)
for name, res, *args in (
        ("FsInitW", I, I, PROGRESS, LOG, REQUEST), ("FsFindFirstW", ctypes.c_void_p, S, FIND), ("FsFindNextW", w.BOOL, ctypes.c_void_p, FIND),
        ("FsFindClose", I, ctypes.c_void_p), ("FsMkDirW", w.BOOL, S), ("FsDeleteFileW", w.BOOL, S), ("FsRemoveDirW", w.BOOL, S),
        ("FsRenMovFileW", I, S, S, w.BOOL, w.BOOL, ctypes.c_void_p), ("FsGetFileW", I, S, S, I, ctypes.c_void_p), ("FsPutFileW", I, S, S, I),
        ("FsExecuteFileW", I, w.HWND, S, S), ("FsGetPreviewBitmapW", I, S, I, I, ctypes.POINTER(w.HBITMAP)),
    ("FsExtractCustomIconW", I, S, I, ctypes.POINTER(w.HICON)), ("FsGetPreviewBitmap", I, ctypes.c_char_p, I, I, ctypes.POINTER(w.HBITMAP)), ("FsGetBackgroundFlags", I), ("FsGetDefRootName", None, ctypes.c_char_p, I)):
    f = getattr(dll, name)
    f.restype, f.argtypes = res, args


class Plugin(tc.Rig):
    def setUp(self):
        super().setUp()
        os.environ["WIFISHARE_PIPE"] = self.name.rpartition("\\")[2]
        self.addCleanup(os.environ.pop, "WIFISHARE_PIPE", None)
        self.steps, self.logs, self.boxes, self.stop_at = [], [], [], 101

        def progress(nr, a, b, percent):
            self.steps.append((nr, a, b, percent))
            return int(percent >= self.stop_at)
        self.keep = (PROGRESS(progress), LOG(lambda nr, kind, text: self.logs.append((kind, text))),
                     REQUEST(lambda nr, kind, title, text, back, size: self.boxes.append((kind, title, text)) or 1))
        self.assertEqual(dll.FsInitW(7, *self.keep), 0)

    def dir(self, path):
        d, out = w.WIN32_FIND_DATAW(), {}
        h = dll.FsFindFirstW(path, ctypes.byref(d))
        if h == NONE:
            return ctypes.get_last_error()
        while True:
            t = d.ftLastWriteTime.dwHighDateTime << 32 | d.ftLastWriteTime.dwLowDateTime
            out[d.cFileName] = (bool(d.dwFileAttributes & 16), d.nFileSizeHigh << 32 | d.nFileSizeLow, t // 10**7 - 11644473600)
            if not dll.FsFindNextW(h, ctypes.byref(d)):
                break
        self.assertEqual(ctypes.get_last_error(), 18)
        dll.FsFindClose(h)
        return out

    def test_browse(self):
        self.assertEqual({k: v[0] for k, v in self.dir("\\").items()}, {"Druhý": True})
        self.assertEqual(set(self.dir("\\Druhý")), set(tf.MODES))
        tc.big(self.full / "ž 漢 😃.bin", 5 << 30)
        os.utime(self.full / "ž 漢 😃.bin", (tf.T0, tf.T0))
        (self.full / "d").mkdir()
        got = self.dir(P[:-1])
        self.assertEqual((got["ž 漢 😃.bin"], got["d"][0]), ((False, 5 << 30, tf.T0), True))
        self.assertEqual(self.dir(P + "d"), 18, "prázdny priečinok nie je chyba")
        self.assertEqual(self.dir(P + "nie je"), 3)
        self.assertEqual([b[2] for b in self.boxes], ["Už tam nie je."])
        name = ctypes.create_string_buffer(50)
        dll.FsGetDefRootName(name, 50)
        self.assertEqual((name.value, dll.FsGetBackgroundFlags()), (b"Patrik's WiFi Share", 3))
        self.assertEqual([dll.FsExecuteFileW(None, P + "a", v) for v in ("open", "properties", "quote dir")], [-1, 1, 1])

    def test_device_icons(self):
        icons = {}
        for kind in ("windows", "android"):
            with mock.patch.dict(self.a.node._paired[self.b.node.fp], kind=kind):
                self.dir("\\")
                icon = w.HICON()
                self.assertEqual([dll.FsExtractCustomIconW(p, 1, ctypes.byref(icon)) for p in ("\\Druhý\\", "\\Druhý\\Všetko", "\\..\\", "\\")], [1, 0, 0, 0])
                icons[kind] = icon.value
        self.assertTrue(all(icons.values()))
        self.assertNotEqual(*icons.values())

    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS") or os.environ.get("WFS_CLIPBOARD"), "prepísal by schránku")
    def test_button(self):
        """Alt+Enter na zariadení pripraví tlačidlo pre hornú lištu."""
        self.dir("\\")
        for language, word in (("sk", "Prilepiť"), ("cs", "Vložit"), ("en", "Paste")):
            (self.tmp / "config.json").write_text(json.dumps({"language": language}), "utf-8")
            with mock.patch.dict(os.environ, WIFISHARE_HOME=str(self.tmp)):
                self.assertEqual(dll.FsExecuteFileW(None, "\\Druhý", "properties"), 0)
            self.assertIn(word, self.boxes[-1][2])
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        u.GetClipboardData.restype = k.GlobalLock.restype = ctypes.c_void_p
        self.assertTrue(u.OpenClipboard(None))
        try:
            got = ctypes.wstring_at(k.GlobalLock(ctypes.c_void_p(u.GetClipboardData(13)))).split("\r\n")
        finally:
            u.CloseClipboard()
        self.assertEqual(got[:3], ["TOTALCMD#BAR#DATA", "cd \\\\\\Patrik's WiFi Share\\Druhý\\", ""])
        icon, _, number = got[3].rpartition(",")
        self.assertTrue(os.path.samefile(icon, DLL), icon)              # cesta smie byť krátka aj dlhá
        self.assertEqual((number, got[4]), ("2", "Druhý"))

    def test_many_files(self):
        for n in range(3000):
            (self.full / f"{n:05}.txt").touch()
        self.assertEqual(len(self.dir(P)), 3000)

    def test_copy(self):
        data = os.urandom(2_000_000)
        src, back = tf.write(self.tmp / "src" / "ž.bin", data, tf.T0 + 7), self.out / "ž.bin"
        self.assertEqual(dll.FsPutFileW(str(src), P + "nový\\ž.bin", 0), OK)
        self.assertEqual((self.steps[0], self.steps[-1][3]), ((7, str(src), P + "nový\\ž.bin", 0), 100))
        self.assertEqual(dll.FsGetFileW(P + "nový\\ž.bin", str(back), 0, None), OK)
        self.assertEqual((back.read_bytes(), int(back.stat().st_mtime)), (data, tf.T0 + 7))
        tf.write(src, b"novsie", tf.T0 + 9)
        self.assertEqual(dll.FsPutFileW(str(src), P + "nový\\ž.bin", 0), EXISTS)
        self.assertEqual(dll.FsPutFileW(str(src), P + "nový\\ž.bin", OVERWRITE), OK)
        self.assertEqual(dll.FsGetFileW(P + "nový\\ž.bin", str(back), 0, None), EXISTS)
        self.assertEqual(back.read_bytes(), data)
        self.assertEqual(dll.FsGetFileW(P + "nový\\ž.bin", str(back), OVERWRITE, None), OK)
        self.assertEqual(back.read_bytes(), b"novsie")
        self.assertEqual(dll.FsPutFileW(str(src), "\\Druhý\\Čítanie\\a", 0), NOTSUPPORTED)
        self.assertEqual(dll.FsGetFileW(P + "nie je", str(self.out / "x"), 0, None), NOTFOUND)
        self.clean()

    def test_move(self):
        src = tf.write(self.tmp / "src" / "a.txt", b"a")
        self.assertEqual(dll.FsPutFileW(str(src), P + "a.txt", MOVE), OK)
        self.assertEqual((src.exists(), (self.full / "a.txt").read_bytes()), (False, b"a"))
        self.assertEqual(dll.FsGetFileW(P + "a.txt", str(self.out / "a.txt"), MOVE, None), OK)
        self.assertEqual(((self.full / "a.txt").exists(), (self.out / "a.txt").read_bytes()), (False, b"a"))
        tf.write(self.ro / "r.txt", b"r")
        self.assertEqual(dll.FsGetFileW("\\Druhý\\Čítanie\\r.txt", str(self.out / "r.txt"), MOVE, None), NOTSUPPORTED)
        self.assertTrue((self.ro / "r.txt").exists() and (self.out / "r.txt").exists())
        tf.write(self.out / "b.txt", b"moje"), tf.write(self.full / "b.txt", b"ich")
        self.assertEqual(dll.FsGetFileW(P + "b.txt", str(self.out / "b.txt"), MOVE, None), EXISTS)
        self.assertEqual(dll.FsPutFileW(str(self.out / "b.txt"), P + "b.txt", MOVE), EXISTS)
        self.assertEqual(((self.out / "b.txt").read_bytes(), (self.full / "b.txt").read_bytes()), (b"moje", b"ich"))

    def test_cancel(self):
        tc.big(self.full / "v.bin", 900 << 20)
        self.stop_at = 1
        self.assertEqual(dll.FsGetFileW(P + "v.bin", str(self.out / "v.bin"), 0, None), USERABORT)
        tf.until(lambda: not list(self.out.iterdir()), 20, "upratané")
        self.assertTrue(self.dir("\\"))
        self.stop_at = 0
        self.assertEqual(dll.FsGetFileW(P + "v.bin", str(self.out / "v.bin"), 0, None), USERABORT)

    def test_changes(self):
        self.assertTrue(dll.FsMkDirW(P + "d"))
        tf.write(self.full / "d/a.txt", b"a"), tf.write(self.full / "b.txt", b"b")
        self.assertFalse(dll.FsRemoveDirW(P + "d"))
        self.assertTrue((self.full / "d/a.txt").exists())
        self.assertEqual(dll.FsRenMovFileW(P + "d\\a.txt", P + "b.txt", True, False, None), EXISTS)
        self.assertEqual(dll.FsRenMovFileW(P + "d\\a.txt", P + "c.txt", False, False, None), NOTSUPPORTED)
        self.assertEqual(dll.FsRenMovFileW(P + "d\\a.txt", P + "b.txt", True, True, None), OK)
        self.assertEqual((self.full / "b.txt").read_bytes(), b"a")
        self.assertTrue(dll.FsDeleteFileW(P + "b.txt") and dll.FsRemoveDirW(P + "d"))
        self.assertEqual(list(self.full.iterdir()), [])

    def test_thumb(self):
        from PIL import Image
        Image.new("RGB", (400, 200), (255, 0, 0)).save(self.full / "a.png")
        tf.write(self.full / "a.txt")
        bmp = w.HBITMAP()
        self.assertEqual(dll.FsGetPreviewBitmapW(P + "a.png", 100, 120, ctypes.byref(bmp)), 1)
        px, gdi = (ctypes.c_ubyte * 20000)(), ctypes.windll.gdi32
        self.assertEqual(gdi.GetBitmapBits(bmp, 20000, px), 20000)
        self.assertTrue(px[0] < 9 and px[2] > 245)
        self.assertEqual(set(px[3::4]), {255}, "priehľadný náhľad by bol čierny")
        gdi.DeleteObject(bmp)
        self.assertEqual(dll.FsGetPreviewBitmapW(P + "a.txt", 100, 100, ctypes.byref(bmp)), 0)

    def test_threads(self):
        """Kopírovanie na pozadí a prezeranie naraz."""
        for n in range(40):
            tf.write(self.full / f"{n}.txt", b"%d" % n * 1000)
        codes = []

        def copy(k):
            for n in range(k, 40, 4):
                codes.append(dll.FsGetFileW(f"{P}{n}.txt", str(self.out / f"{n}.txt"), 0, None))
        ts = [threading.Thread(target=copy, args=(k,)) for k in range(4)]
        [t.start() for t in ts]
        while any(t.is_alive() for t in ts):
            self.assertEqual(len(self.dir(P)), 40)
        self.assertEqual(codes, [OK] * 40)
        self.assertTrue(all((self.out / f"{n}.txt").read_bytes() == b"%d" % n * 1000 for n in range(40)))

    def test_app_restarted(self):
        """Odložené spojenie medzitým zavrela appka, plugin si potichu otvorí nové."""
        self.assertTrue(self.dir("\\"))
        with mock.patch.object(commander.Pipe, "request", side_effect=EOFError):
            self.dir("\\")
            time.sleep(0.3)
        self.boxes.clear()
        self.assertEqual(set(self.dir("\\")), {"Druhý"})
        self.assertEqual(self.boxes, [])

    def test_app_not_running(self):
        code = ("import ctypes,sys;from ctypes import wintypes as w;d=ctypes.WinDLL(sys.argv[1],use_last_error=True);"
                "R=ctypes.WINFUNCTYPE(w.BOOL,ctypes.c_int,ctypes.c_int,w.LPWSTR,w.LPWSTR,ctypes.c_void_p,ctypes.c_int);"
                "r=R(lambda n,k,a,b,c,m:print(k,b) or 1);d.FsInitW(1,None,None,r);d.FsFindFirstW.restype=ctypes.c_void_p;"
                "print(d.FsFindFirstW('\\\\',ctypes.byref(w.WIN32_FIND_DATAW()))==2**64-1,ctypes.get_last_error())")
        home = Path(tempfile.mkdtemp(prefix="wfs-wfx-", dir=os.environ.get("WFS_TEST_DIR")))
        sk, en = "Appka Patrik's WiFi Share nebeží. Spusti ju a skús to znova.", "Patrik's WiFi Share is not running. Start it and try again."
        for language, text in ((None, en), ("sk", sk), ("en", en), ("cs", "Appka Patrik's WiFi Share neběží. Spusť ji a zkus to znovu."), ("xx", en)):
            with self.subTest(language):
                if language:                   # jazyk si plugin číta zo skutočných nastavení appky; ani podobný text v hesle ho nepomýli
                    with mock.patch.object(core, "HOME", home), mock.patch.object(core, "CONFIG_PATH", home / "config.json"):
                        core.Config(language=language, password='"language": "en"').save()
                out = subprocess.run([sys.executable, "-c", code, DLL], capture_output=True, encoding="utf-8", timeout=30,
                                     env=os.environ | {"WIFISHARE_PIPE": "WiFiShare-nie-je", "PYTHONIOENCODING": "utf-8", "WIFISHARE_HOME": str(home)})
                self.assertEqual(out.stdout.split("\n")[:2], [f"8 {text}", "True 18"], out.stderr)


if __name__ == "__main__":
    unittest.main()
