"""Kontrola zhody s PROTOCOL.md, jeden riadok na pravidlo.

    python conformance.py --spawn ref                 vlastný referenčný partner
    python conformance.py --spawn fast                wifishare/fast.py, všetko na 127.0.0.1
    python conformance.py 192.168.0.12:2122 --home <domov> --pair      raz: spáruje (kód potvrď v telefóne)
    python conformance.py 192.168.0.12:2122 --home <domov> --share-read A --share-upload B --share-full C

--slow pridá časové limity (asi dve minúty), --only text spustí iba pravidlá s tým textom.
Do zdieľaní vzdialeného zariadenia zapisuje iba do nových priečinkov wfs-test-*. Z režimu upload sa
nedajú zmazať na diaľku, treba ich zmazať ručne.
"""
import argparse
import base64
import contextlib
import ipaddress
import json
import os
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import zlib
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ref_peer as rp  # noqa: E402
from ref_peer import Client, Closed, Home, PeerError, decided  # noqa: E402

T0 = 1766400000


class Skip(Exception):
    pass


# --- Skúšaný uzol v samostatnom procese ---------------------------------------------------------

def child(kind, home, name):
    """Riadky JSON na vstupe: [metóda, argumenty]. Odpoveď: {"r": ...} alebo {"e": kód, "t": typ}."""
    out, sys.stdout = sys.stdout, sys.stderr
    os.environ["WIFISHARE_HOME"] = home
    events = []
    if kind == "ref":
        node = rp.RefNode(home, name, lambda k, d: events.append([k, d]))
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "wifishare"))
        import fast
        node = fast.FastNode(Path(home), name, lambda k, d: events.append([k, d]))
    for line in sys.stdin:
        fn, args = json.loads(line)
        try:
            if fn in ("start", "set_shares"):
                args[-1] = [SimpleNamespace(**s) for s in args[-1]]
            if fn == "start":
                node.start(args[0], ipaddress.ip_network(args[1]) if args[1] else None, args[2], args[3], advertise=False)
                res = [node.fp, node.port, node.running, node.error]
            elif fn == "@mem":
                res = memory()
            elif fn == "@threads":
                res = threading.active_count()
            elif fn == "@events":
                res = json.loads(json.dumps(events, default=str))
            elif fn == "@get":
                res = getattr(node, args[0])
            elif fn == "@set":
                res = setattr(node, *args)
            else:
                res = getattr(node, fn)(*args)
            ans = {"r": res}
        except Exception as exc:
            traceback.print_exc()
            ans = {"e": str(getattr(exc, "code", "") or exc), "t": type(exc).__name__}
        out.write(json.dumps(ans, default=str) + "\n")
        out.flush()
        if fn == "stop":
            break


def memory():
    """Najväčšia obsadená pamäť tohto procesu v MB (Windows)."""
    if os.name != "nt":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    import ctypes
    from ctypes import wintypes

    class Mem(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + \
                   [(n, ctypes.c_size_t) for n in ("peak", "ws", "a", "b", "c", "d", "page", "peakpage")]
    m = Mem(cb=ctypes.sizeof(Mem))
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(m), m.cb)
    return m.peakpage >> 20


class Node:
    """Ovláda skúšaný uzol: node.pair(...), node.pairing() a tak ďalej."""

    def __init__(self, kind, home, name):
        env = {**os.environ, "WIFISHARE_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
        self.log = open(Path(home).parent / f"{Path(home).name}.log", "wb")
        self.p = subprocess.Popen([sys.executable, __file__, "--child", kind, str(home), name], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)
        self.lock = threading.Lock()

    def rpc(self, fn, *args):
        with self.lock:
            self.p.stdin.write((json.dumps([fn, list(args)]) + "\n").encode())
            self.p.stdin.flush()
            line = self.p.stdout.readline()
        if not line:
            raise RuntimeError("skúšaný proces skončil")
        ans = json.loads(line)
        if "e" in ans:
            raise PeerError(ans["e"], ans["t"])
        return ans["r"]

    def __getattr__(self, fn):
        return lambda *a: self.rpc(fn, *a)

    def close(self):
        try:
            self.rpc("stop")
            self.p.wait(5)
        except (RuntimeError, PeerError, OSError, subprocess.TimeoutExpired):
            self.p.kill()
        self.log.close()


# --- Prostredie testov ----------------------------------------------------------------------------

def until(fn, wait=10.0, what="podmienka"):
    end = time.monotonic() + wait
    while True:
        got = fn()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"do {wait:.0f} s nenastala: {what}")
        time.sleep(0.03)


def expect_close(c, wait=5.0):
    """Číta, kým druhá strana nezavrie. Vráti rámce, ktoré ešte prišli."""
    conn, got = getattr(c, "c", c), []
    conn.idle, conn.deadline = wait, time.monotonic() + wait
    try:
        while True:
            got.append(conn.frame())
    except Closed as exc:
        assert not any(w in str(exc) for w in ("čas", "Timeout", "timed out")), f"nezavrel spojenie, prišlo {got!r:.200}"
    return got


def code_of(fn, *codes):
    """Zavolá fn a čaká chybu s jedným z kódov."""
    try:
        got = fn()
    except PeerError as exc:
        assert not codes or exc.code in codes, f"kód {exc.code}, čakal som {'/'.join(codes)}"
        return exc.code
    raise AssertionError(f"prešlo, čakal som {'/'.join(codes) or 'chybu'}: {got!r:.150}")


class Bench:
    """Adresa, spárovaný domov, zdieľania a pri --spawn aj ovládanie uzla a priečinky na disku."""

    def __init__(self, a):
        self.node, self.roots, self.tmp = None, {}, None
        self.names = {"read": a.share_read, "upload": a.share_upload, "full": a.share_full}
        self.slow, self.next_ip, self.last_fail = a.slow, 10, 0.0
        if a.spawn:
            self._spawn(a)
        else:
            self.addr, self.port = rp.split_addr(a.addr)
            self.home = Home(a.home) if a.home else None
            with self.anon() as c:
                self.fp = c.server_fp
            if self.home and self.fp not in self.home.paired:
                self.home = None
        self.work = f"wfs-test-{secrets.token_hex(3)}"
        self.made = set()

    def _spawn(self, a):
        self.tmp = Path(tempfile.mkdtemp(prefix="wfs-", dir=os.environ.get("WFS_TEST_DIR")))
        self.tmp = Path(os.path.realpath(self.tmp))
        for mode in ("read", "upload", "full"):
            self.names[mode] = {"read": "Čítanie", "upload": "Vkladanie", "full": "Všetko"}[mode]
            self.roots[mode] = self.tmp / "shares" / mode
            self.roots[mode].mkdir(parents=True)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "tajne.txt").write_text("TAJNE")
        self.shares = [{"path": str(self.roots[m]), "name": self.names[m], "mode": m, "enabled": True}
                       for m in ("read", "upload", "full")]
        (self.tmp / "vypnute").mkdir()
        self.shares.append({"path": str(self.tmp / "vypnute"), "name": "Vypnuté", "mode": "full", "enabled": False})
        root = self.roots["read"]
        (root / "pod" / "hlbsie").mkdir(parents=True)
        for name, data in (("a.txt", b"ahoj"), ("pod/b.bin", os.urandom(700_000)), ("pod/hlbsie/c.txt", b"c"), ("prazdny", b"")):
            (root / name).write_bytes(data)
            os.utime(root / name, (T0, T0))
        self.kind, self.addr = a.spawn, "127.0.0.1"
        (self.tmp / "node").mkdir()
        self.node = Node(a.spawn, self.tmp / "node", "Skúšaný")
        self.fp, self.port, running, error = self.node.start("127.0.0.1", "127.0.0.0/8", a.port, self.shares)
        assert running, f"uzol nebeží: {error}"
        self.home = Home(self.tmp / "me")
        assert self.pair_in(self.home), "prvé párovanie zlyhalo"

    def close(self):
        if self.home and self.names["full"]:
            for name in self.made:
                try:
                    with self.client() as c:
                        c.ask({"op": "delete", "path": f"{self.names['full']}/{name}"})
                except (PeerError, Closed):
                    pass
        if self.node:
            self.node.close()
            if not os.environ.get("WFS_KEEP"):
                rp.remove_tree(rp.long(self.tmp))

    # spojenia
    def client(self, **kw):
        if not self.home:
            raise Skip("bez spárovaného domova")
        return Client(self.addr, self.port, self.home, self.fp, **kw)

    def anon(self, home=None, **kw):
        return Client(self.addr, self.port, home or getattr(self, "home", None), **kw)

    def need_node(self):
        if not self.node:
            raise Skip("iba pri --spawn")

    def share(self, mode):
        if not self.names[mode]:
            raise Skip(f"bez --share-{mode}")
        return self.names[mode]

    def dir(self, mode, name):
        """Nový priečinok pre jeden test, založený cez protokol."""
        path = f"{self.share(mode)}/{self.work}-{name}-{secrets.token_hex(2)}"
        with self.client() as c:
            c.ask({"op": "mkdir", "path": path})
        if mode == "full":
            self.made.add(path.split("/")[1])
        return path

    def disk(self, path):
        """Miestna cesta k ceste protokolu, iba pri --spawn."""
        self.need_node()
        share, *rest = path.split("/")
        mode = next(m for m, n in self.names.items() if n == share)
        return Path(rp.long(self.roots[mode]), *rest)

    @contextlib.contextmanager
    def temp(self):
        """Dočasný priečinok, ktorý sa zmaže aj s dlhými cestami."""
        path = tempfile.mkdtemp(dir=self.tmp)
        try:
            yield path
        finally:
            rp.remove_tree(rp.long(path))

    # párovanie
    def source(self):
        """Čerstvá adresa pre ďalšie párovanie. Počká na 5 s pauzu po zlyhaní."""
        if not self.node:
            time.sleep(max(0.0, self.last_fail + 31 - time.monotonic()))
            return None
        time.sleep(max(0.0, self.last_fail + 5.3 - time.monotonic()))
        self.next_ip += 1
        return f"127.0.0.{self.next_ip}"

    def failed(self):
        self.last_fail = time.monotonic()

    def compare(self, incoming=True):
        return until(lambda: (lambda p: p if p and p["state"] == "compare" else None)(self.node.pairing()),
                     8, "výzva na porovnanie kódu")

    def pair_in(self, home, mine=True, theirs=True, name="Ref", source=None):
        """Spáruje home so skúšaným uzlom ako klient. Vráti fp alebo None; self.codes sú oba kódy."""
        seen = []

        def decide(n, k, code):
            seen.append(code)
            shown = self.compare()
            self.codes = (code, shown["code"].replace(" ", ""))
            self.shown = shown
            self.node.answer(theirs)
            return decided(mine)
        try:
            with self.anon(home, name=name, source=source or self.source()) as c:
                got = c.pair(decide)
        except Closed:
            got = None
        if not got:
            self.failed()
        return got


