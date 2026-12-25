"""Šifrované FTP: predvolene povinné, nešifrované len po povolení. Spustenie: python tests/test_ftps.py"""
import _winapi
import ftplib
import io
import ipaddress
import logging
import os
import re
import socket
import ssl
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
TMP = Path(tempfile.mkdtemp(prefix="wfs-ftps-", dir=os.environ.get("WFS_TEST_DIR")))
(TMP / "skutocny").mkdir()
_winapi.CreateJunction(str(TMP / "skutocny"), str(TMP / "odkaz"))     # profil na presmerovanej ceste
os.environ["WIFISHARE_HOME"] = str(TMP / "odkaz" / "home")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "wifishare"))
import core  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty

logging.disable(logging.CRITICAL)
PORT = 22331
NET = types.SimpleNamespace(ip="127.0.0.1", name="test", subnet=ipaddress.ip_network("127.0.0.0/8"))
DATA = os.urandom(3_000_000)


def context(top=None):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE      # certifikát si vydáva appka sama
    if top:
        ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        ctx.maximum_version = top
    return ctx


class Ftps(unittest.TestCase):
    plain = False

    def setUp(self):
        core.HOME.mkdir(parents=True, exist_ok=True)
        self.folder = TMP / "Fotky"
        self.folder.mkdir(exist_ok=True)
        (self.folder / "a.bin").write_bytes(DATA)
        cfg = core.Config(username="u", password="heslo-1", port=PORT, passive_from=22340, passive_to=22360, ftp_plain=self.plain)
        self.srv = core.ShareServer()
        self.srv.start(cfg, NET, [core.Share(str(self.folder), "Fotky", "upload")])
        self.assertIsNone(self.srv.error)

    def tearDown(self):
        self.srv.stop()
        (self.folder / "b.bin").unlink(missing_ok=True)

    def tls(self, **k):
        f = ftplib.FTP_TLS(context=context(**k), timeout=8)
        f.encoding = "utf-8"
        f.connect("127.0.0.1", PORT)
        return f

    def plain_login(self):
        f = ftplib.FTP(timeout=8)
        f.connect("127.0.0.1", PORT)
        f.login("u", "heslo-1")
        return f


class Default(Ftps):
    def test_default_is_encrypted_only(self):
        self.assertFalse(core.Config().ftp_plain)
        self.assertEqual(self.srv.url, f"ftpes://127.0.0.1:{PORT}")

    def test_plain_login_refused(self):
        with self.assertRaisesRegex(ftplib.error_perm, "TLS required"):
            self.plain_login()

    def test_transfer_both_ways(self):
        f = self.tls()
        f.login("u", "heslo-1")
        f.prot_p()
        self.assertIn(f.sock.version(), ("TLSv1.2", "TLSv1.3"))
        got = io.BytesIO()
        f.retrbinary("RETR Fotky/a.bin", got.write)
        self.assertEqual(got.getvalue(), DATA)
        f.storbinary("STOR Fotky/b.bin", io.BytesIO(DATA))
        time.sleep(.3)
        self.assertEqual((self.folder / "b.bin").read_bytes(), DATA)
        self.assertTrue(self.srv.clients.list({})[0]["secure"])
        with self.assertRaises(ftplib.error_perm):                  # ani šifrované spojenie neprepíše cudzí súbor
            f.storbinary("STOR Fotky/a.bin", io.BytesIO(b"x"))
        f.quit()

    def test_helper_files_are_not_listed(self):
        """Rozrobené prenosy ani staršie verzie zo synchronizácie vo výpise nie sú."""
        (self.folder / ".wfs-sync").mkdir(exist_ok=True)
        (self.folder / ".wfs-0123456789abcdef.part").touch()
        f = self.tls()
        f.login("u", "heslo-1")
        f.prot_p()
        self.assertEqual([n for n, _ in f.mlsd("/Fotky") if n not in (".", "..")], ["a.bin"])
        self.assertEqual([n.rpartition("/")[2] for n in f.nlst("/Fotky")], ["a.bin"])
        f.quit()

    def test_open_data_channel_refused(self):
        f = self.tls()
        f.login("u", "heslo-1")
        with self.assertRaisesRegex(ftplib.error_perm, "data channel"):
            f.nlst()

    def test_old_tls_refused(self):
        f = self.tls(top=ssl.TLSVersion.TLSv1_1)
        with self.assertRaises((ssl.SSLError, OSError, EOFError)):
            f.login("u", "heslo-1")

    def test_wrong_password(self):
        f = self.tls()
        with self.assertRaises(ftplib.error_perm):
            f.login("u", "zle")

    def test_certificate_stays_and_is_not_the_device_key(self):
        def fingerprint():
            f = self.tls()
            f.auth()
            return f.sock.getpeercert(True)
        first = fingerprint()
        self.tearDown()
        self.setUp()
        self.assertEqual(first, fingerprint())
        other = core.HOME / "identity.pem"
        if other.exists():
            self.assertNotEqual(first, ssl.PEM_cert_to_DER_cert(re.search("-----BEGIN CERT.*", other.read_text(), re.S)[0]))

    def test_broken_certificate_is_replaced(self):
        self.srv.stop()
        (core.HOME / "ftps.pem").write_text("nezmysel")
        self.setUp()
        self.tls().login("u", "heslo-1")


class PlainAllowed(Ftps):
    plain = True

    def test_both_work(self):
        self.assertEqual(self.srv.url, f"ftp://127.0.0.1:{PORT}")
        f = self.plain_login()
        self.assertEqual(f.nlst("Fotky"), ["a.bin"])
        self.assertFalse(self.srv.clients.list({})[0]["secure"])
        f.quit()
        g = self.tls()
        g.login("u", "heslo-1")
        g.prot_p()
        self.assertEqual(g.nlst("Fotky"), ["a.bin"])


class Missing(unittest.TestCase):
    def test_never_falls_back_silently(self):
        keep, core.TLS_FTPHandler = core.TLS_FTPHandler, None
        try:
            srv = core.ShareServer()
            srv.start(core.Config(username="u", password="p", port=PORT), NET, [core.Share(str(TMP), "x", "read")])
            self.assertFalse(srv.running)
            self.assertIn("Šifrované FTP", srv.error)
        finally:
            core.TLS_FTPHandler = keep


if __name__ == "__main__":
    unittest.main(verbosity=1)
