"""Referenčný partner pre PROTOCOL.md. Napísaný len podľa protokolu, iba štandardná knižnica.

Slúži na porovnanie s ozajstnými implementáciami: jasnosť má prednosť pred rýchlosťou.

    python ref_peer.py serve <priečinok> --port 22200 --home <domov> [--mode full] [--auto-accept]
    python ref_peer.py pair 127.0.0.1:22200 --home <domov> [--auto-accept]
    python ref_peer.py list|tree 127.0.0.1:22200 <cesta> --home <domov>
    python ref_peer.py get 127.0.0.1:22200 <cesta> <cieľ> --home <domov>
    python ref_peer.py put 127.0.0.1:22200 <súbor> <priečinok> --home <domov>
    python ref_peer.py qr "wfs:1:127.0.0.1:22200:..." --home <domov>      prepojí sa podľa textu z QR kódu

--auto-accept je iba na testy: potvrdí párovanie bez človeka.
"""
import argparse
import base64
import errno
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import select
import shutil
import socket
import ssl
import struct
import sys
import threading
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

MAX_J = MAX_D = 1 << 20
CHUNK = 256 * 1024
PAGE = 500
MAX_FILES = 1000
MAX_ITEMS = 200_000
THEMES = {"royal", "midnight", "lagoon", "forest", "dusk", "graphite"}
BACKGROUNDS = {"none", "dots", "waves", "veil"}
CAN = ("note", "thumb", "find", "qr")
MAX_THUMB = 262_144
PART = re.compile(r"\.wfs-.*\.part", re.I | re.S)


class PeerError(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"{code}: {msg}" if msg else code)
        self.code = code


class Closed(Exception):
    """Spojenie skončilo alebo druhá strana porušila protokol."""


# --- 2. Identita: P-256 a X.509 v čistom Pythone ---------------------------------------------

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
OID_EC = bytes.fromhex("06072a8648ce3d0201")
OID_P256 = bytes.fromhex("06082a8648ce3d030107")
OID_ECDSA_SHA256 = bytes.fromhex("06082a8648ce3d040302")


def ec_add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if a[0] == b[0]:
        if (a[1] + b[1]) % P == 0:
            return None
        k = (3 * a[0] * a[0] - 3) * pow(2 * a[1], -1, P) % P
    else:
        k = (b[1] - a[1]) * pow(b[0] - a[0], -1, P) % P
    x = (k * k - a[0] - b[0]) % P
    return x, (k * (a[0] - x) - a[1]) % P


def ec_mul(k, pt):
    out = None
    while k:
        if k & 1:
            out = ec_add(out, pt)
        pt = ec_add(pt, pt)
        k >>= 1
    return out


def der(tag, *parts):
    body = b"".join(parts)
    n = len(body)
    if n < 128:
        return bytes([tag, n]) + body
    size = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(size)]) + size + body