# --- Pravidlá -------------------------------------------------------------------------------------

RULES = []


def rule(section, text, slow=False):
    def add(fn):
        RULES.append((section, text, fn, slow))
        return fn
    return add


def run(bench, rules, only=""):
    count = {"OK": 0, "ZLE": 0, "VYNECHANÉ": 0}
    bad = []
    for section, text, fn, slow in rules:
        if only and only.lower() not in f"{section} {text}".lower():
            continue
        began, note = time.monotonic(), ""
        try:
            if slow and not bench.slow:
                raise Skip("iba so --slow")
            note = fn(bench) or ""
            state = "OK"
        except Skip as exc:
            state, note = "VYNECHANÉ", str(exc)
        except (AssertionError, PeerError, Closed, OSError, KeyError, TypeError, ValueError, IndexError, RuntimeError) as exc:
            where = traceback.extract_tb(exc.__traceback__)
            at = next((f"{Path(f.filename).name}:{f.lineno}" for f in reversed(where) if f.filename != rp.__file__), "")
            state, note = "ZLE", f"{type(exc).__name__}: {exc} [{at}]"
            bad.append(f"§{section} {text}: {note}")
        count[state] += 1
        took = time.monotonic() - began
        print(f"{state:9} §{section:<4} {text}{f' ({took:.1f} s)' if took > 3 else ''}{f' | {note}' if note else ''}", flush=True)
    print(f"\n{count['OK']} v poriadku, {count['ZLE']} zle, {count['VYNECHANÉ']} vynechaných")
    for b in bad:
        print("  " + b)
    return bad


@rule("2", "certifikát servera je X.509 s P-256 a fp sa nemení")
def _(t):
    with t.anon() as a, t.anon() as b:
        rp.check_cert(a.server_cert)
        assert a.server_fp == b.server_fp == t.fp


@rule("4", "TLS 1.3, bez ALPN")
def _(t):
    ctx = rp.client_context()
    ctx.set_alpn_protocols(["wfs", "http/1.1"])
    with t.anon(ctx=ctx) as c:
        assert c.c.s.version() == "TLSv1.3" and c.c.s.selected_alpn_protocol() is None


@rule("4", "TLS 1.2 a staršie odmietne")
def _(t):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    try:
        t.anon(ctx=ctx).close()
    except Closed:
        return
    raise AssertionError("prijal TLS 1.2")


@rule("4", "počúva iba na svojej adrese, nie na 0.0.0.0")
def _(t):
    t.need_node()
    for ip in ("127.0.0.2", "127.0.0.77"):
        s = socket.socket()
        s.settimeout(1)
        assert s.connect_ex((ip, t.port)), f"odpovedá aj na {ip}"
        s.close()


@rule("4", "spárovaný certifikát: paired true a look")
def _(t):
    with t.client() as c:
        assert c.info["paired"] is True and isinstance(c.info.get("look"), dict)


@rule("4", "bez certifikátu: paired false a bez look")
def _(t):
    with t.anon() as c:
        assert c.info["paired"] is False and "look" not in c.info


@rule("4", "neznámy certifikát: žiadne spojenie, ani anonymné")
def _(t):
    with tempfile.TemporaryDirectory() as d:
        h = Home(d)
        try:
            c = t.anon(files=(h.cert_file, h.key_file))
        except Closed:
            return
        c.close()
        raise AssertionError(f"odpovedal {c.info}")


@rule("2", "dátumy a subjekt certifikátu nevadia: po platnosti, dve zariadenia s rovnakým menom")
def _(t):
    t.need_node()
    dates, real = (b"200101000000Z", b"210101000000Z"), rp.der
    for name in ("stary1", "stary2"):
        (t.tmp / name).mkdir()
        rp.der = lambda tag, *p: real(tag, *[dates[1] if x == b"491231235959Z" else x for x in p])
        try:
            h = Home(t.tmp / name)
        finally:
            rp.der = real
        assert t.pair_in(h) == t.fp
        Client(t.addr, t.port, h, t.fp).close()
    t.client().close()


def hold(t, make, tries):
    """Otvorí viac spojení naraz, vráti tie, ktoré odpovedali na hello."""
    ok = []
    for i in range(tries):
        try:
            ok.append(make(i))
        except (Closed, PeerError):
            pass
    return ok


@rule("4", "najviac 8 spojení z jednej adresy, potom sa uvoľnia")
def _(t):
    time.sleep(0.5)
    live = hold(t, lambda i: t.client(), 10)
    n = len(live)
    for c in live:
        c.close()
    assert n == 8, f"naraz {n}"
    until(lambda: hold(t, lambda i: t.client(), 1), 5, "uvoľnenie")[0].close()


@rule("4", "najviac 4 anonymné spojenia, spárovaní sa popri nich dostanú")
def _(t):
    time.sleep(0.5)
    live = hold(t, lambda i: t.anon(source=f"127.0.0.{200 + i}" if t.node else None), 6)
    n = len(live)
    try:
        assert n == 4, f"naraz {n}"
        t.client().close()
    finally:
        for c in live:
            c.close()


@rule("4", "najviac 32 spojení spolu")
def _(t):
    t.need_node()
    time.sleep(0.5)
    live = hold(t, lambda i: t.client(source=f"127.0.0.{100 + i // 6}"), 36)
    n = len(live)
    for c in live:
        c.close()
    assert n == 32, f"naraz {n}"
    until(lambda: hold(t, lambda i: t.client(), 1), 5, "uvoľnenie")[0].close()


@rule("5", "neznáme kľúče ignoruje")
def _(t):
    with t.anon(hello=False) as c:
        assert c.ask({"op": "hello", "v": 1, "name": "x", "kind": "windows", "zzz": {"a": [1, None]}})["v"] == 1
    with t.client() as c:
        assert "items" in c.ask({"op": "list", "path": "", "budúce": [1, {"x": 2}]})


@rule("5", "hlavička po bajtoch a dve požiadavky v jednom zázname, odpovede v poradí")
def _(t):
    with t.client() as c:
        one, two = (json.dumps(q).encode() for q in ({"op": "list", "path": ""}, {"op": "xyz"}))
        for b in struct.pack(">cI", b"J", len(one)):
            c.c.raw(bytes([b]))
            time.sleep(0.01)
        c.c.raw(one + struct.pack(">cI", b"J", len(two)) + two)
        assert "items" in c.answer()
        assert code_of(c.answer, "badrequest")


@rule("5", "J presne 1 MiB prijme")
def _(t):
    with t.client() as c:
        body = json.dumps({"op": "list", "path": "", "x": ""}).encode()
        body = body[:-2] + b"a" * (rp.MAX_J - len(body)) + body[-2:]
        assert len(body) == rp.MAX_J
        c.c.raw(struct.pack(">cI", b"J", len(body)) + body)
        assert "items" in c.answer()


BAD_FRAMES = {
    "J o bajt dlhší": struct.pack(">cI", b"J", rp.MAX_J + 1), "J 4 GiB": b"J\xff\xff\xff\xff",
    "D 4 GiB": b"D\xff\xff\xff\xff", "neznámy typ": struct.pack(">cI", b"X", 2) + b"{}",
    "prázdne D": struct.pack(">cI", b"D", 0),
    **{name: struct.pack(">cI", b"J", len(b)) + b for name, b in {
        "neplatný JSON": b"{", "prázdne J": b"", "pole": b"[]", "číslo": b"1", "null": b"null", "zlé UTF-8": b'{"op":"\xff"}',
        "hlboké vnorenie": b'{"op":' + b"[" * 200_000 + b"]" * 200_000 + b"}"}.items()}}


@rule("5", "zlý rámec: hneď zavrie (" + ", ".join(BAD_FRAMES) + ")")
def _(t):
    for name, data in BAD_FRAMES.items():
        for make in (t.anon, t.client):
            with make() as c:
                c.c.raw(data)
                try:
                    expect_close(c, 4)
                except AssertionError as exc:
                    raise AssertionError(f"{name}: {exc}") from None


@rule("5", "chyba nechá spojenie použiteľné, neznáma alebo neúplná požiadavka je badrequest")
def _(t):
    with t.client() as c:
        for q in ({"op": "nic"}, {}, {"op": None}, {"op": ["list"]}, {"op": "list"}, {"op": "list", "path": 5},
                  {"op": "get"}, {"op": "get", "files": {}}, {"op": "get", "files": [1]}, {"op": "put", "dir": t.share("full")},
                  {"op": "mkdir"}, {"op": "delete", "path": None}, {"op": "rename", "path": t.share("full") + "/x"}):
            try:
                got = c.ask(q)
                assert q.get("op") == "get" and "err" in got, f"{q}: prešlo {got}"
                c.answer()
            except PeerError as exc:
                assert exc.code in ("badrequest", "badpath"), f"{q}: {exc.code}"
        assert "items" in c.ask({"op": "list", "path": ""})


@rule("6", "iné než hello ako prvé: badrequest a koniec")
def _(t):
    for make in (t.anon, t.client):
        with make(hello=False) as c:
            c.c.send({"op": "list", "path": ""})
            assert [f.get("err") for f in expect_close(c)] == ["badrequest"]


@rule("6", "iné v: badrequest a koniec")
def _(t):
    for v in (2, 0, "1", None):
        with t.anon(hello=False) as c:
            c.c.send({"op": "hello", "v": v, "name": "x", "kind": "windows"})
            assert [f.get("err") for f in expect_close(c)] == ["badrequest"], f"v={v!r}"


@rule("6", "odpoveď na hello má v, name do 40 znakov, kind")
def _(t):
    with t.anon() as c:
        i = c.info
        assert i["v"] == 1 and i["kind"] in ("windows", "android") and rp.clean(i["name"]) == i["name"] and i["name"]


@rule("6", "hello má port servera (SHOULD)")
def _(t):
    with t.anon() as a, t.client() as b:
        assert a.info.get("port") == b.info.get("port") == t.port, (a.info.get("port"), b.info.get("port"))


class Back:
    """Zariadenie, ktoré sa so skúšaným uzlom spárovalo samo a v hello povedalo svoj port."""

    def __init__(self, t, name):
        t.need_node()
        self.t, self.home = t, Home(t.tmp / f"spat-{name}")
        self.srv = rp.Server(self.home, "Späť", decide=lambda *a: decided(False)).start("127.0.0.1", 0)
        assert t.pair_in(self.home, name="Späť") == t.fp
        self.hello(self.srv.port)

    def hello(self, port):
        """Overené spojenie s ľubovoľnou hodnotou port. Musí ostať použiteľné."""
        with Client(self.t.addr, self.t.port, self.home, self.t.fp, hello=False) as c:
            c.ask({"op": "hello", "v": 1, "name": "Späť", "kind": "windows", "port": port})
            assert c.list("")

    def reached(self):
        return self.t.node.list(self.home.fp, "") == []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.srv.stop()
        self.t.node.unpair(self.home.fp)


@rule("6", "podľa portu z hello sa uzol pripojí späť aj bez mDNS")
def _(t):
    with Back(t, "zhoda") as b:
        assert b.reached()


@rule("7", "testovacie vektory (kontrola tejto sady)")
def _(t):
    v = json.loads((Path(__file__).parent / "vectors.json").read_text())
    na, nb, p = bytes.fromhex(v["na"]), bytes.fromhex(v["nb"]), v["partial"]
    assert rp.commit_of(na) == v["commit"] and rp.code_of(v["fpA"], v["fpB"], na, nb) == v["code"]
    assert rp.partial_name(p["peer_fp"], p["target"], p["size"], p["mtime"]) == p["name"]


@rule("7", "párovanie: rovnaký kód na oboch stranách, potom overené spojenie")
def _(t):
    t.need_node()
    h = Home(t.tmp / "druhy")
    assert t.pair_in(h, name="Môj\u0007 PC\u202e" + "x" * 60) == t.fp
    assert t.codes[0] == t.codes[1], f"kódy {t.codes}"
    assert t.shown["incoming"] is True and len(t.shown["name"]) <= 40 and "\u0007" not in t.shown["name"]
    assert any(p["fp"] == h.fp for p in t.node.paired())
    with Client(t.addr, t.port, h, t.fp) as c:
        assert c.info["paired"] is True


@rule("7", "odmietnutie na jednej strane neuloží nič")
def _(t):
    t.need_node()
    for mine, theirs in ((True, False), (False, True)):
        h = Home(t.tmp / f"odmietnuty{mine}")
        assert t.pair_in(h, mine, theirs) is None, "klient dostal ok"
        t.failed()
        time.sleep(0.3)
        assert not any(p["fp"] == h.fp for p in t.node.paired()), "server uložil"


@rule("7", "ok klienta pred rozhodnutím servera (kríženie) platí")
def _(t):
    t.need_node()
    h = Home(t.tmp / "krizenie")
    with t.anon(h, source=t.source()) as c:
        threading.Timer(1.2, lambda: t.node.answer(True)).start()
        assert c.pair(lambda *a: decided(True)) == t.fp
    until(lambda: any(p["fp"] == h.fp for p in t.node.paired()), 3, "uloženie")


def begin(c, home, commit=None):
    na = secrets.token_bytes(32)
    nb = c.ask({"op": "pair", "cert": base64.b64encode(home.cert).decode(), "commit": commit or rp.commit_of(na)})["nonce"]
    assert len(bytes.fromhex(nb)) == 32 and nb == nb.lower()
    return na, nb


@rule("7", "nonce je vždy iná, zavretie po nonce sa počíta: každá adresa má busy 5 s, tá istá 30 s")
def _(t):
    h = Home(tempfile.mkdtemp(dir=t.tmp)) if t.tmp else t.home
    if not h:
        raise Skip("bez domova")
    a = t.source()
    with t.anon(h, source=a) as c:
        _, one = begin(c, h)
    t.failed()
    time.sleep(0.5)
    others = [f"127.0.0.{240 + i}" for i in range(2)] if t.node else [None]
    for src in others:
        with t.anon(h, source=src) as c:
            code_of(lambda: begin(c, h), "busy")
    time.sleep(max(0, t.last_fail + 5.5 - time.monotonic()))
    with t.anon(h, source=a) as c:
        code_of(lambda: begin(c, h), "busy")
    if t.node:
        with t.anon(h, source=t.source()) as c:
            _, two = begin(c, h)
            assert one != two
        t.failed()


@rule("7", "zlý záväzok: rejected a koniec")
def _(t):
    h = Home(tempfile.mkdtemp(dir=t.tmp)) if t.tmp else t.home
    with t.anon(h, source=t.source()) as c:
        begin(c, h, "00" * 32)
        c.c.send({"nonce": secrets.token_hex(32)})
        assert [f.get("err") for f in expect_close(c)] == ["rejected"]
    t.failed()
    if t.node:
        assert not (t.node.pairing() or {}).get("code"), "ukázal kód"


@rule("7", "druhé párovanie počas prvého: busy, prvé dobehne")
def _(t):
    t.need_node()
    h, other = Home(t.tmp / "prvy"), Home(t.tmp / "rusi")

    def decide(n, k, code):
        shown = t.compare()
        with t.anon(other, source="127.0.0.250") as c2:
            code_of(lambda: begin(c2, other), "busy")
        assert t.node.pairing()["code"] == shown["code"]
        t.node.answer(True)
        return decided(True)
    with t.anon(h, source=t.source()) as c:
        assert c.pair(decide) == t.fp


def fake_cert(spki):
    """X.509 s iným kľúčom, podpis nesedí (na kontrolu druhu kľúča to netreba)."""
    alg = rp.der(0x30, rp.OID_ECDSA_SHA256)
    tbs = rp.der(0x30, rp.der(0xA0, rp.der_int(2)), rp.der_int(7), alg, rp.der_name("x"),
                 rp.der(0x30, rp.der(0x17, b"200101000000Z"), rp.der(0x17, b"491231235959Z")), rp.der_name("x"), spki)
    return rp.der(0x30, tbs, alg, rp.der(3, b"\0", rp.der(0x30, rp.der_int(5), rp.der_int(5))))


@rule("7", "cert, ktorý nie je X.509 s P-256: badrequest a koniec")
def _(t):
    rsa = rp.der(0x30, rp.der(0x30, bytes.fromhex("06092a864886f70d010101"), b"\x05\0"),
                 rp.der(3, b"\0", rp.der(0x30, rp.der_int(secrets.randbits(2048) | 1 << 2047 | 1), rp.der_int(65537))))
    p384 = rp.der(0x30, rp.der(0x30, rp.OID_EC, bytes.fromhex("06052b81040022")),
                  rp.der(3, b"\0\x04", secrets.token_bytes(96)))
    good = rp.make_cert()[0]
    for name, cert in {"smeti": b"abc", "prázdny": b"", "RSA": fake_cert(rsa), "P-384": fake_cert(p384),
                       "s príveskom": good + b"xx", "odseknutý": good[:-9]}.items():
        with t.anon(source=t.source()) as c:
            c.c.send({"op": "pair", "cert": base64.b64encode(cert).decode(), "commit": "11" * 32})
            got = expect_close(c)
            assert [f.get("err") for f in got] == ["badrequest"], f"{name}: {got}"
    for q in ({}, {"cert": "***", "commit": "11" * 32}, {"cert": 5, "commit": 5},
              {"cert": base64.b64encode(good).decode(), "commit": "xx"}):
        with t.anon(source=t.source()) as c:
            c.c.send({"op": "pair", **q})
            assert [f.get("err") for f in expect_close(c)] == ["badrequest"], f"{q!r:.60}"