def der_int(v):
    return der(2, v.to_bytes(v.bit_length() // 8 + 1, "big"))


def der_name(cn):
    return der(0x30, der(0x31, der(0x30, bytes.fromhex("0603550403"), der(0x0C, cn.encode()))))


def make_cert(cn="wfs", signer=None, issuer=None):
    """Vráti (der certifikátu, pem kľúča, číslo kľúča). signer = kľúč vydavateľa, inak podpíše sám seba."""
    d = secrets.randbelow(N - 1) + 1
    x, y = ec_mul(d, G)
    pub = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")
    alg = der(0x30, OID_ECDSA_SHA256)
    tbs = der(0x30, der(0xA0, der_int(2)), der_int(secrets.randbits(63) | 1), alg,
              der_name(issuer or cn),
              der(0x30, der(0x17, b"200101000000Z"), der(0x17, b"491231235959Z")),
              der_name(cn),
              der(0x30, der(0x30, OID_EC, OID_P256), der(3, b"\0", pub)))
    e = int.from_bytes(hashlib.sha256(tbs).digest(), "big")
    k = secrets.randbelow(N - 1) + 1
    r = ec_mul(k, G)[0] % N
    s = pow(k, -1, N) * (e + r * (signer or d)) % N
    cert = der(0x30, tbs, alg, der(3, b"\0", der(0x30, der_int(r), der_int(s))))
    key = der(0x30, der_int(1), der(4, d.to_bytes(32, "big")), der(0xA0, OID_P256),
              der(0xA1, der(3, b"\0", pub)))
    b64 = base64.encodebytes(key).decode()
    return cert, f"-----BEGIN EC PRIVATE KEY-----\n{b64}-----END EC PRIVATE KEY-----\n", d


def der_read(data, pos=0):
    """(značka, začiatok tela, koniec tela)"""
    if pos + 2 > len(data):
        raise ValueError("der")
    tag, n, pos = data[pos], data[pos + 1], pos + 2
    if n & 0x80:
        c = n & 0x7F
        if not 1 <= c <= 3 or pos + c > len(data):
            raise ValueError("der")
        n, pos = int.from_bytes(data[pos:pos + c], "big"), pos + c
    if pos + n > len(data):
        raise ValueError("der")
    return tag, pos, pos + n


def check_cert(data):
    """Certifikát musí byť X.509 s kľúčom P-256, inak ValueError."""
    tag, p, end = der_read(data)
    if tag != 0x30 or end != len(data):
        raise ValueError("x509")
    tag, p, tbs_end = der_read(data, p)
    fields = []
    while p < tbs_end:
        t, s, e = der_read(data, p)
        fields.append((t, p, e))
        p = e
    if fields and fields[0][0] == 0xA0:
        fields.pop(0)
    if len(fields) < 6:
        raise ValueError("x509")
    _, start, end = fields[5]
    _, s, e = der_read(data, start)
    spki, head = data[s:e], der(0x30, OID_EC, OID_P256)
    if not spki.startswith(head) or spki[len(head):len(head) + 4] != b"\x03\x42\x00\x04":
        raise ValueError("nie je P-256")
    x, y = (int.from_bytes(spki[len(head) + 4 + i:len(head) + 36 + i], "big") for i in (0, 32))
    if (y * y - (x * x * x - 3 * x + B)) % P:
        raise ValueError("bod nie je na krivke")
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_verify_locations(cadata=data)
    except ssl.SSLError as exc:
        raise ValueError("x509") from exc


def fp_of(cert):
    return hashlib.sha256(cert).hexdigest()


def commit_of(na):
    return hashlib.sha256(b"wfs-commit" + na).hexdigest()


def code_of(fpa, fpb, na, nb):
    d = hashlib.sha256(b"wfs-code" + bytes.fromhex(fpa) + bytes.fromhex(fpb) + na + nb).digest()
    return f"{int.from_bytes(d[:8], 'big') % 1_000_000:06d}"


def partial_name(peer_fp, target, size, mtime):
    text = f"{peer_fp}\n{target}\n{size}\n{mtime}"
    return f".wfs-{hashlib.sha256(text.encode()).hexdigest()[:16]}.part"


# --- 11. Voliteľné schopnosti -------------------------------------------------------------------

def proof_of(secret, fpa, fpb):
    return hmac.new(secret, b"wfs-qr" + bytes.fromhex(fpa) + bytes.fromhex(fpb), hashlib.sha256).hexdigest()


def parse_qr(text, subnet=None):
    """(adresa, port, fp, tajomstvo) z QR kódu, alebo ValueError. Adresa mimo vlastnej siete neplatí."""
    m = re.fullmatch(r"wfs:1:([0-9.]{7,15}):([0-9]{1,5}):([0-9a-f]{64}):([0-9a-f]{32})", text)
    if not m or not good_port(int(m[2])):
        raise ValueError("toto nie je kód WiFi Share")
    if subnet and ipaddress.IPv4Address(m[1]) not in subnet:
        raise ValueError("adresa mimo siete")
    return m[1], int(m[2]), m[3], bytes.fromhex(m[4])


def note_of(text):
    """Text správy bez riadiacich znakov, alebo PeerError badrequest."""
    if not isinstance(text, str):
        raise PeerError("badrequest", "text")
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise PeerError("badrequest", "unicode") from None
    if not 1 <= size <= 65536:
        raise PeerError("badrequest", "dĺžka")
    return text


def plain(text):
    """Bez veľkosti písmen a diakritiky."""
    text = unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def jpeg_size(data):
    """(šírka, výška) z hlavičky JPEG, inak ValueError."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError("nie je JPEG")
    pos = 2
    while pos + 9 <= len(data) and data[pos] == 0xFF:
        kind, size = data[pos + 1], int.from_bytes(data[pos + 2:pos + 4], "big")
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[pos + 7:pos + 9], "big"), int.from_bytes(data[pos + 5:pos + 7], "big")
        pos += 2 + size
    raise ValueError("bez rozmerov")


class Home:
    """Identita a spárované zariadenia v jednom priečinku."""

    def __init__(self, folder):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.cert_file, self.key_file = self.dir / "ref-cert.pem", self.dir / "ref-key.pem"
        if not self.key_file.exists():
            cert, key, _ = make_cert()
            self.cert_file.write_text(ssl.DER_cert_to_PEM_cert(cert))
            self.key_file.write_text(key)
        self.cert = ssl.PEM_cert_to_DER_cert(self.cert_file.read_text())
        self.fp = fp_of(self.cert)
        self.store = self.dir / "ref-paired.json"
        self.paired = json.loads(self.store.read_text("utf-8")) if self.store.exists() else {}
        self.can = {}                   # fp -> čo zariadenie naposledy ohlásilo v hello

    def add(self, cert, name, kind):
        with self.lock:
            fp = fp_of(cert)
            self.paired[fp] = {"fp": fp, "cert": base64.b64encode(cert).decode(), "name": name,
                               "kind": kind, "paired_at": int(time.time())}
            self.store.write_text(json.dumps(self.paired), "utf-8")
            return fp

    def remove(self, fp):
        with self.lock:
            self.paired.pop(fp, None)
            self.store.write_text(json.dumps(self.paired), "utf-8")


# --- 5. Rámce ---------------------------------------------------------------------------------

def clean(name):
    text = "".join(c for c in str(name) if c.isprintable())
    return text.encode("utf-8", "ignore").decode()[:40]


class Conn:
    def __init__(self, sock, idle=120.0):
        self.s, self.idle = sock, idle
        self.deadline = None

    def _exact(self, n):
        out = bytearray()
        while len(out) < n:
            left = self.idle
            if self.deadline is not None:
                left = min(left, self.deadline - time.monotonic())
            if left <= 0:
                raise Closed("čas")
            self.s.settimeout(left)
            try:
                part = self.s.recv(min(n - len(out), 65536))
            except (OSError, ValueError) as exc:
                raise Closed(f"{type(exc).__name__}: {exc}") from exc
            if not part:
                raise Closed("eof")
            out += part
        return bytes(out)

    def frame(self):
        kind, size = struct.unpack(">cI", self._exact(5))
        if kind == b"J" and size <= MAX_J:
            data = self._exact(size)
            try:
                obj = json.loads(data.decode("utf-8"))
            except (ValueError, RecursionError) as exc:
                raise Closed("neplatný JSON") from exc
            if not isinstance(obj, dict):
                raise Closed("JSON nie je objekt")
            return obj
        if kind == b"D" and 1 <= size <= MAX_D:
            return self._exact(size)
        raise Closed("neplatný rámec")

    def json(self):
        got = self.frame()
        if not isinstance(got, dict):
            raise Closed("čakal som J")
        return got

    def raw(self, data):
        self.s.settimeout(self.idle)
        try:
            self.s.sendall(data)
        except (OSError, ValueError) as exc:
            raise Closed(f"{type(exc).__name__}: {exc}") from exc

    def send(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.raw(struct.pack(">cI", b"J", len(data)) + data)

    def data(self, chunk):
        self.raw(struct.pack(">cI", b"D", len(chunk)) + chunk)

    def ready(self, wait):
        try:
            return bool(self.s.pending() or select.select([self.s], [], [], wait)[0])
        except (OSError, ValueError):
            return True

    def close(self):
        for act in (lambda: self.s.shutdown(socket.SHUT_RDWR), self.s.close):
            try:
                act()
            except (OSError, ValueError):
                pass


def pages(items, limit=MAX_J - 65536):
    """Delí zoznam na rámce podľa počtu aj podľa bajtov."""
    page, size = [], 0
    for it in items:
        n = len(json.dumps(it, ensure_ascii=False).encode()) + 2
        if page and (len(page) >= PAGE or size + n > limit):
            yield {"items": page, "more": True}
            page, size = [], 0
        page.append(it)
        size += n
    yield {"items": page, "more": False}


# --- 8. Cesty ---------------------------------------------------------------------------------

RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³])\s*(\..*)?", re.I | re.S)


def check_path(path, windows=os.name == "nt"):
    """Časti cesty, alebo PeerError badpath. "" je zoznam zdieľaní."""
    if not isinstance(path, str):
        raise PeerError("badrequest", "cesta")
    if path == "":
        return []
    parts = path.split("/")
    if len(parts) > 64:
        raise PeerError("badpath", "hĺbka")
    for part in parts:
        try:
            size = len(part.encode("utf-8"))
        except UnicodeEncodeError:
            raise PeerError("badpath", "unicode") from None
        if not part or part in (".", "..") or size > 255 or "\\" in part:
            raise PeerError("badpath")
        if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in part) or PART.fullmatch(part):
            raise PeerError("badpath")
        if windows and (re.search(r'[<>:"|?*]', part) or part[-1] in ". " or RESERVED.fullmatch(part)):
            raise PeerError("badpath")
    return parts


def long(path):
    """Cesta bez limitu 260 znakov."""
    path = os.path.realpath(path)
    return "\\\\?\\" + path if os.name == "nt" and not path.startswith("\\\\") else path


def is_link(path):
    return os.path.islink(path) or os.path.isjunction(path)


def inside(path, root):
    a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def resolve(root, parts, follow_last=True):
    """Miestna cesta v zdieľaní. Kontroluje každú časť: odkazy von aj skrátené (8.3) mená."""
    root = cur = long(root)
    for i, part in enumerate(parts):
        nxt = os.path.join(cur, part)
        if os.path.lexists(nxt):
            if is_link(nxt):
                if i == len(parts) - 1 and not follow_last:
                    return nxt
                if not inside(nxt, root):
                    raise PeerError("badpath", "odkaz von")
                nxt = os.path.realpath(nxt)
            elif os.path.normcase(os.path.realpath(nxt)) != os.path.normcase(nxt):
                raise PeerError("badpath", "iné meno toho istého")
        cur = nxt
    return cur


def io_code(exc):
    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        return "notfound"
    if isinstance(exc, FileExistsError):
        return "exists"
    return "nospace" if exc.errno == errno.ENOSPC else "io"


def rename_new(src, dst):
    """Premenuje, ale nikdy neprepíše."""
    if os.name == "nt":
        os.rename(src, dst)
    else:
        os.link(src, dst)
        os.unlink(src)


def remove_tree(path):
    if is_link(path) or not os.path.isdir(path):
        os.unlink(path)
        return
    with os.scandir(path) as it:
        names = [e.path for e in it]
    for p in names:
        remove_tree(p)
    os.rmdir(path)


def whole(v, top=1 << 62):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= top


def good_port(v):
    return v if whole(v, 65535) and v else None


# --- Server -------------------------------------------------------------------------------------

class Server:
    """decide(meno, druh, kód) -> Event s atribútom ok. rival(ip, fp) -> True: naše vlastné párovanie má prednosť.
    can: čo ohlási v hello, None ako staré zariadenie. thumbs(cesta, strana) -> JPEG alebo None (štandardná
    knižnica obrázky nevie)."""

    def __init__(self, home, name="Ref", kind="windows", decide=None, rival=lambda ip, fp: False,
                 idle=120.0, anon_idle=30.0, anon_life=90.0, handshake=10.0, decision=60.0,
                 busy_addr=30.0, busy_all=5.0):
        self.home, self.name, self.kind, self.rival = home, name, kind, rival
        self.decide = decide or (lambda name, kind, code: threading.Event())
        self.t = SimpleNamespace(idle=idle, anon=anon_idle, life=anon_life, handshake=handshake,
                                 decision=decision, busy_addr=busy_addr, busy_all=busy_all)
        self.shares, self.look = [], {"theme": "royal", "background": "none", "sounds": True, "at": 0}
        self.lock, self.live, self.parts = threading.Lock(), {}, set()
        self.pairing, self.cool_all, self.cool_addr = False, 0.0, {}
        self.sock, self.port = None, None
        self.seen = {}                  # fp -> (adresa, port), kam sa dá pripojiť späť bez mDNS
        self.can, self.thumbs, self.event = ("note", "find", "qr"), None, lambda kind, data: None
        self.qr, self.notes, self.drawing = None, {}, {}

    def start(self, ip, port, subnet=None):
        self.subnet = subnet or ipaddress.ip_network(f"{ip}/{8 if ip.startswith('127.') else 24}", False)
        self.sock = socket.socket()
        if os.name == "nt":
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.sock.bind((ip, port))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self):
        self.sock.close()
        for c in list(self.live):
            c.close()

    def _accept(self):
        while True:
            try:
                raw, (ip, _) = self.sock.accept()
            except OSError:
                return
            c = Conn(raw)
            c.ip, c.fp, c.anon = ip, None, False
            with self.lock:
                same = sum(1 for o in self.live if o.ip == ip)
                if len(self.live) >= 32 or same >= 8 or ipaddress.ip_address(ip) not in self.subnet:
                    raw.close()
                    continue
                self.live[c] = True
            threading.Thread(target=self._serve, args=(c, raw), daemon=True).start()

    def _context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(self.home.cert_file, self.home.key_file)
        ctx.num_tickets = 0
        ctx.verify_mode = ssl.CERT_OPTIONAL
        # rovnaký subjekt dvoch zariadení ani dátumy nesmú vadiť (0x200000 = NO_CHECK_TIME), rozhoduje fp
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | 0x200000
        for rec in list(self.home.paired.values()):
            ctx.load_verify_locations(cadata=base64.b64decode(rec["cert"]))
        return ctx

    def _handshake(self, raw):
        """Časový limit platí pre celý handshake, nie pre jeden recv."""
        raw.setblocking(False)
        s = self._context().wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
        end = time.monotonic() + self.t.handshake
        try:
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    raise Closed("handshake")
                try:
                    s.do_handshake()
                    return s
                except ssl.SSLWantReadError:
                    select.select([s], [], [], left)
                except ssl.SSLWantWriteError:
                    select.select([], [s], [], left)
        except BaseException:
            s.close()
            raise

    def _serve(self, c, raw):
        try:
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c.s = self._handshake(raw)
            cert = c.s.getpeercert(True)
            if cert:
                c.fp = fp_of(cert)
                if c.fp not in self.home.paired:
                    return
                c.idle = self.t.idle
            else:
                with self.lock:
                    if sum(1 for o in self.live if o.anon) >= 4:
                        return
                    c.anon = True
                c.idle, c.deadline = self.t.anon, time.monotonic() + self.t.life
            self._talk(c)
        except (Closed, OSError, ValueError):
            pass
        finally:
            c.close()
            with self.lock:
                self.live.pop(c, None)

    def _talk(self, c):
        q = c.json()
        if q.get("op") != "hello" or q.get("v") != 1 or isinstance(q.get("v"), bool):
            c.send({"err": "badrequest"})
            return
        c.name = clean(q.get("name", "")) or "?"
        c.kind = "android" if q.get("kind") == "android" else "windows"
        c.back = good_port(q.get("port"))
        c.can = [x for x in CAN if x in q["can"]] if isinstance(q.get("can"), list) else []
        if c.fp:
            self.home.can[c.fp] = c.can
        if c.fp and c.back:
            self.seen[c.fp] = (c.ip, c.back)
        while True:
            op = q.get("op")
            if c.fp and c.fp not in self.home.paired:
                return
            try:
                if op == "hello":
                    ans = {"v": 1, "name": self.name, "kind": self.kind, "paired": bool(c.fp),
                           "port": self.port}
                    if self.can is not None:
                        ans["can"] = [*self.can, *(["thumb"] if self.thumbs else [])]
                    c.send({**ans, "look": self.look} if c.fp else ans)
                elif c.anon and op == "pair":
                    return self._pair(c, q)
                elif c.anon:
                    raise PeerError("unpaired")
                elif op == "unpair":
                    return self._unpair(c)
                elif op in ("list", "tree", "get", "put", "mkdir", "delete", "rename", "look"):
                    getattr(self, f"op_{op}")(c, q)
                elif self.can is not None and (op in ("note", "find") or op == "thumb" and self.thumbs):
                    getattr(self, f"op_{op}")(c, q)
                else:
                    raise PeerError("badrequest", "op")
            except PeerError as exc:
                c.send({"err": exc.code})
            except OSError as exc:
                c.send({"err": io_code(exc)})
            q = c.json()

    def _unpair(self, c):
        self.home.remove(c.fp)
        c.send({"ok": True})
        for o in list(self.live):
            if o.fp == c.fp and o is not c:
                o.close()

    # párovanie, strana B
    def _pair(self, c, q):
        try:
            cert = base64.b64decode(q["cert"], validate=True)
            by_qr = self.can is not None and "proof" in q
            commit = b"" if by_qr else bytes.fromhex(q["commit"])
            if not by_qr and len(commit) != 32:
                raise ValueError
            check_cert(cert)
        except (KeyError, TypeError, ValueError):
            c.send({"err": "badrequest"})
            return
        fp = fp_of(cert)
        if fp == self.home.fp:
            c.send({"err": "rejected"})
            return
        rival, now = self.rival(c.ip, fp), time.monotonic()
        with self.lock:
            busy = rival or self.pairing or now < self.cool_all or now < self.cool_addr.get(c.ip, 0)
            if not busy:
                self.pairing = True
        if busy:
            c.send({"err": "busy"})
            return
        if by_qr:
            return self._pair_qr(c, cert, fp, q["proof"])
        done = False
        try:
            # od poslania Nb sa pokus počíta: inak by útočník mohol skúšať, kým mu kód nevyjde
            nb = secrets.token_bytes(32)
            c.send({"nonce": nb.hex()})
            try:
                na = bytes.fromhex(c.json()["nonce"])
            except (KeyError, TypeError, ValueError):
                na = b""
            if len(na) != 32 or not secrets.compare_digest(hashlib.sha256(b"wfs-commit" + na).digest(), commit):
                c.send({"err": "rejected"})
                return
            done = confirm(c, self.decide(c.name, c.kind, code_of(fp, self.home.fp, na, nb)), self.t.decision)
            if done:
                self.home.add(cert, c.name, c.kind)
                if c.back:
                    self.seen[fp] = (c.ip, c.back)
        finally:
            with self.lock:
                self.pairing = False
                if not done:
                    self.cool_all = time.monotonic() + self.t.busy_all
                    self.cool_addr[c.ip] = time.monotonic() + self.t.busy_addr

    def qr_start(self, seconds=120.0):
        secret = secrets.token_bytes(16)
        self.qr = secret, time.monotonic() + seconds
        return f"wfs:1:{self.sock.getsockname()[0]}:{self.port}:{self.home.fp}:{secret.hex()}"

    def _pair_qr(self, c, cert, fp, proof):
        """Volá sa s obsadeným self.pairing."""
        with self.lock:
            self.pairing = False
            (secret, until), self.qr = self.qr or (None, 0.0), None         # platí raz
            shown = secret and time.monotonic() < until
            good = shown and isinstance(proof, str) and proof.isascii() \
                and hmac.compare_digest(proof, proof_of(secret, fp, self.home.fp))
            if shown and not good:
                self.cool_all = time.monotonic() + self.t.busy_all
                self.cool_addr[c.ip] = time.monotonic() + self.t.busy_addr
        if not good:
            c.send({"err": "rejected"})
            return
        self.home.add(cert, c.name, c.kind)
        self.home.can[fp] = c.can
        if c.back:
            self.seen[fp] = (c.ip, c.back)
        c.send({"ok": True})
        self.event("paired", {"fp": fp, "name": c.name})

    # súbory
    def _local(self, path, need="read", follow_last=True):
        """(zdieľanie, časti cesty, miestna cesta), po kontrole cesty aj režimu"""
        parts = check_path(path)
        if not parts:
            raise PeerError("badpath")
        sh = next((s for s in self.shares if s.enabled and s.name == parts[0]), None)
        if not sh:
            raise PeerError("notfound", "zdieľanie")
        order = ["read", "upload", "full"]
        if order.index(sh.mode) < order.index(need):
            raise PeerError("denied")
        return sh, parts, resolve(sh.path, parts[1:], follow_last)

    @staticmethod
    def _item(name, path):
        st = os.stat(path)
        if os.path.isdir(path):
            return {"name": name, "dir": True}
        return {"name": name, "dir": False, "size": st.st_size, "mtime": int(st.st_mtime)}

    def _children(self, folder, root, links):
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            try:
                check_path(e.name)
                if is_link(e.path) and (not links or not inside(e.path, root)):
                    continue
                yield e, self._item(e.name, e.path)
            except (PeerError, OSError):
                continue

    def op_list(self, c, q):
        if not check_path(q.get("path")):
            items = [{"name": s.name, "dir": True, "mode": s.mode} for s in self.shares if s.enabled]
        else:
            sh, _, here = self._local(q["path"])
            items = [it for _, it in self._children(here, long(sh.path), True)]
        for page in pages(items):
            c.send(page)

    def op_tree(self, c, q):
        sh, parts, here = self._local(q.get("path"))
        root = long(sh.path)

        def walk(folder, prefix):
            for e, it in self._children(folder, root, False):
                yield {**it, "name": prefix + e.name}
                if it["dir"]:
                    yield from walk(e.path, prefix + e.name + "/")

        items = walk(here, "") if os.path.isdir(here) else [self._item(parts[-1], here)]
        for page in pages(items):
            c.send(page)

    @staticmethod
    def _files(q):
        files = q.get("files")
        if not isinstance(files, list) or len(files) > MAX_FILES or not all(isinstance(f, dict) for f in files):
            raise PeerError("badrequest", "files")
        return files

    def op_get(self, c, q):
        for i, f in enumerate(self._files(q)):
            try:
                _, _, here = self._local(f.get("path"))
                if os.path.isdir(here):
                    raise PeerError("notfound")
                fh = open(here, "rb")
            except (PeerError, OSError) as exc:
                c.send({"f": i, "err": exc.code if isinstance(exc, PeerError) else io_code(exc)})
                continue
            with fh:
                st = os.fstat(fh.fileno())
                size, mtime = st.st_size, int(st.st_mtime)
                off = f.get("offset", 0)
                if f.get("size") != size or f.get("mtime") != mtime or not whole(off, size):
                    off = 0
                c.send({"f": i, "offset": off, "size": size, "mtime": mtime})
                fh.seek(off)
                left = size - off
                while left:
                    chunk = fh.read(min(CHUNK, left))
                    if not chunk:
                        raise Closed("súbor sa skrátil")
                    c.data(chunk)
                    left -= len(chunk)
        c.send({"done": True})

    def op_put(self, c, q):
        files, base = self._files(q), q.get("dir")
        self._local(base, "upload")
        plan, need, skip, deny, held = {}, [], [], [], []
        try:
            for i, f in enumerate(files):
                try:
                    here, part, off, sh = self._plan(c, base, f, held)
                    if part:
                        plan[i] = (here, part, off, f, sh)
                        need.append([i, off])
                    else:
                        skip.append(i)
                except PeerError as exc:
                    deny.append([i, exc.code])
                except OSError as exc:
                    deny.append([i, io_code(exc)])
            c.send({"need": need, "skip": skip, "deny": deny})
            failed = []
            for i, _ in need:
                if c.json().get("f") != i:
                    raise Closed("iný súbor než v need")
                err = self._receive(c, *plan[i])
                if err:
                    failed.append([i, err])
            c.send({"done": True, "failed": failed})
        finally:
            with self.lock:
                self.parts.difference_update(held)

    def _plan(self, c, base, f, held):
        """(cieľ, čiastočný súbor alebo None na preskočenie, offset, zdieľanie)"""
        if not whole(f.get("size")) or not whole(f.get("mtime"), 1 << 40) or not isinstance(f.get("p"), str):
            raise PeerError("badrequest")
        target = f"{base}/{f['p']}"
        sh, _, here = self._local(target, "upload")
        if os.path.isdir(here):
            raise PeerError("exists")
        if os.path.exists(here):
            st = os.stat(here)
            if (st.st_size, int(st.st_mtime)) == (f["size"], f["mtime"]):
                return here, None, 0, sh
            if sh.mode != "full":
                raise PeerError("exists")
        folder = os.path.dirname(here)
        try:
            os.makedirs(folder, exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            raise PeerError("exists") from None
        part = os.path.join(folder, partial_name(c.fp, target, f["size"], f["mtime"]))
        key = os.path.normcase(part)
        with self.lock:
            if key in self.parts:
                raise PeerError("busy")
            self.parts.add(key)
        held.append(key)
        off = os.path.getsize(part) if os.path.exists(part) else 0
        if off > f["size"]:
            os.unlink(part)
            off = 0
        if f["size"] - off > shutil.disk_usage(folder).free:
            raise PeerError("nospace")
        return here, part, off, sh

    @staticmethod
    def _receive(c, here, part, off, f, sh):
        err, fh, left = None, None, f["size"] - off
        try:
            try:
                fh = open(part, "ab")
            except OSError as exc:
                err = io_code(exc)
            while left:
                chunk = c.frame()
                if not isinstance(chunk, bytes) or len(chunk) > left:
                    raise Closed("iné dáta, než boli ohlásené")
                left -= len(chunk)
                if not err:
                    try:
                        fh.write(chunk)
                    except OSError as exc:
                        err = io_code(exc)
        finally:
            if fh:
                fh.close()
        if not err:
            try:
                os.utime(part, (f["mtime"], f["mtime"]))
                (os.replace if sh.mode == "full" else rename_new)(part, here)
            except OSError as exc:
                err = "exists" if os.path.lexists(here) and sh.mode != "full" else io_code(exc)
        if err:
            try:
                os.unlink(part)
            except OSError:
                pass
        return err

    def op_mkdir(self, c, q):
        _, _, here = self._local(q.get("path"), "upload")
        if os.path.lexists(here):
            raise PeerError("exists")
        os.makedirs(here)
        c.send({"ok": True})

    def op_delete(self, c, q):
        _, parts, here = self._local(q.get("path"), "full", follow_last=False)
        if len(parts) < 2:
            raise PeerError("denied", "samotné zdieľanie")
        if not os.path.lexists(here):
            raise PeerError("notfound")
        remove_tree(here)
        c.send({"ok": True})

    def op_rename(self, c, q):
        _, a, src = self._local(q.get("path"), "full", follow_last=False)
        _, b, dst = self._local(q.get("to"), "full", follow_last=False)
        if len(a) < 2 or len(b) < 2:
            raise PeerError("denied", "samotné zdieľanie")
        if not os.path.lexists(src):
            raise PeerError("notfound")
        if os.path.lexists(dst):
            raise PeerError("exists")
        os.rename(src, dst)
        c.send({"ok": True})

    def op_look(self, c, q):
        self.look = newer_look(self.look, q.get("look"))
        c.send({"look": self.look})


    # voliteľné schopnosti
    def op_note(self, c, q):
        text, now = note_of(q.get("text")), time.monotonic()
        with self.lock:
            recent = [x for x in self.notes.get(c.fp, ()) if now - x < 60]
            if len(recent) >= 20:
                raise PeerError("busy")
            self.notes[c.fp] = recent + [now]
        self.event("note", {"fp": c.fp, "name": c.name, "text": text})
        c.send({"ok": True})

    def op_thumb(self, c, q):
        if not whole(q.get("max"), 512) or q["max"] < 64:
            raise PeerError("badrequest", "max")
        _, _, here = self._local(q.get("path"))
        with self.lock:
            if self.drawing.get(c.fp, 0) >= 2:
                raise PeerError("busy")
            self.drawing[c.fp] = self.drawing.get(c.fp, 0) + 1
        try:
            data = self.thumbs(here, q["max"]) if os.path.isfile(here) else None
        finally:
            with self.lock:
                self.drawing[c.fp] -= 1
        if not data:
            raise PeerError("notfound")
        c.send({"size": len(data)})
        c.data(data)
        c.send({"done": True})

    def op_find(self, c, q):
        text, path = q.get("text"), q.get("path")
        if not isinstance(text, str) or not 1 <= len(text) <= 100:
            raise PeerError("badrequest", "text")
        want, end, hits = plain(text), time.monotonic() + 10, []

        def add(name, it):
            """Pridá položku, ak sedí jej vlastné meno. False: treba skončiť."""
            if want in plain(name.rpartition("/")[2]):
                hits.append({**it, "name": name})
            return len(hits) < 500 and time.monotonic() < end

        def walk(folder, root, prefix):
            for e, it in self._children(folder, root, False):
                if not add(prefix + e.name, it) or it["dir"] and not walk(e.path, root, prefix + e.name + "/"):
                    return False
            return True
        if check_path(path):
            sh, parts, here = self._local(path)
            whole_ = walk(here, long(sh.path), "") if os.path.isdir(here) else add(parts[-1], self._item(parts[-1], here))
        else:
            whole_ = all(add(s.name, {"dir": True}) and walk(long(s.path), long(s.path), s.name + "/")
                         for s in self.shares if s.enabled)
        for page in pages(hits):
            c.send(page if page["more"] or whole_ else {**page, "cut": True})


def newer_look(mine, theirs):
    if (isinstance(theirs, dict) and whole(theirs.get("at")) and theirs["at"] > mine["at"]
            and theirs["at"] <= time.time() + 86400 and isinstance(theirs.get("theme"), str)
            and theirs["theme"] in THEMES and isinstance(theirs.get("background"), str)
            and theirs["background"] in BACKGROUNDS and isinstance(theirs.get("sounds"), bool)):
        return {k: theirs[k] for k in ("theme", "background", "sounds", "at")}
    return mine


def confirm(c, decision, limit):
    """Obe ok sa môžu krížiť. Vráti, či potvrdili obaja."""
    end, sent, got = time.monotonic() + limit, False, False
    while not (sent and got):
        if time.monotonic() > end:
            return False
        if not sent and decision.is_set():
            ok = bool(getattr(decision, "ok", False))
            c.send({"ok": ok})
            if not ok:
                return False
            sent = True
        elif not got and c.ready(0.05):
            if c.json().get("ok") is not True:
                return False
            got = True
        elif got:
            decision.wait(0.05)
    return True


def decided(ok):
    ev = threading.Event()
    ev.ok = ok
    ev.set()
    return ev


# --- Klient -------------------------------------------------------------------------------------

def client_context(files=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    if files:
        ctx.load_cert_chain(*files)
    return ctx


class Client:
    """Jedno spojenie. fp=None: anonymné. files alebo ctx: iná identita či TLS než z home (pre testy).
    can=None: hello bez schopností, ako staré zariadenie."""

    def __init__(self, addr, port, home=None, fp=None, name="Ref", kind="windows", hello=True,
                 timeout=20.0, source=None, files=None, ctx=None, port_back=None, can=CAN):
        self.home = home
        ctx = ctx or client_context(files or ((home.cert_file, home.key_file) if fp else None))
        try:
            raw = socket.create_connection((addr, port), timeout, (source, 0) if source else None)
        except OSError as exc:
            raise Closed(f"connect: {exc}") from exc
        raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            self.c = Conn(ctx.wrap_socket(raw), timeout)
        except (OSError, ValueError) as exc:
            raw.close()
            raise Closed(f"tls: {exc}") from exc
        self.server_cert = self.c.s.getpeercert(True)
        self.server_fp = fp_of(self.server_cert)
        if fp and self.server_fp != fp:
            self.close()
            raise PeerError("rejected", "iný certifikát než spárovaný")
        try:
            self.first = {"op": "hello", "v": 1, "name": name, "kind": kind} | ({"port": port_back} if port_back else {}) \
                | ({"can": list(can)} if can is not None else {})
            self.info = self.ask(self.first) if hello else {}
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.c.close()

    def answer(self):
        got = self.c.json()
        if "err" in got and "f" not in got:
            raise PeerError(str(got["err"]), str(got.get("msg", "")))
        return got

    def ask(self, q):
        self.c.send(q)
        return self.answer()

    def pair(self, decide, decision=60.0):
        """decide(meno, druh, kód) -> Event s ok. Vráti fp servera, alebo None."""
        if self.server_fp == self.home.fp:
            raise PeerError("rejected", "som to ja")
        na = secrets.token_bytes(32)
        got = self.ask({"op": "pair", "cert": base64.b64encode(self.home.cert).decode(), "commit": commit_of(na)})
        nb = bytes.fromhex(got["nonce"])
        if len(nb) != 32:
            raise Closed("nonce")
        self.c.send({"nonce": na.hex()})
        name = clean(self.info.get("name", "")) or "?"
        kind = "android" if self.info.get("kind") == "android" else "windows"
        ok = confirm(self.c, decide(name, kind, code_of(self.home.fp, self.server_fp, na, nb)), decision)
        return self.home.add(self.server_cert, name, kind) if ok else None

    def items(self, op, path, **more):
        out, got = [], self.ask({"op": op, "path": path, **more})
        while True:
            page = got.get("items")
            if not isinstance(page, list) or len(page) > PAGE or not all(isinstance(i, dict) for i in page):
                raise Closed("zlý zoznam")
            for it in page:
                name = it.get("name")
                if not check_path(name) or (op == "list" and "/" in name):
                    raise PeerError("badpath", "meno zo servera")
                if not it.get("dir") and not (whole(it.get("size")) and whole(it.get("mtime"), 1 << 40)):
                    raise Closed("zlá položka")
            out += page
            if not got.get("more"):
                self.cut = got.get("cut") is True
                return out
            if not page or len(out) > MAX_ITEMS:
                raise Closed("nekonečný zoznam")
            got = self.answer()

    def list(self, path=""):
        return self.items("list", path)

    def tree(self, path):
        return self.items("tree", path)

    def need(self, op):
        can = self.info.get("can")
        if not isinstance(can, list) or op not in can:
            raise PeerError("unsupported", op)

    def note(self, text):
        self.need("note")
        return self.ask({"op": "note", "text": note_of(text)})

    def find(self, path, text):
        """(položky, či server skončil skôr)"""
        self.need("find")
        return self.items("find", path, text=text), self.cut

    def thumb(self, path, longest=256):
        self.need("thumb")
        size = self.ask({"op": "thumb", "path": path, "max": longest}).get("size")
        if not whole(size, MAX_THUMB) or not size:
            raise Closed("zlá veľkosť náhľadu")
        data = b""
        while len(data) < size:
            chunk = self.c.frame()
            if not isinstance(chunk, bytes) or len(data) + len(chunk) > size:
                raise Closed("iné dáta, než boli ohlásené")
            data += chunk
        if self.answer().get("done") is not True:
            raise Closed("chýba done")
        if data[:3] != b"\xff\xd8\xff":
            raise PeerError("io", "nie je JPEG")
        return data

    def get(self, files):
        """Surové get: [(hlavička, dáta)] v pamäti, pre malé súbory."""
        self.c.send({"op": "get", "files": files})
        out = []
        for i in range(len(files)):
            head = self.answer()
            if head.get("f") != i:
                raise Closed("iné poradie")
            body = bytearray()
            while "err" not in head and len(body) < head["size"] - head["offset"]:
                chunk = self.c.frame()
                if not isinstance(chunk, bytes) or len(chunk) + len(body) > head["size"] - head["offset"]:
                    raise Closed("iné dáta, než boli ohlásené")
                body += chunk
            out.append((head, bytes(body)))
        if self.answer().get("done") is not True:
            raise Closed("chýba done")
        return out

    def put(self, folder, files, chunk=CHUNK):
        """files: [(p, dáta, mtime)]. Vráti (plán, výsledok)."""
        plan = self.ask({"op": "put", "dir": folder,
                         "files": [{"p": p, "size": len(d), "mtime": m} for p, d, m in files]})
        need = plan.get("need")
        if not isinstance(need, list) or not all(isinstance(plan.get(k), list) for k in ("skip", "deny")):
            raise Closed("zlý plán")
        last = -1
        for pair in need:
            if not (isinstance(pair, list) and len(pair) == 2 and whole(pair[0], len(files) - 1)
                    and pair[0] > last and whole(pair[1], len(files[pair[0]][1]))):
                raise Closed("zlý plán")
            last = pair[0]
        for i, off in need:
            self.c.send({"f": i})
            data = files[i][1]
            for pos in range(off, len(data), chunk):
                self.c.data(data[pos:pos + chunk])
        return plan, self.answer()

    def fetch(self, path, size, mtime, target, note=lambda n: None, stop=lambda: False):
        """Stiahne jeden súbor na disk aj s pokračovaním."""
        target = Path(long(Path(target).parent), Path(target).name)
        if target.exists():
            st = target.stat()
            if (st.st_size, int(st.st_mtime)) == (size, mtime):
                return "skip"
            raise PeerError("exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.parent / partial_name(self.server_fp, path, size, mtime)
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        self.c.send({"op": "get", "files": [{"path": path, "offset": have, "size": size, "mtime": mtime}]})
        head = self.answer()
        if "err" in head:
            self.answer()
            raise PeerError(str(head["err"]))
        off, new = head.get("offset"), (head.get("size"), head.get("mtime"))
        if not whole(new[0]) or not whole(new[1], 1 << 40) or not whole(off, have):
            raise Closed("zlá hlavička")
        if new != (size, mtime):
            part.unlink(missing_ok=True)
            if off:
                raise Closed("zlá hlavička")
            part = target.parent / partial_name(self.server_fp, path, *new)
        with open(part, "r+b" if part.exists() else "w+b") as fh:
            fh.truncate(off)
            fh.seek(off)
            left = new[0] - off
            while left:
                if stop():
                    raise Closed("zrušené")
                chunk = self.c.frame()
                if not isinstance(chunk, bytes) or len(chunk) > left:
                    raise Closed("iné dáta, než boli ohlásené")
                fh.write(chunk)
                left -= len(chunk)
                note(len(chunk))
        if self.answer().get("done") is not True:
            raise Closed("chýba done")
        os.utime(part, (new[1], new[1]))
        rename_new(part, target)
        return "done"


def pair_qr(text, home, subnet=None, proof=None, cert=None, **kw):
    """Strana A párovania podľa QR kódu. proof a cert podvrhnú iné hodnoty (pre testy). Vráti fp servera."""
    addr, port, fp, secret = parse_qr(text, subnet)
    with Client(addr, port, home, hello=False, **kw) as c:
        if c.server_fp != fp:                   # ešte pred prvým rámcom
            raise PeerError("rejected", "iné zariadenie než v kóde")
        c.info = c.ask(c.first)
        c.need("qr")
        got = c.ask({"op": "pair", "cert": base64.b64encode(cert or home.cert).decode(),
                     "proof": proof_of(secret, home.fp, fp) if proof is None else proof})
        if got.get("ok") is not True:
            raise Closed("zlá odpoveď")
        return home.add(c.server_cert, clean(c.info.get("name", "")) or "?",
                        "android" if c.info.get("kind") == "android" else "windows")


# --- Uzol s rovnakým rozhraním ako FastNode, aby testy vedeli skúšať oboch rovnako ----------------

class RefNode:
    QR_TIME = 120.0

    def __init__(self, home, name, on_event=lambda kind, data: None, **times):
        self.home, self.name, self.on_event = Home(home), name, on_event
        self.fp, self.port, self.running, self.error = self.home.fp, None, False, None
        self.times, self.state, self.jobs, self.addr = times, None, {}, {}
        self.out, self.share_look, self.server = None, True, None
        self.look = {"theme": "royal", "background": "none", "sounds": True, "at": 0}

    def start(self, ip, subnet, port, shares, advertise=True):
        self.server = Server(self.home, self.name, decide=lambda n, k, c: self._ask(n, k, c, True),
                             rival=self._rival, **self.times)
        self.server.shares, self.server.look = list(shares), self.look
        self.server.event = self.on_event
        try:
            self.server.start(ip, port, subnet)
        except OSError as exc:
            self.error = str(exc)
            return
        self.port, self.running = self.server.port, True

    def set_shares(self, shares):
        self.server.shares = list(shares)

    def set_look(self, look):
        self.look = self.server.look = dict(look)

    def stop(self):
        if self.running:
            self.server.stop()
        self.running = False

    def _ask(self, name, kind, code, incoming):
        ev = threading.Event()
        self.state = {"name": name, "kind": kind, "incoming": incoming, "state": "compare",
                      "code": f"{code[:3]} {code[3:]}", "error": None, "_ev": ev}
        return ev

    def _rival(self, ip, fp):
        """Prišlo párovanie, kým beží naše. Pri tej istej adrese ostáva klientom nižší fp."""
        out = self.out
        if not out:
            return False
        state = (self.state or {}).get("state")
        if state == "failed":          # naše už dostalo busy, len ešte nestihlo skončiť
            return False
        if out["ip"] != ip or self.fp < fp or state != "connecting":
            return True
        out["dropped"], self.out = True, None
        if out["client"]:
            out["client"].close()
        return False

    def pair(self, addr, port=2122):
        out = {"ip": addr, "client": None, "dropped": False}
        shown = []

        def work():
            try:
                with Client(addr, port, self.home, name=self.name, port_back=self.port) as c:
                    out["client"] = c
                    if out["dropped"]:
                        return
                    self.addr[c.server_fp] = (addr, port)       # skôr než uloženie, podľa ktorého sa už dá volať
                    fp = c.pair(lambda n, k, code: shown.append(code) or self._ask(n, k, code, False))
                if not fp:
                    raise PeerError("rejected")
                self.state = None
            except (PeerError, Closed, KeyError, TypeError, ValueError) as exc:
                if not out["dropped"] and self.out is out:
                    self.out = None
                    self.state = {"name": "", "kind": "", "incoming": False, "state": "failed", "code": None,
                                  "error": getattr(exc, "code", str(exc))}
                    if shown:
                        # hneď po našom dialógu nesmie vyskočiť cudzí: používateľ by omylom potvrdil iný kód
                        self.server.cool_all = time.monotonic() + self.server.t.busy_all
            finally:
                if self.out is out:
                    self.out = None
        self.state = {"name": "", "kind": "", "incoming": False, "state": "connecting", "code": None, "error": None}
        self.out = out
        threading.Thread(target=work, daemon=True).start()

    def pairing(self):
        st = self.state
        if st and st["incoming"] and not self.server.pairing:
            st = self.state = None
        return {k: v for k, v in st.items() if k != "_ev"} if st else None

    def answer(self, ok):
        st = self.state
        if st and "_ev" in st:
            st["_ev"].ok, st["state"] = ok, "waiting"
            st["_ev"].set()

    def dismiss(self):
        self.state = None

    def paired(self):
        return [{**r, "can": self.home.can.get(fp, [])} for fp, r in self.home.paired.items()]

    def unpair(self, fp):
        self.home.remove(fp)
        for c in list(self.server.live):
            if c.fp == fp:
                c.close()

    def _open(self, fp):
        where = self.addr.get(fp) or self.server.seen.get(fp)
        if not where:
            raise PeerError("offline")
        c = Client(*where, self.home, fp, self.name, port_back=self.port)
        can = c.info.get("can")
        self.home.can[fp] = [x for x in CAN if x in can] if isinstance(can, list) else []
        return c

    def list(self, fp, path):
        with self._open(fp) as c:
            return c.list(path)

    def _simple(self, fp, **q):
        with self._open(fp) as c:
            c.ask(q)

    def mkdir(self, fp, path):
        self._simple(fp, op="mkdir", path=path)

    def delete(self, fp, path):
        self._simple(fp, op="delete", path=path)

    def rename(self, fp, path, to):
        self._simple(fp, op="rename", path=path, to=to)

    def qr_start(self):
        return {"text": self.server.qr_start(self.QR_TIME), "left": int(self.QR_TIME)}

    def qr_stop(self):
        self.server.qr = None

    def note(self, fp, text):
        with self._open(fp) as c:
            c.note(text)

    def find(self, fp, path, text):
        with self._open(fp) as c:
            items, cut = c.find(path, text)
            return {"items": items, "cut": cut}

    def thumb(self, fp, path, max=256):
        with self._open(fp) as c:
            return c.thumb(path, max)

    def _job(self, fp, direction, work):
        tid = secrets.token_hex(4)
        self.jobs[tid] = {"id": tid, "fp": fp, "direction": direction, "state": "running", "name": "",
                          "files": 0, "files_done": 0, "bytes": 0, "bytes_done": 0, "rate": 0,
                          "skipped": 0, "errors": [], "_work": work}
        self.retry(tid)
        return tid

    def retry(self, id):
        job = self.jobs[id]
        job.update(state="running", files=0, files_done=0, bytes=0, bytes_done=0, skipped=0, errors=[])

        def go():
            try:
                with self._open(job["fp"]) as c:
                    job["_work"](c, job)
                state = "failed" if job["errors"] else "done"
            except (Closed, PeerError, OSError, KeyError, TypeError, ValueError) as exc:
                job["errors"].append([job["name"], getattr(exc, "code", None) or str(exc)])
                state = "failed"
            if job["state"] != "cancelled":
                job["state"] = state
        threading.Thread(target=go, daemon=True).start()

    def download(self, fp, paths, dest):
        def work(c, job):
            for path in paths:
                parts = check_path(path)
                # tree nepovie, či je cesta súbor alebo priečinok s jedným rovnomenným súborom, preto list
                top = next((i for i in c.list("/".join(parts[:-1])) if i["name"] == parts[-1]), None)
                if not top:
                    job["errors"].append([path, "notfound"])
                    continue
                todo = [(path, parts[-1], top)]
                if top.get("dir"):
                    todo += [(f"{path}/{i['name']}", f"{parts[-1]}/{i['name']}", i) for i in c.tree(path)]
                for remote, local, it in todo:
                    target = Path(long(dest), *check_path(local))
                    if it.get("dir"):
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    job["name"], job["files"], job["bytes"] = remote, job["files"] + 1, job["bytes"] + it["size"]

                    def note(n):
                        job["bytes_done"] += n
                    try:
                        job["skipped"] += c.fetch(remote, it["size"], it["mtime"], target, note,
                                                  lambda: job["state"] == "cancelled") == "skip"
                        job["files_done"] += 1
                    except PeerError as exc:
                        job["errors"].append([remote, exc.code])
        return self._job(fp, "down", work)

    def upload(self, fp, sources, dir):
        def work(c, job):
            files = []
            for src in map(Path, sources):
                files += [(src, src.name)] if src.is_file() else \
                    [(p, p.relative_to(src.parent).as_posix()) for p in src.rglob("*") if p.is_file()]
            job["files"] = len(files)
            for path, name in files:
                job["name"] = name
                plan, end = c.put(dir, [(name, path.read_bytes(), int(path.stat().st_mtime))])
                job["skipped"] += len(plan["skip"])
                job["errors"] += [[name, code] for _, code in plan["deny"] + end["failed"]]
                job["files_done"] += 1
        return self._job(fp, "up", work)

    def transfers(self):
        return [{k: v for k, v in j.items() if k != "_work"} for j in self.jobs.values()]

    def cancel(self, id):
        self.jobs[id]["state"] = "cancelled"

    def clear(self, id):
        self.jobs.pop(id, None)


# --- Príkazový riadok -----------------------------------------------------------------------------

def console_decide(auto):
    def decide(name, kind, code):
        print(f"KÓD {code[:3]} {code[3:]}  ({name}, {kind})", flush=True)
        if auto:
            return decided(True)
        ev = threading.Event()

        def ask():
            ev.ok = input("Je na oboch zariadeniach rovnaký kód? [a/N] ").strip().lower() in ("a", "ano", "áno")
            ev.set()
        threading.Thread(target=ask, daemon=True).start()
        return ev
    return decide


def split_addr(text):
    addr, _, port = text.partition(":")
    return addr, int(port or 2122)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Referenčný partner pre protokol WiFi Share")
    ap.add_argument("cmd", choices=["serve", "pair", "qr", "list", "tree", "get", "put"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--home", required=True)
    ap.add_argument("--ip", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=2122)
    ap.add_argument("--mode", default="full", choices=["read", "upload", "full"])
    ap.add_argument("--auto-accept", action="store_true", help="iba na testy")
    a = ap.parse_args(argv)
    home, decide = Home(a.home), console_decide(a.auto_accept)
    if a.cmd == "serve":
        srv = Server(home, decide=decide)
        srv.shares = [SimpleNamespace(path=p, name=Path(p).resolve().name, mode=a.mode, enabled=True) for p in a.args]
        srv.start(a.ip, a.port)
        print(f"počúvam na {a.ip}:{srv.port}, fp {home.fp}", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            srv.stop()
        return 0
    if a.cmd == "qr":
        print(f"spárované s {pair_qr(a.args[0], home)}")
        return 0
    addr, port = split_addr(a.args[0])
    if a.cmd == "pair":
        with Client(addr, port, home) as c:
            fp = c.pair(decide)
        print(f"spárované s {fp}" if fp else "nespárované")
        return 0 if fp else 1
    with Client(addr, port) as probe:
        fp = probe.server_fp
    if fp not in home.paired:
        print("toto zariadenie nie je spárované")
        return 1
    with Client(addr, port, home, fp) as c:
        if a.cmd in ("list", "tree"):
            for it in c.items(a.cmd, a.args[1] if len(a.args) > 1 else ""):
                print(json.dumps(it, ensure_ascii=False))
        elif a.cmd == "get":
            path, dest = a.args[1], Path(a.args[2])
            folder, _, name = path.rpartition("/")
            it = next((i for i in c.list(folder) if i["name"] == name and not i.get("dir")), None)
            if not it:
                raise PeerError("notfound")
            print(c.fetch(path, it["size"], it["mtime"], dest / name if dest.is_dir() else dest))
        else:
            src = Path(a.args[1])
            print(c.put(a.args[2], [(src.name, src.read_bytes(), int(src.stat().st_mtime))]))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        sys.exit(main())
    except (PeerError, Closed, ValueError) as exc:
        sys.exit(f"chyba: {exc}")