@rule("7", "vlastný certifikát servera: rejected a koniec")
def _(t):
    with t.anon(source=t.source()) as c:
        c.c.send({"op": "pair", "cert": base64.b64encode(c.server_cert).decode(), "commit": "11" * 32})
        assert [f.get("err") for f in expect_close(c)] == ["rejected"]


@rule("7", "pair na overenom spojení nespáruje nikoho")
def _(t):
    with t.client() as c:
        code_of(lambda: begin(c, t.home), "badrequest", "denied", "rejected")


@rule("7", "unpair: ok, zavrie všetky spojenia a certifikát už neplatí")
def _(t):
    t.need_node()
    h = Home(t.tmp / "zrusit")
    assert t.pair_in(h)
    a, b = Client(t.addr, t.port, h, t.fp), Client(t.addr, t.port, h, t.fp)
    assert a.ask({"op": "unpair"}) == {"ok": True}
    assert not expect_close(a) and not expect_close(b)
    try:
        Client(t.addr, t.port, h, t.fp).close()
    except Closed:
        return
    raise AssertionError("po zrušení sa pripojil")


@rule("7", "zrušenie na strane majiteľa zavrie jeho spojenia")
def _(t):
    t.need_node()
    h = Home(t.tmp / "zrusit2")
    assert t.pair_in(h)
    with Client(t.addr, t.port, h, t.fp) as c:
        t.node.unpair(h.fp)
        assert not expect_close(c, 3)


# server: súbory

@rule("8", "list koreňa: zapnuté zdieľania s režimom")
def _(t):
    with t.client() as c:
        got = {i["name"]: i for i in c.list("")}
    assert all(i["dir"] is True and i["mode"] in ("read", "upload", "full") for i in got.values())
    for mode, name in t.names.items():
        assert not name or got[name]["mode"] == mode
    assert not t.node or len(got) == 3, "ukazuje vypnuté zdieľanie"


@rule("8", "list a get súboru: veľkosť, celé sekundy, obsah")
def _(t):
    d = t.dir("full", "list")
    with t.client() as c:
        c.put(d, [("a.txt", b"ahoj", T0), ("pod/b", b"", T0 + 1)])
        got = {i["name"]: i for i in c.list(d)}
        assert got["a.txt"] | {"size": 4, "mtime": T0, "dir": False} == got["a.txt"] and got["pod"]["dir"] is True
        [(head, data)] = c.get([{"path": d + "/a.txt", "offset": 0, "size": 4, "mtime": T0}])
        assert data == b"ahoj" and (head["offset"], head["size"], head["mtime"]) == (0, 4, T0)


@rule("8", "chýbajúce: notfound; list na súbore je chyba; vypnuté zdieľanie neexistuje")
def _(t):
    d = t.dir("full", "nic")
    with t.client() as c:
        c.put(d, [("a", b"1", T0)])
        code_of(lambda: c.list(d + "/nie"), "notfound")
        code_of(lambda: c.list("Také zdieľanie nie je"), "notfound")
        code_of(lambda: c.tree(d + "/nie"), "notfound")
        code_of(lambda: c.list(d + "/a"), "notfound", "badpath", "badrequest", "io")
        code_of(lambda: c.ask({"op": "delete", "path": d + "/nie"}), "notfound")
        code_of(lambda: c.ask({"op": "rename", "path": d + "/nie", "to": d + "/b"}), "notfound")
        code_of(lambda: c.list("Vypnuté"), "notfound", "denied")


@rule("8", "viac než 500 položiek po najviac 500, spolu všetky, bez opakovania")
def _(t):
    d = t.dir("full", "vela")
    with t.client() as c:
        c.put(d, [(f"s{i:04}", b"", T0) for i in range(1000)])
        c.put(d, [(f"t{i:04}", b"", T0) for i in range(203)])
        for op in ("list", "tree"):
            got, pages = c.ask({"op": op, "path": d}), []
            while True:
                pages.append(got["items"])
                if not got["more"]:
                    break
                got = c.answer()
            names = [i["name"] for p in pages for i in p]
            assert max(map(len, pages)) <= 500 and len(names) == len(set(names)) == 1203, (op, [len(p) for p in pages])


@rule("8", "zoznam s dlhými cestami sa delí aj podľa 1 MiB")
def _(t):
    t.need_node()
    d = t.dir("full", "dlhe")
    deep = "/".join([chr(0x4E00) * 80] * 9)
    base = str(t.disk(d).joinpath(*deep.split("/")))
    os.makedirs(base)
    for i in range(700):
        open(os.path.join(base, f"{i:03}" + chr(0x4E01) * 80), "wb").close()
    with t.client() as c:
        got = c.tree(d)
    assert len(got) == 709, len(got)


@rule("8", "tree: priečinky pred obsahom, cesty s /, súbor ako jedna položka, prázdny priečinok")
def _(t):
    d = t.dir("full", "strom")
    with t.client() as c:
        c.put(d, [("x/y/z.txt", b"1", T0), ("x/a", b"22", T0), ("b", b"", T0)])
        c.ask({"op": "mkdir", "path": d + "/prazdny"})
        got = c.tree(d)
        names = [i["name"] for i in got]
        assert sorted(names) == ["b", "prazdny", "x", "x/a", "x/y", "x/y/z.txt"], names
        assert all("/" not in n or names.index(n.rpartition("/")[0]) < names.index(n) for n in names)
        assert c.tree(d + "/prazdny") == []
        one = c.tree(d + "/x/y/z.txt")
        assert len(one) == 1 and one[0]["name"] == "z.txt" and one[0]["size"] == 1 and not one[0]["dir"]


@rule("8", "get: offset, offset = size, offset > size je 0, prázdny súbor, chýbajúci uprostred")
def _(t):
    d = t.dir("full", "get")
    data = os.urandom(600_000)
    with t.client() as c:
        c.put(d, [("v", data, T0), ("p", b"", T0)])
        ask = [("v", 599_990), ("v", len(data)), ("v", len(data) + 5), ("nie", 0), ("p", 0), ("v", 0)]
        got = c.get([{"path": f"{d}/{n}", "offset": o, "size": len(data) if n == "v" else 0, "mtime": T0} for n, o in ask])
        assert [(h.get("offset"), len(b)) for h, b in got] == \
            [(599_990, 10), (len(data), 0), (0, len(data)), (None, 0), (0, 0), (0, len(data))]
        assert got[0][1] == data[-10:] and got[5][1] == data and got[3][0]["err"] == "notfound"


@rule("8", "get zmeneného súboru: od nuly s novými hodnotami")
def _(t):
    d = t.dir("full", "zmena")
    with t.client() as c:
        c.put(d, [("a", b"0123456789", T0)])
        for f in ({"size": 10, "mtime": T0 - 1}, {"size": 11, "mtime": T0}):
            [(h, b)] = c.get([{"path": d + "/a", "offset": 4, **f}])
            assert (h["offset"], h["size"], h["mtime"], b) == (0, 10, T0, b"0123456789"), h


@rule("8", "get: 1000 súborov naraz áno, 1001 badrequest, prázdny zoznam hneď done")
def _(t):
    d = t.dir("full", "tisic")
    with t.client() as c:
        c.put(d, [("a", b"x", T0)])
        f = {"path": d + "/a", "offset": 0, "size": 1, "mtime": T0}
        assert all(b == b"x" for _, b in c.get([f] * 1000))
        code_of(lambda: c.ask({"op": "get", "files": [f] * 1001}), "badrequest")
        assert c.get([]) == []


@rule("8", "put: nové priečinky, mtime, prázdny súbor, rámce 1 B aj 1 MiB")
def _(t):
    for mode in ("full", "upload"):
        d = t.dir(mode, "put")
        big = os.urandom((1 << 20) + 3)
        with t.client() as c:
            plan, end = c.put(d, [("x/y/m", b"abc", T0), ("nula", b"", T0 + 7)], 1)
            assert plan == {"need": [[0, 0], [1, 0]], "skip": [], "deny": []}, plan
            assert end == {"done": True, "failed": []}, end
            c.put(d, [("velky", big, T0)], 1 << 20)
            got = {i["name"]: i for i in c.tree(d)}
            assert (got["nula"]["size"], got["nula"]["mtime"], got["x/y/m"]["mtime"]) == (0, T0 + 7, T0)
            assert c.get([{"path": d + "/velky", "offset": 0, "size": len(big), "mtime": T0}])[0][1] == big
            assert not any(".wfs-" in n for n in got)


@rule("8", "put: rovnaký súbor je skip, prázdne need dá hneď done")
def _(t):
    d = t.dir("upload", "skip")
    with t.client() as c:
        c.put(d, [("a", b"1", T0)])
        assert c.put(d, [("a", b"1", T0)]) == ({"need": [], "skip": [0], "deny": []}, {"done": True, "failed": []})
        plan, end = c.put(d, [])
        assert plan["need"] == [] and end["done"] is True


@rule("8", "put iného súboru: full nahradí, upload dá exists a nechá pôvodný")
def _(t):
    for mode in ("full", "upload"):
        d = t.dir(mode, "iny")
        with t.client() as c:
            c.put(d, [("a", b"stary", T0)])
            plan, _ = c.put(d, [("a", b"novy", T0 + 1), ("b", b"b", T0)])
            assert plan["deny"] == ([] if mode == "full" else [[0, "exists"]]) and [1, 0] in plan["need"], plan
            it = next(i for i in c.list(d) if i["name"] == "a")
            assert (it["size"], it["mtime"]) == ((4, T0 + 1) if mode == "full" else (5, T0)), it


@rule("8", "put: 1000 súborov áno, 1001 badrequest a nič nevznikne")
def _(t):
    d = t.dir("full", "tisicput")
    with t.client() as c:
        code_of(lambda: c.ask({"op": "put", "dir": d, "files": [{"p": f"f{i}", "size": 0, "mtime": T0} for i in range(1001)]}),
                "badrequest")
        assert c.list(d) == []
        plan, end = c.put(d, [(f"f{i}", b"", T0) for i in range(1000)])
        assert len(plan["need"]) == 1000 and not end["failed"]


def broken_put(t, d, name, data, sent, mtime=T0):
    """Pošle iba časť súboru a spadne."""
    c = t.client()
    plan = c.ask({"op": "put", "dir": d, "files": [{"p": name, "size": len(data), "mtime": mtime}]})
    off = plan["need"][0][1]
    c.c.send({"f": 0})
    for pos in range(off, sent, 65536):
        c.c.data(data[pos:min(pos + 65536, sent)])
    c.close()
    return off


@rule("8", "prerušený put pokračuje, čiastočný súbor sa neukáže a inej verzie sa netýka")
def _(t):
    data = os.urandom(900_000)
    for mode in ("full", "upload"):
        d = t.dir(mode, "resume")
        assert broken_put(t, d, "v.bin", data, 500_000) == 0
        time.sleep(0.5)
        with t.client() as c:
            assert c.list(d) == [] and c.tree(d) == [], "čiastočný súbor je v zozname"
            other = c.ask({"op": "put", "dir": d, "files": [{"p": "v.bin", "size": len(data), "mtime": T0 + 5}]})
            assert other["need"] == [[0, 0]], other
        time.sleep(0.3)
        with t.client() as c:
            plan, end = c.put(d, [("v.bin", data, T0)])
            assert plan["need"] == [[0, 500_000]], plan["need"]
            assert not end["failed"]
            assert c.get([{"path": d + "/v.bin", "offset": 0, "size": len(data), "mtime": T0}])[0][1] == data


@rule("8", "čiastočný súbor má meno podľa protokolu; dlhší než size zahodí")
def _(t):
    t.need_node()
    d = t.dir("full", "meno")
    broken_put(t, d, "x/v", b"a" * 1000, 400)
    part = t.disk(d) / "x" / rp.partial_name(t.home.fp, d + "/x/v", 1000, T0)
    until(lambda: part.exists() and part.stat().st_size == 400, 3, f"súbor {part.name}, je tam "
          f"{[p.name for p in part.parent.glob('*')]}")     # priečinok ešte nemusí byť
    time.sleep(0.3)
    part.write_bytes(b"z" * 1001)
    with t.client() as c:
        plan, _ = c.put(d, [("x/v", b"a" * 1000, T0)])
        assert plan["need"] == [[0, 0]], plan
    assert (t.disk(d) / "x" / "v").read_bytes() == b"a" * 1000 and not part.exists()


@rule("8", "ten istý súbor z dvoch spojení: druhé dostane deny busy, po zavretí sa uvoľní")
def _(t):
    d = t.dir("full", "dvaja")
    f = {"op": "put", "dir": d, "files": [{"p": "a", "size": 3, "mtime": T0}]}
    with t.client() as a, t.client() as b:
        assert a.ask(f)["need"] == [[0, 0]]
        plan = b.ask(f)
        assert plan["deny"] == [[0, "busy"]] and b.answer()["done"], plan
        a.c.send({"f": 0})
        a.c.data(b"abc")
        assert a.answer() == {"done": True, "failed": []}

    def free():
        with t.client() as c:
            return c.ask({**f, "files": [{"p": "b", "size": 3, "mtime": T0}]})["need"]
    assert free()
    until(free, 3, "uvoľnenie po zavretí")


NAMES = ["súbor s medzerami.txt", unicodedata.normalize("NFD", "čučoriedka ŕĺ.txt"), "👨‍👩‍👧 rodina 🇸🇰.jpg", "日本語.txt",
         "a'b&c;d$(e)`f`%20#.txt", ".skryty", "-rf", "x" * 251 + ".txt", "ž" * 127, "CONfig.txt", "com.txt", "a..b", " medzera"]


@rule("8", "mená: diakritika zložená aj rozložená, emoji, 255 bajtov, zvláštne znaky")
def _(t):
    d = t.dir("full", "mena")
    with t.client() as c:
        plan, end = c.put(d, [(n, n.encode(), T0) for n in NAMES])
        assert not plan["deny"] and not end["failed"], (plan["deny"], end["failed"])
        got = {i["name"] for i in c.list(d)}
        assert got == set(NAMES), f"navyše {got - set(NAMES)}, chýba {set(NAMES) - got}"
        back = c.get([{"path": f"{d}/{n}", "offset": 0, "size": len(n.encode()), "mtime": T0} for n in NAMES])
        assert [b for _, b in back] == [n.encode() for n in NAMES]
        c.ask({"op": "rename", "path": f"{d}/{NAMES[1]}", "to": f"{d}/{NAMES[2]}2"})
        c.ask({"op": "delete", "path": f"{d}/{NAMES[2]}2"})


@rule("8", "mená líšiace sa iba veľkosťou písmen: nič sa neprepíše")
def _(t):
    d = t.dir("upload", "pismena")
    with t.client() as c:
        c.put(d, [("Subor.txt", b"prvy", T0)])
        plan, _ = c.put(d, [("SUBOR.TXT", b"druhy", T0)])
        assert plan["deny"] == [[0, "exists"]] or len(c.list(d)) == 2, plan
        assert c.get([{"path": d + "/Subor.txt", "offset": 0, "size": 4, "mtime": T0}])[0][1] == b"prvy"


@rule("8", "cesta dlhá cez 260 znakov a 64 častí áno, 65 častí badpath")
def _(t):
    d = t.dir("full", "hlboko")
    name = "/".join(["priečinok" * 4] * 12)
    deep = "/".join("d" * 62)
    with t.client() as c:
        plan, end = c.put(d, [(name + "/s.txt", b"1", T0), (deep, b"2", T0), (deep + "/d", b"3", T0)])
        assert plan["deny"] == [[2, "badpath"]] and not end["failed"], (plan, end)
        assert c.get([{"path": f"{d}/{name}/s.txt", "offset": 0, "size": 1, "mtime": T0}])[0][1] == b"1"
        code_of(lambda: c.list("/".join([t.share("full")] + ["d"] * 64)), "badpath")
        c.ask({"op": "delete", "path": d})


@rule("8", "mkdir, rename, delete v režime full")
def _(t):
    d = t.dir("full", "uprava")
    with t.client() as c:
        c.put(d, [("a", b"a", T0), ("b", b"bb", T0), ("p/q/r", b"r", T0)])
        code_of(lambda: c.ask({"op": "mkdir", "path": d + "/p"}), "exists")
        code_of(lambda: c.ask({"op": "rename", "path": d + "/a", "to": d + "/b"}), "exists")
        code_of(lambda: c.ask({"op": "rename", "path": d + "/p", "to": d + "/a"}), "exists")
        assert c.ask({"op": "rename", "path": d + "/p", "to": d + "/P2"}) == {"ok": True}
        assert c.ask({"op": "delete", "path": d + "/P2"}) == {"ok": True}
        assert sorted((i["name"], i["size"]) for i in c.list(d)) == [("a", 1), ("b", 2)]


@rule("8", "premenovanie iba veľkosti písmen nič nestratí")
def _(t):
    d = t.dir("full", "velke")
    with t.client() as c:
        c.put(d, [("a.txt", b"a", T0)])
        try:
            c.ask({"op": "rename", "path": d + "/a.txt", "to": d + "/A.txt"})
            want = "A.txt"
        except PeerError as exc:
            assert exc.code == "exists", exc.code
            want = "a.txt"
        assert [i["name"] for i in c.list(d)] == [want]
        return f"výsledok {want}"


@rule("8", "nahradenie súboru, ktorý má niekto otvorený: nahradí alebo ohlási failed")
def _(t):
    t.need_node()
    d = t.dir("full", "otvoreny")
    with t.client() as c:
        c.put(d, [("a", b"stary", T0)])
        with open(t.disk(d) / "a", "rb") as fh:
            plan, end = c.put(d, [("a", b"novy obsah", T0 + 9), ("b", b"b", T0)])
            assert fh.read() == b"stary"
        now = (t.disk(d) / "a").read_bytes()
        assert (now == b"novy obsah" and not end["failed"]) or (now == b"stary" and (end["failed"] or plan["deny"])), (plan, end)
        assert (t.disk(d) / "b").exists()
        left = [p.name for p in t.disk(d).iterdir() if ".wfs-" in p.name]
        return f"failed {end['failed']}" + (f", ostal {left}" if left else "")


@rule("9", "tri spojenia naraz, každé iný súbor")
def _(t):
    d, errs = t.dir("full", "naraz"), []
    data = [os.urandom(3_000_000) for _ in range(3)]

    def work(i):
        try:
            with t.client() as c:
                _, end = c.put(d, [(f"f{i}", data[i], T0)])
                assert not end["failed"]
                assert c.get([{"path": f"{d}/f{i}", "offset": 0, "size": len(data[i]), "mtime": T0}])[0][1] == data[i]
        except Exception as exc:
            errs.append(f"{type(exc).__name__}: {exc}")
    ts = [threading.Thread(target=work, args=(i,)) for i in range(3)]
    [x.start() for x in ts]
    [x.join(30) for x in ts]
    assert not errs, errs


@rule("10", "look: novší platí, starší a rovnaký nie, neznáme a budúce ignoruje, nič iné nepreberie")
def _(t):
    t.need_node()
    now = int(time.time())
    with t.client() as c:
        a = {"theme": "forest", "background": "waves", "sounds": False, "at": now - 50}
        assert c.ask({"op": "look", "look": {**a, "name": "Hack", "shares": []}})["look"] == a, "neprijal novší"
        for bad in ({**a, "theme": "dusk", "at": now - 60}, {**a, "theme": "dusk"}, {**a, "theme": "zle", "at": now},
                    {**a, "background": "<b>", "at": now}, {**a, "theme": "dusk", "at": now + 90_000},
                    {**a, "at": "x"}, {"at": now}, {}, None, 5, {**a, "sounds": "ano", "at": now}):
            try:
                got = c.ask({"op": "look", "look": bad})["look"]
            except PeerError as exc:
                assert exc.code == "badrequest"
                continue
            keep = {k: got.get(k) for k in ("theme", "background", "sounds")}
            assert keep == {k: a[k] for k in keep}, (bad, got)
    with t.client() as c:
        assert c.info["look"]["theme"] == "forest" and c.info["name"] != "Hack"


# --- Skúšaný uzol ako klient ------------------------------------------------------------------------

class Partner:
    """Referenčný server, s ktorým sa skúšaný uzol spáruje a ku ktorému sa pripája."""

    def __init__(self, t, name, port=0):
        t.need_node()
        self.t, self.root = t, Path(rp.long(t.tmp), f"partner-{name}")
        (self.root / "data").mkdir(parents=True)
        self.home, self.codes = Home(self.root / "home"), []
        self.srv = rp.Server(self.home, "Partner", "android", decide=self._decide)
        self.srv.shares = [SimpleNamespace(path=str(self.root / "data"), name="Fotky", mode="full", enabled=True)]
        self.srv.start("127.0.0.1", port)
        t.node.pair("127.0.0.1", self.srv.port)
        until(lambda: self.codes, 8, "párovanie z uzla")
        shown = t.compare()
        assert shown["code"].replace(" ", "") == self.codes[0], "kódy sa líšia"
        assert shown["incoming"] is False and shown["name"] == "Partner" and shown["kind"] == "android"
        t.node.answer(True)
        until(lambda: any(p["fp"] == self.home.fp for p in t.node.paired()), 5, "uloženie v uzle")
        until(lambda: self.home.paired, 5, "uloženie u partnera")
        self.fp = self.home.fp

    def _decide(self, name, kind, code):
        self.codes.append(code)
        return decided(True)

    def write(self, name, data, mtime=T0):
        p = self.root / "data" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (mtime, mtime))

    def wait(self, tid, wait=25):
        return until(lambda: next((x for x in self.t.node.transfers() if x["id"] == tid
                                   and x["state"] != "running"), None), wait, "koniec prenosu")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.srv.stop()
        self.t.node.unpair(self.fp)


@rule("7", "uzol ako klient: rovnaký kód, odmietnutie partnera neuloží nič")
def _(t):
    with Partner(t, "pair"):
        pass
    h = Home(t.tmp / "odmietac")
    srv = rp.Server(h, "Nie", decide=lambda *a: decided(False)).start("127.0.0.1", 0)
    try:
        t.node.pair("127.0.0.1", srv.port)
        got = until(lambda: (lambda p: p if p and p["state"] == "failed" else None)(t.node.pairing()), 8, "stav failed")
        assert got["error"] and not any(p["fp"] == h.fp for p in t.node.paired())
        t.node.dismiss()
        assert not t.node.pairing()
    finally:
        t.failed()
        srv.stop()


@rule("7", "obaja stlačia naraz: spárujú sa a kódy sedia")
def _(t):
    t.need_node()
    done = []
    for i in range(2):
        t.source()                      # počká na pauzu po poslednom zlyhaní
        d = t.tmp / f"naraz{i}"
        me = rp.RefNode(d, "Naraz")
        me.start("127.0.0.1", ipaddress.ip_network("127.0.0.0/8"), 0, [])
        try:
            for _ in range(4):
                me.pair("127.0.0.1", t.port)
                t.node.pair("127.0.0.1", me.port)
                try:
                    got = until(lambda: (lambda a, b: (a, b) if a and b and a["state"] == b["state"] == "compare" else None)(
                        me.pairing(), t.node.pairing()), 6, "porovnanie na oboch")
                    break
                except AssertionError:
                    done.append(f"zlyhalo: {(me.pairing() or {}).get('error')}/{(t.node.pairing() or {}).get('error')}")
                    t.node.dismiss()
                    raise
            assert got[0]["code"] == got[1]["code"], got
            assert got[0]["incoming"] != got[1]["incoming"]
            me.answer(True)
            t.node.answer(True)
            until(lambda: me.home.paired and any(p["fp"] == me.fp for p in t.node.paired()), 5, "uloženie")
            done.append("uzol nižší fp" if t.fp < me.fp else "uzol vyšší fp")
            t.node.unpair(me.fp)
        finally:
            me.stop()
    return ", ".join(done)


@rule("8", "uzol stiahne priečinok: obsah, mtime, prázdne, mená, viac než 500; druhý raz preskočí")
def _(t):
    with Partner(t, "down") as p, t.temp() as dest:
        files = {**{f"x/{n}": n.encode() * 50 for n in NAMES}, **{f"x/m/{i:04}": b"%d" % i for i in range(1100)},
                 "x/velky": os.urandom(5_000_000), "x/nula": b"", "x/x": b"rovnake meno"}
        for n, d in files.items():
            p.write(n, d)
        (p.root / "data/x/prazdny").mkdir()
        got = p.wait(t.node.download(p.fp, ["Fotky/x"], dest), 60)
        assert got["state"] == "done" and not got["errors"], got
        for n, d in files.items():
            f = Path(rp.long(dest), n)
            assert f.read_bytes() == d and int(f.stat().st_mtime) == T0, n
        assert Path(dest, "x/prazdny").is_dir()
        assert not [f for f in Path(dest).rglob("*") if ".wfs-" in f.name]
        again = p.wait(t.node.download(p.fp, ["Fotky/x"], dest), 60)
        assert again["state"] == "done" and again["skipped"] == len(files), again


@rule("8", "uzol stiahne priečinok, v ktorom je iba rovnomenný súbor")
def _(t):
    with Partner(t, "meno") as p, t.temp() as dest:
        p.write("k/k", b"dnu")
        p.write("s", b"von")
        assert p.wait(t.node.download(p.fp, ["Fotky/k", "Fotky/s"], dest))["state"] == "done"
        assert Path(dest, "k").is_dir() and Path(dest, "k/k").read_bytes() == b"dnu" and Path(dest, "s").read_bytes() == b"von"


@rule("8", "uzol nahrá súbor aj priečinok")
def _(t):
    with Partner(t, "up") as p, t.temp() as src:
        files = {"d/a": b"a" * 300_000, "d/e/ž.txt": b"", "sám.bin": os.urandom(1_500_000)}
        for n, d in files.items():
            f = Path(src, n)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(d)
            os.utime(f, (T0, T0))
        got = p.wait(t.node.upload(p.fp, [str(Path(src, "d")), str(Path(src, "sám.bin"))], "Fotky"))
        assert got["state"] == "done", got
        for n, d in files.items():
            f = p.root / "data" / n
            assert f.read_bytes() == d and int(f.stat().st_mtime) == T0, n


@rule("8", "uzol pokračuje v sťahovaní po výpadku spojenia, výsledok je celý")
def _(t):
    with Partner(t, "pokr") as p, t.temp() as dest:
        data, asked, real = os.urandom(12_000_000), [], p.srv.op_get
        p.write("v", data)

        class Cut(Exception):
            pass

        def cut(c, q):
            asked.append(q["files"][0]["offset"])
            if len(asked) > 1:
                return real(c, q)
            sent, send = [0], c.data

            def data_(chunk):
                sent[0] += len(chunk)
                if sent[0] > 6_000_000:
                    raise Closed("výpadok")
                send(chunk)
            c.data = data_
            real(c, q)
        p.srv.op_get = cut
        tid = t.node.download(p.fp, ["Fotky/v"], dest)
        got = p.wait(tid)
        if got["state"] != "done":
            t.node.retry(tid)
            until(lambda: len(asked) > 1, 5, "nový pokus")
            got = p.wait(tid)
        assert got["state"] == "done" and Path(dest, "v").read_bytes() == data, got
        assert asked[1] > 0, f"začal od nuly, offsety {asked}"
        return f"offsety {asked}"


@rule("8", "uzol zahodí čiastočný súbor, keď sa zdroj zmenil")
def _(t):
    with Partner(t, "zmen") as p, t.temp() as dest:
        p.write("v", b"A" * 1000)
        Path(dest, rp.partial_name(p.fp, "Fotky/v", 1000, T0)).write_bytes(b"A" * 400)
        real, new = p.srv.op_get, b"B" * 900

        def change(c, q):
            p.write("v", new, T0 + 60)
            return real(c, q)
        p.srv.op_get = change
        tid = t.node.download(p.fp, ["Fotky/v"], dest)
        if p.wait(tid)["state"] != "done":
            t.node.retry(tid)
            p.wait(tid)
        f = Path(dest, "v")
        assert f.read_bytes() == new and int(f.stat().st_mtime) == T0 + 60
        assert [x.name for x in Path(dest).iterdir()] == ["v"], list(Path(dest).iterdir())


@rule("8", "uzol: list, mkdir, rename, delete a kódy chýb")
def _(t):
    with Partner(t, "ops") as p:
        n = t.node
        n.mkdir(p.fp, "Fotky/a")
        n.rename(p.fp, "Fotky/a", "Fotky/b")
        assert [i["name"] for i in n.list(p.fp, "Fotky")] == ["b"] and n.list(p.fp, "")[0]["mode"] == "full"
        n.delete(p.fp, "Fotky/b")
        assert n.list(p.fp, "Fotky") == []
        code_of(lambda: n.list(p.fp, "Fotky/nie"), "notfound")


# --- 11. Voliteľné schopnosti ---------------------------------------------------------------------------

def png(w, h, idat=None, depth=8, color=2):
    """Obrázok bez Pillow: farebný prechod, alebo hocijaké (aj zlé) dáta."""
    if idat is None:
        idat = zlib.compress(b"".join(b"\0" + bytes(v for x in range(w) for v in (x * 255 // w, y * 255 // h, 90)) for y in range(h)))

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, 0)) + part(b"IDAT", idat) + part(b"IEND", b"")


def able(c, op):
    if op not in (c.info.get("can") or ()):
        raise Skip(f"zariadenie neohlasuje {op}")


def record(t, fp):
    return next(p for p in t.node.paired() if p["fp"] == fp)


def events(t, kind, fp):
    return [d for k, d in t.node.rpc("@events") if k == kind and d.get("fp") == fp]


@rule("11", "hello má can, neznáme schopnosti a zlé typy nevadia")
def _(t):
    with t.anon() as a, t.client() as b:
        for c in (a, b):
            assert isinstance(c.info.get("can"), list) and all(isinstance(x, str) for x in c.info["can"]), c.info
        note = ", ".join(b.info["can"])
    for can, want in ((["find", "budúce", 5, None, ["note"], "note", "note"], {"note", "find"}), (5, set()), ("note", set()),
                      ({"note": 1}, set()), ([], set()), (None, set())):
        with t.client(hello=False) as c:
            assert c.ask({"op": "hello", "v": 1, "name": "x", "kind": "windows", "can": can})["paired"] is True, can
            assert c.list("")
        if t.node:
            got = record(t, t.home.fp)["can"]
            assert set(got) == want and len(got) == len(want), (can, got)
    t.client().close()
    assert not t.node or set(record(t, t.home.fp)["can"]) == set(rp.CAN)
    return note


@rule("11", "note: ok a udalosť s očisteným textom; prázdne, dlhé a zlé typy sú badrequest")
def _(t):
    with t.client() as c:
        able(c, "note")
        good = {"https://example.com": None, "a\r\n\tb\0\x1b\x7f\x85c": "a\n\tbc", "ž" * 32768: None}
        for text in good:
            assert c.ask({"op": "note", "text": text}) == {"ok": True}
        for text in ("", "\0\r\x1b", "ž" * 32768 + "a", "x" * 65537, None, 5, ["a"], {"a": 1}):
            code_of(lambda: c.ask({"op": "note", "text": text}), "badrequest")
        code_of(lambda: c.ask({"op": "note"}), "badrequest")
        data = b'{"op":"note","text":"\\ud800"}'
        c.c.raw(struct.pack(">cI", b"J", len(data)) + data)
        code_of(c.answer, "badrequest")
        assert c.list("")
    if t.node:
        got = events(t, "note", t.home.fp)
        assert [d["text"] for d in got] == [v or k for k, v in good.items()] and all(d["name"] for d in got), [d["text"][:20] for d in got]


@rule("11", "thumb: JPEG do max, zachová pomer strán, nezväčšuje, súbor nezmení")
def _(t):
    d = t.dir("full", "nahlad")
    with t.client() as c:
        able(c, "thumb")
        wide = png(900, 300)
        c.put(d, [("a.png", wide, T0), ("maly.png", png(40, 20), T0)])
        for longest in (64, 256, 512):
            data = c.thumb(d + "/a.png", longest)
            w, h = rp.jpeg_size(data)
            assert w <= longest and w > longest // 2 and abs(w / h - 3) < 0.2 and len(data) <= rp.MAX_THUMB, (longest, w, h)
        assert max(rp.jpeg_size(c.thumb(d + "/maly.png"))) <= 256
        assert c.get([{"path": d + "/a.png", "offset": 0, "size": len(wide), "mtime": T0}])[0][1] == wide


@rule("11", "thumb: nie obrázok, poškodený, priečinok a chýbajúci je notfound, zlé max badrequest")
def _(t):
    d = t.dir("full", "nenahlad")
    with t.client() as c:
        able(c, "thumb")
        c.put(d, [("a.jpg", b"toto nie je obrazok" * 50, T0), ("nula.jpg", b"", T0), ("zly.png", png(50, 50, b"smeti"), T0),
                  ("hlava.jpg", b"\xff\xd8\xff\xe0" + b"\0" * 100, T0), ("ok.png", png(30, 30), T0)])
        for path in ("/a.jpg", "/nula.jpg", "/zly.png", "/hlava.jpg", "/nie.jpg", ""):
            code_of(lambda: c.thumb(d + path), "notfound")
        for path in ("", t.share("full"), "Také zdieľanie nie je/a.jpg"):
            code_of(lambda: c.thumb(path), "notfound", "badpath")
        for v in (63, 513, 0, -1, "256", None, 1.5, True, [256]):
            code_of(lambda: c.ask({"op": "thumb", "path": d + "/ok.png", "max": v}), "badrequest")
        code_of(lambda: c.ask({"op": "thumb", "max": 256}), "badrequest", "badpath")
        assert c.thumb(d + "/ok.png")


@rule("11", "find: bez ohľadu na veľkosť písmen a diakritiku, iba vlastné meno, mená vzhľadom na path")
def _(t):
    d = t.dir("full", "hladaj")
    with t.client() as c:
        able(c, "find")
        c.put(d, [(n, b"12", T0) for n in ("Tatry/leto.jpg", "x/TÁTRY 2026.jpg", "x/y/" + unicodedata.normalize("NFD", "tátry") + ".txt", "x/iné.txt")])
        got, cut = c.find(d, "tatry")
        assert not cut and {i["name"]: i["dir"] for i in got} == {
            "Tatry": True, "x/TÁTRY 2026.jpg": False, "x/y/" + unicodedata.normalize("NFD", "tátry") + ".txt": False}, got
        assert all(i["dir"] or (i["size"], i["mtime"]) == (2, T0) for i in got)
        assert {i["name"] for i in c.find(d, "INE.")[0]} == {"x/iné.txt"}
        assert [i["name"] for i in c.find(d + "/x", "tátry 2")[0]] == ["TÁTRY 2026.jpg"]
        assert c.find(d, "*")[0] == c.find(d, ".*")[0] == c.find(d, "x/")[0] == c.find(d, "q" * 100)[0] == []
        everywhere = {i["name"] for i in c.find("", "tatry 2026")[0]}
        assert f"{d}/x/TÁTRY 2026.jpg" in everywhere, everywhere
        for v in ("", "a" * 101, None, 5, ["a"]):
            code_of(lambda: c.ask({"op": "find", "path": d, "text": v}), "badrequest")
        code_of(lambda: c.find(d + "/nie", "a"), "notfound")
        code_of(lambda: c.find("Také zdieľanie nie je", "a"), "notfound")
        assert c.list("")


@rule("11", "find skončí po 500 výsledkoch a povie cut")
def _(t):
    d = t.dir("full", "vela500")
    with t.client() as c:
        able(c, "find")
        c.put(d, [(f"nález {i}", b"", T0) for i in range(620)])
        got, cut = c.find(d, "nalez")
        assert len(got) == 500 and cut, (len(got), cut)
        got, cut = c.find(d, "nalez 61")
        assert len(got) == 11 and not cut, (len(got), cut)


@rule("11", "QR: prepojí bez číslic, uloží obe strany, udalosť paired, kód platí raz")
def _(t):
    t.need_node()
    t.source()
    h, other = Home(t.tmp / "qr"), Home(t.tmp / "qr2")
    qr = t.node.qr_start()
    assert qr["left"] == 120 and rp.parse_qr(qr["text"], ipaddress.ip_network("127.0.0.0/8"))[:3] == (t.addr, t.port, t.fp), qr
    assert rp.pair_qr(qr["text"], h, name="Cez QR") == t.fp
    assert not t.node.pairing() and record(t, h.fp)["name"] == "Cez QR" and set(record(t, h.fp)["can"]) == set(rp.CAN)
    assert [d["name"] for d in events(t, "paired", h.fp)] == ["Cez QR"]
    with Client(t.addr, t.port, h, t.fp) as c:
        assert c.info["paired"] is True
    code_of(lambda: rp.pair_qr(qr["text"], other, source="127.0.0.241"), "rejected")
    assert t.node.qr_start()["text"] != qr["text"]
    t.node.qr_stop()
    t.node.unpair(h.fp)


@rule("11", "QR: bez kódu na obrazovke, po qr_stop a po čase je rejected; potom číslice fungujú")
def _(t):
    t.need_node()
    t.source()
    h = Home(t.tmp / "qr3")
    old = t.node.qr_start()["text"]
    t.node.qr_stop()
    code_of(lambda: rp.pair_qr(old, h, source="127.0.0.242"), "rejected")
    t.node.rpc("@set", "QR_TIME", 0.4)
    old = t.node.qr_start()["text"]
    t.node.rpc("@set", "QR_TIME", 120.0)
    time.sleep(0.6)
    code_of(lambda: rp.pair_qr(old, h, source="127.0.0.243"), "rejected")
    first = t.node.qr_start()["text"]
    second = t.node.qr_start()["text"]
    assert first != second
    assert rp.pair_qr(second, h) == t.fp
    t.node.unpair(h.fp)
    assert t.pair_in(h) == t.fp
    t.node.unpair(h.fp)


@rule("11", "uzol ako klient: note, find, thumb a čo si o partnerovi pamätá")
def _(t):
    with Partner(t, "navyse") as p:
        got, picture = [], b"\xff\xd8\xff\xe0" + bytes(200_000)
        p.srv.event = lambda k, d: got.append((k, d))
        p.srv.thumbs = lambda path, longest: picture if path.endswith("a.jpg") else None
        p.write("Leto/Žltý kôň.txt", b"abc")
        p.write("a.jpg", b"x")
        assert t.node.note(p.fp, "ahoj\0\n") is None
        assert [(k, d["text"]) for k, d in got] == [("note", "ahoj\n")]
        assert t.node.find(p.fp, "Fotky", "zlty KON") == {"items": [{"name": "Leto/Žltý kôň.txt", "dir": False, "size": 3, "mtime": T0}], "cut": False}
        assert t.node.find(p.fp, "", "leto")["items"] == [{"name": "Fotky/Leto", "dir": True}]
        assert set(record(t, p.fp)["can"]) == set(rp.CAN)
        if t.kind == "fast":                        # referenčný uzol vracia bytes, tie cez JSON neprejdú inak
            assert t.node.thumb(p.fp, "Fotky/a.jpg") == str(picture)
        for bad in ("", "\0", "x" * 65537):
            code_of(lambda: t.node.note(p.fp, bad), "badrequest")
        for bad in ("", "x" * 101):
            code_of(lambda: t.node.find(p.fp, "Fotky", bad), "badrequest")
        code_of(lambda: t.node.thumb(p.fp, "Fotky/nie.jpg"), "notfound")


@rule("11", "uzol starému zariadeniu nič z toho nepošle: unsupported")
def _(t):
    with Partner(t, "stary") as p:
        ops = []
        for c in list(p.srv.live):
            c.close()
        for op in ("note", "find", "thumb"):
            setattr(p.srv, f"op_{op}", lambda c, q, op=op: ops.append(op))
        p.srv.can, p.srv.thumbs = None, lambda *a: ops.append("thumb")
        code_of(lambda: t.node.note(p.fp, "ahoj"), "unsupported")
        code_of(lambda: t.node.find(p.fp, "Fotky", "a"), "unsupported")
        code_of(lambda: t.node.thumb(p.fp, "Fotky/a.jpg"), "unsupported")
        assert not ops and record(t, p.fp)["can"] == [], (ops, record(t, p.fp))
        assert t.node.list(p.fp, "")[0]["name"] == "Fotky"


@rule("11", "staré zariadenie bez can sa číslicami prepojí a pracuje ďalej")
def _(t):
    t.need_node()
    h = Home(t.tmp / "stary-klient")

    def decide(n, k, code):
        t.compare()
        t.node.answer(True)
        return decided(True)
    with t.anon(h, source=t.source(), can=None) as c:
        assert c.pair(decide) == t.fp
    with Client(t.addr, t.port, h, t.fp, can=None) as c:
        assert c.list("") and record(t, h.fp)["can"] == []
    t.node.unpair(h.fp)


@rule("11", "note: viac než 20 za minútu z jedného zariadenia je busy, iné zariadenie môže")
def _(t):
    h = t.home
    if t.node:
        t.source()
        h = Home(t.tmp / "ukecany")
        rp.pair_qr(t.node.qr_start()["text"], h)
    n = 0
    with Client(t.addr, t.port, h, t.fp) as c:
        able(c, "note")
        for i in range(21):
            try:
                c.note(f"správa {i}")
                n += 1
            except PeerError as exc:
                assert exc.code == "busy", exc.code
                break
        else:
            raise AssertionError("prijal 21 správ")
        assert c.list("")
        if t.node:
            assert n == 20, n
            t.client().note("iné zariadenie")
            assert len(events(t, "note", h.fp)) == 20
            t.node.unpair(h.fp)


# --- Časové limity ------------------------------------------------------------------------------------

@rule("4", "časy: handshake 10 s, anonymné 30 s, anonymné po kúskoch najviac 90 s, spárované 120 s", slow=True)
def _(t):
    raw = socket.create_connection((t.addr, t.port))
    anon, drip, busy, auth = t.anon(), t.anon(), t.anon(), t.client(timeout=140)
    began, ends = time.monotonic(), {}

    def wait(name, read):
        try:
            read()
        except (OSError, Closed, ValueError):
            pass
        ends[name] = time.monotonic() - began

    def slow_drip():
        # platná hlavička a potom bajt každých 5 s, aby nebolo ticho
        drip.c.raw(struct.pack(">cI", b"J", 1000))
        while True:
            drip.c.raw(b" ")
            if drip.c.ready(5):
                drip.c.frame()

    def talkative():
        while True:
            busy.ask({"op": "hello", "v": 1, "name": "x", "kind": "windows"})
            time.sleep(5)

    def silent(sock):
        sock.settimeout(140)
        while sock.recv(100):
            pass
    ts = [threading.Thread(target=wait, args=a, daemon=True) for a in (
        ("handshake", lambda: silent(raw)), ("anon", lambda: silent(anon.c.s)),
        ("drip", slow_drip), ("hello", talkative), ("auth", lambda: silent(auth.c.s)))]
    [x.start() for x in ts]
    [x.join(135) for x in ts]
    for k, lo, hi in (("handshake", 8, 13), ("anon", 28, 34), ("drip", 25, 97), ("hello", 80, 97), ("auth", 115, 126)):
        assert k in ends, f"{k} nezavrel, {ends}"
        assert lo <= ends[k] <= hi, f"{k} po {ends[k]:.0f} s"
    return ", ".join(f"{k} {v:.0f} s" for k, v in ends.items())


@rule("7", "bez rozhodnutia zlyhá po 60 s, neskoré áno nič neuloží", slow=True)
def _(t):
    t.need_node()
    h = Home(t.tmp / "neskoro")
    began = time.monotonic()
    with t.anon(h, source=t.source(), timeout=80) as c:
        na, nb = begin(c, h)
        c.c.send({"nonce": na.hex()})
        c.c.send({"ok": True})
        expect_close(c, 75)
    took = time.monotonic() - began
    t.failed()
    t.node.answer(True)
    time.sleep(0.5)
    assert not any(p["fp"] == h.fp for p in t.node.paired()), "uložil po čase"
    assert 55 <= took <= 66, f"po {took:.0f} s"


def arguments(doc):
    ap = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("addr", nargs="?")
    ap.add_argument("--home")
    ap.add_argument("--spawn", choices=["ref", "fast"])
    ap.add_argument("--port", type=int, default=22210)
    ap.add_argument("--pair", action="store_true")
    ap.add_argument("--slow", action="store_true")
    ap.add_argument("--only", default="")
    for m in ("read", "upload", "full"):
        ap.add_argument(f"--share-{m}")
    return ap


def main(rules, doc):
    if sys.argv[1:2] == ["--child"]:
        return child(*sys.argv[2:5])
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = arguments(doc).parse_args()
    if not a.spawn and not a.addr:
        sys.exit("treba adresu alebo --spawn")
    if a.pair:
        return rp.main(["pair", a.addr, "--home", a.home])
    bench = Bench(a)
    try:
        return 1 if run(bench, rules, a.only) else 0
    finally:
        bench.close()


if __name__ == "__main__":
    sys.exit(main(RULES, __doc__))
