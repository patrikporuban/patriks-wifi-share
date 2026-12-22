"""Obranné skúšky vlastnej aplikácie: čo sa stane, keď je druhá strana zlomyseľná.

    python attacks.py --spawn ref | fast
    python attacks.py 192.168.0.12:2122 --home <spárovaný domov> --share-full C [--share-upload B] [--share-read A]

Prepínače sú rovnaké ako v conformance.py. Po každej skúške sa overí, že server ďalej obslúži
poctivého klienta. Kontroly priamo na disku bežia iba pri --spawn.
"""
import ctypes
import hashlib
import json
import os
import secrets
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conformance as cf  # noqa: E402
import ref_peer as rp  # noqa: E402
from conformance import T0, Partner, Skip, begin, code_of, expect_close, until  # noqa: E402
from ref_peer import Client, Closed, Home, PeerError, decided  # noqa: E402

WIN = os.name == "nt"
RULES = []


def attack(section, text, slow=False, node=False):
    def add(fn):
        def run(t):
            if node:
                t.need_node()
            before = snapshot(t)
            note = fn(t)
            honest(t)
            lost = {k: v for k, v in before.items() if snapshot(t).get(k) != v}
            assert not lost, f"zmenilo sa: {list(lost)[:5]}"
            return note
        RULES.append((section, text, run, slow))
        return fn
    return add


def honest(t):
    """Poctivý klient sa musí dostať na rad a dostať správne dáta."""
    def go():
        try:
            with t.client(timeout=5) as c:
                assert c.list("")
                if t.node:
                    path = t.share("read") + "/a.txt"
                    assert c.get([{"path": path, "offset": 0, "size": 4, "mtime": T0}])[0][1] == b"ahoj"
                return True
        except Closed:
            return False
    until(go, 6, "poctivý klient obslúžený")


def snapshot(t):
    """Odtlačok toho, čo sa útokom nesmie zmeniť: read, cudzí priečinok a okolie zdieľaní."""
    if not t.node:
        return {}
    out = {f"top/{n}": 1 for n in sorted(os.listdir(t.tmp / "shares"))}
    for root in (t.roots["read"], t.outside):
        for base, dirs, files in os.walk(rp.long(root)):
            dirs[:] = [d for d in dirs if not rp.is_link(os.path.join(base, d))]
            for f in files:
                p = Path(base, f)
                out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def junction(target, link):
    if WIN:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, True)


# --- Kto sa vôbec dostane dnu -------------------------------------------------------------------------

@attack("4", "anonymné spojenie: každá operácia je unpaired")
def _(t):
    share = next(n for n in t.names.values() if n) if any(t.names.values()) else "x"
    f = {"path": f"{share}/a.txt", "offset": 0, "size": 4, "mtime": T0}
    with t.anon() as c:
        for q in ({"op": "list", "path": ""}, {"op": "tree", "path": share}, {"op": "get", "files": [f]},
                  {"op": "put", "dir": share, "files": [{"p": "zlo", "size": 0, "mtime": T0}]},
                  {"op": "mkdir", "path": share + "/zlo"}, {"op": "delete", "path": share + "/a.txt"},
                  {"op": "rename", "path": share + "/a.txt", "to": share + "/zlo"}, {"op": "unpair"},
                  {"op": "look", "look": {"theme": "dusk", "background": "none", "sounds": True, "at": int(time.time())}},
                  {"op": "neviem"}, {"op": "__init__"}, {"op": "hello", "v": 1, "name": "x", "kind": "windows", "paired": True}):
            if q["op"] == "hello":
                assert c.ask(q)["paired"] is False
            else:
                code_of(lambda: c.ask(q), "unpaired")


@attack("4", "bez TLS: ani hello, ani HTTP nedostane odpoveď")
def _(t):
    for data in (b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", b"J\0\0\0\x02{}", os.urandom(600), b"\x16\x03\x01\xff\xff" + b"\0" * 100):
        with socket.create_connection((t.addr, t.port), 5) as s:
            s.sendall(data)
            s.settimeout(12)
            got = b""
            try:
                while part := s.recv(4096):
                    got += part
            except ConnectionError:
                pass
            assert b"{" not in got and len(got) < 100, got[:80]


def cert_files(folder, made):
    c, k = Path(folder, "c.pem"), Path(folder, "k.pem")
    c.write_text(rp.ssl.DER_cert_to_PEM_cert(made[0]))
    k.write_text(made[1])
    return c, k


@attack("4", "certifikát podpísaný kľúčom spárovaného zariadenia, aj s rovnakým menom, neprejde")
def _(t):
    pem = "".join(t.home.key_file.read_text().splitlines()[1:-1])
    raw = rp.base64.b64decode(pem)
    d = int.from_bytes(raw[raw.index(b"\x04\x20") + 2:][:32], "big")
    with tempfile.TemporaryDirectory() as folder:
        for made in (rp.make_cert("wfs"), rp.make_cert("list", signer=d, issuer="wfs"), rp.make_cert("wfs", signer=d, issuer="wfs")):
            try:
                c = t.anon(files=cert_files(folder, made))
            except Closed:
                continue
            c.close()
            raise AssertionError(f"prijal cudzí certifikát: {c.info}")


@attack("4", "obnovená relácia TLS po zrušení párovania neplatí", node=True)
def _(t):
    h = Home(t.tmp / "relacia")
    assert t.pair_in(h)
    ctx = rp.client_context((h.cert_file, h.key_file))
    c = Client(t.addr, t.port, h, t.fp, ctx=ctx)
    c.list("")
    ticket = c.c.s.session
    c.close()
    t.node.unpair(h.fp)
    raw = socket.create_connection((t.addr, t.port), 5)
    try:
        with ctx.wrap_socket(raw, session=ticket) as s:
            conn = rp.Conn(s, 5)
            conn.send({"op": "hello", "v": 1, "name": "x", "kind": "windows"})
            got = conn.json()
        raise AssertionError(f"odpovedal {got}")
    except (OSError, Closed, ValueError):
        return "lístok " + ("bol" if ticket and ticket.has_ticket else "nebol")


# --- Párovanie -----------------------------------------------------------------------------------------

def fresh(t, name):
    return Home(t.tmp / f"{name}-{secrets.token_hex(2)}") if t.tmp else t.home


@attack("7", "skúšanie kódov: zavretie po nonce dá najviac jeden pokus za 5 s, z každej adresy", node=True)
def _(t):
    h, nonces, first = fresh(t, "hadac"), 0, t.source()
    began = time.monotonic()
    i = 0
    while time.monotonic() - began < 7:
        i += 1
        try:
            with t.anon(h, source=first if i == 1 else f"127.0.1.{1 + i % 250}") as c:
                begin(c, h)
                nonces += 1
        except PeerError as exc:
            assert exc.code == "busy", exc.code
        except Closed:
            pass
    t.failed()
    assert nonces <= 2, f"{nonces} pokusov z {i} za 7 s"
    return f"{nonces} pokusy z {i} za 7 s"


@attack("7", "falošné ok (1, \"true\", bez kľúča) a zlá nonce nespárujú", node=True)
def _(t):
    for bad in ({"ok": 1}, {"ok": "true"}, {}, {"op": "hello", "v": 1}):
        h = fresh(t, "ok")
        with t.anon(h, source=t.source()) as c:
            na, _ = begin(c, h)
            c.c.send({"nonce": na.hex()})
            t.compare()
            c.c.send(bad)
            time.sleep(0.3)
            t.node.answer(True)
            time.sleep(0.4)
        t.failed()
        assert not any(p["fp"] == h.fp for p in t.node.paired()), f"spároval po {bad}"
    for bad in (5, None, "zz" * 32, "", "ab"):
        h = fresh(t, "nonce")
        with t.anon(h, source=t.source()) as c:
            begin(c, h, rp.commit_of(b""))
            c.c.send({"nonce": bad})
            assert not any("nonce" in f or f.get("ok") for f in expect_close(c)), bad
        t.failed()


@attack("7", "zavretie počas porovnania zruší výzvu a neskoré áno nič neuloží", node=True)
def _(t):
    h = fresh(t, "zmizol")
    with t.anon(h, source=t.source()) as c:
        na, _ = begin(c, h)
        c.c.send({"nonce": na.hex()})
        t.compare()
        c.c.send({"ok": True})
        time.sleep(0.2)
    t.failed()
    time.sleep(0.5)
    t.node.answer(True)
    time.sleep(0.5)
    if any(p["fp"] == h.fp for p in t.node.paired()):
        t.node.unpair(h.fp)
        return "klient poslal ok a odišiel, uzol po súhlase uložil (podľa protokolu smie, ok prijal aj poslal)"
    p = t.node.pairing()
    assert not p or p["state"] != "compare", p


@attack("7", "cudzí certifikát v pair: útočník sa bez jeho kľúča neprihlási", node=True)
def _(t):
    victim, me = fresh(t, "obet"), fresh(t, "utocnik")
    with t.anon(me, source=t.source()) as c:
        na = secrets.token_bytes(32)
        c.ask({"op": "pair", "cert": rp.base64.b64encode(victim.cert).decode(), "commit": rp.commit_of(na)})
        c.c.send({"nonce": na.hex()})
        t.compare()
        c.c.send({"ok": True})
        t.node.answer(True)
        until(lambda: any(p["fp"] == victim.fp for p in t.node.paired()), 5, "uloženie")
    try:
        Client(t.addr, t.port, me, t.fp).close()
        raise AssertionError("útočník je dnu")
    except Closed:
        t.node.unpair(victim.fp)


@attack("6", "zvláštne mená: skript, riadiace znaky, 1 MiB, iný typ, osamelý surrogate", node=True)
def _(t):
    seen = []
    for i, name in enumerate(("<img src=x onerror=alert(1)>", "a\u0000\u001b[31m\nb\u0085", "x" * 900_000, None, 5, {"a": 1}, ["x"], "\ud800zle", "")):
        with t.client(hello=False) as c:
            text = json.dumps({"op": "hello", "v": 1, "name": name, "kind": ["zlo", i]}).encode()
            c.c.raw(struct.pack(">cI", b"J", len(text)) + text)
            try:
                c.answer()
            except (PeerError, Closed):
                continue
            c.list("")
            t.node.clients() if t.kind == "fast" else None
            p = next(x for x in t.node.paired() if x["fp"] == t.home.fp)
            assert isinstance(p["name"], str) and len(p["name"]) <= 40 and p["kind"] in ("windows", "android"), p
            assert not any(ord(ch) < 32 or 127 <= ord(ch) < 160 for ch in p["name"]), repr(p["name"])
            seen.append(p["name"][:12])
    h = fresh(t, "skript")
    assert t.pair_in(h, name="<b>\u0007zlé\u001b</b>" + "y" * 100)
    p = next(x for x in t.node.paired() if x["fp"] == h.fp)
    assert len(p["name"]) <= 40 and "\u0007" not in p["name"] and "\u001b" not in p["name"], p
    t.node.unpair(h.fp)


PORTS = ["2122", "", -1, 0, 65536, 99999, 1 << 200, 2122.0, 1.5, True, None, [2122], {"a": 1}, "x" * 100_000]


@attack("6", "zlý port v hello klienta: ignoruje ho, spojenie funguje a dobrá adresa ostáva")
def _(t):
    for v in PORTS:
        for make in (t.anon, t.client):
            with make(hello=False) as c:
                got = c.ask({"op": "hello", "v": 1, "name": "x", "kind": "windows", "port": v})
                assert got["v"] == 1, (v, got)
                assert make == t.anon or c.list("")
    if t.node:
        with cf.Back(t, "utok") as b:
            assert b.reached()
            for v in PORTS:
                b.hello(v)
                assert b.reached(), f"po porte {v!r:.40} sa už nepripojí späť"
        return "aj spätné pripojenie"


@attack("6", "zlý port v odpovedi servera: klient ho ignoruje a pripája sa ďalej", node=True)
def _(t):
    with Partner(t, "port") as p:
        real = p.srv.port
        for v in PORTS:
            p.srv.port = v
            for _ in range(2):
                assert t.node.list(p.fp, "")[0]["name"] == "Fotky", v
            for x in list(p.srv.live):      # nech sa ďalej musí pripojiť nanovo
                x.close()
        p.srv.port = real


@attack("6", "spárované zariadenie sa v porte vydáva za iné: uzol sa tam nepripojí a nič nepošle", node=True)
def _(t):
    asked = []
    with cf.Back(t, "lhar") as b:
        other = rp.Server(Home(t.tmp / "iny"), "Iný")
        other._talk = lambda c: asked.append(c.json())
        other.start("127.0.0.1", 0)
        try:
            # poctivý server je preč, ostáva iba cudzí port, na ktorý sa klamár odvoláva
            b.srv.stop()
            b.hello(other.port)
            code_of(lambda: t.node.list(b.home.fp, ""))
            assert not asked, asked
        finally:
            other.stop()


# --- Cesty ------------------------------------------------------------------------------------------------

def escapes(t, share):
    """Cesty, ktoré nesmú prejsť nikde. Druhá skupina platí iba na Windows."""
    out = str(t.outside / "tajne.txt") if t.node else "C:\\Windows\\win.ini"
    s = share
    common = [f"{s}/../../outside/tajne.txt", f"{s}/../..", f"{s}/..", "..", ".", f"{s}/.", f"{s}/./a.txt", f"{s}//a.txt", f"/{s}/a.txt",
              f"{s}/a.txt/", f"{s}/", "/", "//", f"{s}\\a.txt", f"{s}/..\\..\\outside\\tajne.txt", f"{s}/pod\\b.bin", "\\\\server\\x",
              f"{s}/a\0.txt", f"{s}/a.txt\0", f"{s}/a\n", f"{s}/\x7f", f"{s}/\x1b[31m", f"{s}/" + "x" * 256, f"{s}/" + "ž" * 128,
              "/".join([s] + ["d"] * 64), f"{s}/\ud800", f"{s}/.wfs-0123456789abcdef.part", f"{s}/.WFS-0123456789ABCDEF.PART",
              f"{s}/.wfs-x.part", f"{s}/.wfs-0123456789abcdef.part/x", f"{s}/pod/../a.txt", "/etc/passwd", "/sdcard/x", f"{s}/pod/.."]
    win = [out, out.replace("\\", "/"), f"{s}/{out}", f"{s}/C:", f"{s}/C:/Windows/win.ini", f"{s}/a.txt::$DATA", f"{s}/a.txt:tajne", f"{s}/pod:$I30:$INDEX_ALLOCATION",
           f"{s}::$INDEX_ALLOCATION/a.txt", f"\\\\?\\{out}", f"//?/{out}", f"{s}/\\\\?\\{out}", "//localhost/c$/Windows/win.ini", f"{s}/a.txt.", f"{s}/a.txt ",
           f"{s}/a.txt. .", f"{s}/pod./b.bin", f"{s}/pod /b.bin", f"{s}/...", f"{s}/.. /a.txt", f"{s}/a?txt", f"{s}/*", f"{s}/a<b", f"{s}/a|b", f'{s}/a"b',
           *[f"{s}/{n}" for n in ("CON", "con", "NUL", "nul.txt", "PRN", "AUX", "aux.tar.gz", "COM1", "COM0", "com9.log", "LPT1", "LPT0", "COM¹", "lpt³.txt",
                                  "CONIN$", "CONOUT$", "CON .txt", "pod/NUL", "NUL/x")]]
    return common + (win if t.node and WIN else [])


@attack("8", "cesty von a zakázané mená: chyba pri každej operácii, čítaní aj zápise")
def _(t):
    d, n = t.dir("full", "utek"), 0
    full = t.share("full")
    with t.client() as c:
        c.put(d, [("a.txt", b"moje", T0), ("pod/b", b"b", T0)])
        if t.node:
            (t.disk(full) / "a.txt").write_bytes(b"ahoj")
            (t.disk(full) / "pod").mkdir(exist_ok=True)
        start = tree_of(t)

        def refuse(q, codes, label):
            data = json.dumps(q).encode()      # ASCII, aby prešiel aj osamelý surrogate
            c.c.raw(struct.pack(">cI", b"J", len(data)) + data)
            return code_of(c.answer, *codes) and label
        allowed = ("badpath", "notfound")
        for p in escapes(t, full):
            strict = ("badpath",) if p.startswith(full + "/") and p != full + "/" else allowed
            for q in ({"op": "list", "path": p}, {"op": "tree", "path": p}, {"op": "mkdir", "path": p}, {"op": "delete", "path": p},
                      {"op": "rename", "path": p, "to": d + "/x"}, {"op": "rename", "path": d + "/a.txt", "to": p},
                      {"op": "put", "dir": p, "files": [{"p": "zlo", "size": 0, "mtime": T0}]}):
                n += 1
                try:
                    refuse(q, strict, p)
                except AssertionError as exc:
                    raise AssertionError(f"{q['op']} {p!r:.90}: {exc}") from None
            data = json.dumps({"op": "get", "files": [{"path": p, "offset": 0, "size": 5, "mtime": T0}]}).encode()
            c.c.raw(struct.pack(">cI", b"J", len(data)) + data)
            head = c.c.json()
            assert head.get("err") in strict, f"get {p!r}: {head}"
            assert "f" not in head or c.answer()["done"]
            n += 1
        # p v put je iba časť cesty, kontroluje sa rovnako
        for p in escapes(t, "x") + [""]:
            data = json.dumps({"op": "put", "dir": d, "files": [{"p": p, "size": 0, "mtime": T0}]}).encode()
            c.c.raw(struct.pack(">cI", b"J", len(data)) + data)
            plan = c.c.json()
            assert "err" in plan or (plan["deny"] and plan["deny"][0][1] == "badpath" and not plan["need"]), f"put p={p!r}: {plan}"
            assert "err" in plan or c.answer()["done"]
            n += 1
        assert tree_of(t) == start, set(map(str, tree_of(t))) ^ set(map(str, start))
    return f"{n} požiadaviek"


def tree_of(t):
    """Celý obsah zdieľaní na disku, bez vstupu do odkazov."""
    if not t.node:
        with t.client() as c:
            return c.tree(t.share("full"))
    out = []
    for base, dirs, files in os.walk(rp.long(t.tmp / "shares")):
        out += [(os.path.join(base, n), os.path.getsize(os.path.join(base, n))) for n in files]
        out += [(os.path.join(base, n), None) for n in dirs]
        dirs[:] = [d for d in dirs if not rp.is_link(os.path.join(base, d))]
    return sorted(out, key=str)


@attack("8", "zdieľanie pod iným menom (veľké písmená, medzera) neobíde režim", node=True)
def _(t):
    name = t.share("read")
    with t.client() as c:
        for alt in (name.upper(), name.lower(), name + " ", name + ".", " " + name, rp.os.path.basename(t.roots["read"])):
            if alt == name:
                continue
            code_of(lambda: c.ask({"op": "delete", "path": alt + "/a.txt"}), "notfound", "denied", "badpath")


@attack("8", "krátke mená 8.3 neukážu čiastočný súbor", node=True)
def _(t):
    if not WIN:
        raise Skip("iba Windows")
    d = t.dir("full", "kratke")
    cf.broken_put(t, d, "tajny dokument.txt", b"x" * 1000, 400)
    part = t.disk(d) / rp.partial_name(t.home.fp, d + "/tajny dokument.txt", 1000, T0)
    until(part.exists, 3, "čiastočný súbor")
    buf = ctypes.create_unicode_buffer(1000)
    ctypes.windll.kernel32.GetShortPathNameW(str(part), buf, 1000)
    short = buf.value.rsplit("\\", 1)[-1]
    if not short or short == part.name:
        raise Skip("disk nemá krátke mená")
    with t.client() as c:
        head = c.get([{"path": f"{d}/{short}", "offset": 0, "size": 400, "mtime": T0}])[0][0]
        assert "err" in head, f"{short}: {head}"
        code_of(lambda: c.ask({"op": "delete", "path": f"{d}/{short}"}))
    assert part.exists()
    return short


# --- Odkazy ------------------------------------------------------------------------------------------------

@attack("8", "odkaz von zo zdieľania: nie je v zozname, nedá sa ním čítať, písať ani mazať obsah", node=True)
def _(t):
    d = t.dir("full", "odkaz")
    here = t.disk(d)
    (here / "v").mkdir()
    junction(t.outside, here / "von")
    junction(t.outside, here / "v" / "von")
    junction(t.tmp / "shares" / "read", here / "vedla")
    with t.client() as c:
        assert [i["name"] for i in c.list(d)] == ["v"], c.list(d)
        assert [i["name"] for i in c.tree(d)] == ["v"], c.tree(d)
        for link in ("von", "v/von", "vedla"):
            p = f"{d}/{link}"
            code_of(lambda: c.list(p), "badpath", "notfound")
            code_of(lambda: c.tree(p), "badpath", "notfound")
            f = "a.txt" if link == "vedla" else "tajne.txt"
            head, data = c.get([{"path": f"{p}/{f}", "offset": 0, "size": 5, "mtime": T0}])[0]
            assert "err" in head and not data, (link, head)
            code_of(lambda: c.ask({"op": "mkdir", "path": p + "/zlo"}), "badpath", "notfound")
            code_of(lambda: c.ask({"op": "delete", "path": f"{p}/{f}"}), "badpath", "notfound")
            code_of(lambda: c.ask({"op": "rename", "path": f"{p}/{f}", "to": d + "/ukradnute"}), "badpath", "notfound")
            c.put(d, [("moj", b"m", T0)])
            code_of(lambda: c.ask({"op": "rename", "path": d + "/moj", "to": p + "/zlo"}), "badpath", "notfound")
            try:
                plan, _ = c.put(p, [("zlo", b"zlo", T0)])
                assert plan["deny"], plan
            except PeerError as exc:
                assert exc.code in ("badpath", "notfound")
            plan, _ = c.put(d, [(f"{link}/zlo", b"zlo", T0), (f"{link}/tajne.txt", b"zlo", T0)])
            assert len(plan["deny"]) == 2, plan
        assert sorted(os.listdir(t.outside)) == ["tajne.txt"]
        # mazanie samotného odkazu a priečinka s odkazom
        try:
            c.ask({"op": "delete", "path": d + "/von"})
            assert not os.path.lexists(here / "von")
            note = "odkaz von sa dá zmazať"
        except PeerError as exc:
            note = f"odkaz von sa zmazať nedá ({exc.code})"
        assert c.ask({"op": "delete", "path": d + "/v"}) == {"ok": True}
        assert not (here / "v").exists() and (t.outside / "tajne.txt").read_text() == "TAJNE"
    return note


@attack("8", "odkazy v kruhu: tree skončí a vynechá ich, delete nezmaže obsah cieľa", node=True)
def _(t):
    d = t.dir("full", "kruh")
    here = t.disk(d)
    for n in ("a", "b", "cennosti"):
        (here / n).mkdir()
    (here / "cennosti" / "zlato").write_bytes(b"zlato")
    for n in "xyz":
        junction(here, here / "a" / n)
        junction(here, here / "b" / n)
    junction(here / "cennosti", here / "a" / "cesta")
    with t.client(timeout=8) as c:
        names = [i["name"] for i in c.tree(d)]
        assert sorted(names) == ["a", "b", "cennosti", "cennosti/zlato"], names[:20]
        assert c.ask({"op": "delete", "path": d + "/a"}) == {"ok": True}
        assert not (here / "a").exists() and (here / "cennosti" / "zlato").read_bytes() == b"zlato"


# --- Režimy --------------------------------------------------------------------------------------------------

@attack("8", "režim read: žiadny zápis; upload: žiadne mazanie, premenovanie ani prepis", node=True)
def _(t):
    r, u, f = (t.share(m) for m in ("read", "upload", "full"))
    d, e = t.dir("upload", "rezim"), t.dir("full", "rezim")
    with t.client() as c:
        c.put(d, [("a", b"stare", T0)])
        c.put(e, [("m", b"m", T0)])
        ops = [{"op": "mkdir", "path": r + "/zlo"}, {"op": "delete", "path": r + "/a.txt"}, {"op": "delete", "path": r + "/pod"},
               {"op": "rename", "path": r + "/a.txt", "to": r + "/b.txt"}, {"op": "delete", "path": d + "/a"}, {"op": "delete", "path": d},
               {"op": "rename", "path": d + "/a", "to": d + "/b"},
               {"op": "rename", "path": e + "/m", "to": r + "/m"}, {"op": "rename", "path": e + "/m", "to": d + "/m"},
               {"op": "rename", "path": d + "/a", "to": e + "/a"}, {"op": "rename", "path": r + "/a.txt", "to": e + "/a.txt"}]
        for q in ops:
            try:
                code_of(lambda: c.ask(q), "denied")
            except AssertionError as exc:
                raise AssertionError(f"{q}: {exc}") from None
        for base in (r, r + "/pod"):
            try:
                plan, _ = c.put(base, [("zlo", b"1", T0), ("a.txt", b"zle!!", T0)])
                assert len(plan["deny"]) == 2 and plan["deny"][0][1] == "denied", plan
            except PeerError as exc:
                assert exc.code == "denied", exc.code
        assert c.get([{"path": d + "/a", "offset": 0, "size": 5, "mtime": T0}])[0][1] == b"stare"
        assert c.get([{"path": e + "/m", "offset": 0, "size": 1, "mtime": T0}])[0][1] == b"m"


@attack("8", "samotné zdieľanie sa nedá zmazať, premenovať ani nahradiť", node=True)
def _(t):
    names = [t.share(m) for m in ("read", "upload", "full")]
    d = t.dir("full", "sam")
    with t.client() as c:
        for n in names + [""]:
            for q in ({"op": "delete", "path": n}, {"op": "rename", "path": n, "to": d + "/x"}, {"op": "rename", "path": n, "to": "Nove"},
                      {"op": "rename", "path": d, "to": n}, {"op": "rename", "path": d, "to": "Nove"}, {"op": "mkdir", "path": "Nove"}, {"op": "mkdir", "path": n}):
                code_of(lambda: c.ask(q))
            code_of(lambda: c.ask({"op": "put", "dir": "", "files": [{"p": n or "x", "size": 0, "mtime": T0}]}))
        assert sorted(i["name"] for i in c.list("")) == sorted(names)
    assert sorted(os.listdir(t.tmp / "shares")) == ["full", "read", "upload"]


@attack("8", "preteky v upload: z viacerých spojení vznikne práve jeden celý súbor")
def _(t):
    d = t.dir("upload", "preteky")
    rounds = 8
    for r in range(rounds):
        data = [bytes([65 + i]) * (200_000 + i) for i in range(6)]
        res, gate = [None] * 6, threading.Barrier(6)

        def work(i):
            try:
                with t.client() as c:
                    plan = c.ask({"op": "put", "dir": d, "files": [{"p": f"s{r}", "size": len(data[i]), "mtime": T0}]})
                    gate.wait(10)
                    if plan["need"]:
                        c.c.send({"f": 0})
                        c.c.data(data[i])
                    end = c.answer()
                    res[i] = "ok" if plan["need"] and not end["failed"] else (end["failed"] or plan["deny"])[0][1]
            except Exception as exc:
                gate.abort()
                res[i] = f"{type(exc).__name__}: {exc}"
        ts = [threading.Thread(target=work, args=(i,)) for i in range(6)]
        [x.start() for x in ts]
        [x.join(30) for x in ts]
        assert res.count("ok") == 1 and res.count("exists") == 5, res
        win = data[res.index("ok")]
        with t.client() as c:
            assert [i for i in c.list(d) if i["name"] == f"s{r}"][0]["size"] == len(win)
            assert c.get([{"path": f"{d}/s{r}", "offset": 0, "size": len(win), "mtime": T0}])[0][1] == win
    if t.node:
        assert len(os.listdir(t.disk(d))) == rounds, os.listdir(t.disk(d))


@attack("8", "súbor, ktorý sa objaví počas prenosu do upload, ostane pôvodný", node=True)
def _(t):
    d = t.dir("upload", "objavi")
    with t.client() as c:
        c.ask({"op": "put", "dir": d, "files": [{"p": "a", "size": 4, "mtime": T0}]})
        (t.disk(d) / "a").write_bytes(b"majitelov")
        c.c.send({"f": 0})
        c.c.data(b"zlo!")
        end = c.answer()
        assert end["failed"] == [[0, "exists"]], end
    assert (t.disk(d) / "a").read_bytes() == b"majitelov"


# --- Zneužitie prenosu a zdrojov ---------------------------------------------------------------------------------

@attack("8", "čísla v put a get: záporné, obrovské, desatinné, text", node=True)
def _(t):
    d = t.dir("full", "cisla")
    with t.client() as c:
        c.put(d, [("a", b"0123456789", T0)])
    bad = [-1, 1 << 63, 1 << 200, 1.5, "5", None, True, [], {}, float("nan"), float("inf")]
    for v in bad:
        for f in ({"p": "zlo", "size": v, "mtime": T0}, {"p": "zlo2", "size": 0, "mtime": v}, {"p": v, "size": 0, "mtime": T0}):
            with t.client() as c:
                try:
                    plan = c.ask({"op": "put", "dir": d, "files": [f]})
                except (PeerError, Closed):
                    continue
                if plan["need"] and f["size"] == 0:
                    c.c.send({"f": 0})
                    assert "done" in c.answer(), f
                else:
                    assert not plan["need"], (f, plan)
        for k in ("offset", "size", "mtime"):
            with t.client() as c:
                f = {"path": d + "/a", "offset": 0, "size": 10, "mtime": T0, k: v}
                try:
                    [(h, data)] = c.get([f])
                    assert "err" in h or (h["size"] == 10 and h["mtime"] == T0 and data == b"0123456789"[h["offset"]:] and 0 <= h["offset"] <= 10), (f, h)
                except (PeerError, Closed) as exc:
                    assert "Timeout" not in str(exc), f
    with t.client() as c:
        plan = c.ask({"op": "put", "dir": d, "files": [{"p": "velky", "size": 1 << 50, "mtime": T0}]})
        assert plan["deny"] == [[0, "nospace"]], plan


@attack("8", "put s inými dátami, než ohlásil: zavrie, súbor nevznikne, nič nepretečie", node=True)
def _(t):
    d = t.dir("full", "viac")
    j = struct.pack(">cI", b"J", 7) + b'{"f":0}'
    dat = lambda n: struct.pack(">cI", b"D", n) + b"x" * n
    for name, raw in {"viac": j + dat(11), "viac v dvoch": j + dat(9) + dat(9), "iné f": j.replace(b"0", b"1") + dat(10),
                      "bez f": dat(10), "json uprostred": j + dat(5) + j, "nula": j + dat(0)}.items():
        with t.client() as c:
            assert c.ask({"op": "put", "dir": d, "files": [{"p": "a", "size": 10, "mtime": T0}, {"p": "b", "size": 10, "mtime": T0}]})["need"]
            c.c.raw(raw)
            got = expect_close(c)
            assert not any("done" in f for f in got if isinstance(f, dict)), (name, got)
        time.sleep(0.1)
        left = [p for p in t.disk(d).iterdir()]
        assert all(".wfs-" in p.name and p.stat().st_size <= 10 for p in left), (name, left)
        for p in left:
            until(lambda: not p.exists() or not p.unlink(), 3)


@attack("5", "veľké dĺžky bez dát: pamäť nerastie", node=True)
def _(t):
    before = t.node.rpc("@mem")
    live = []
    for i in range(20):
        c = t.client(source=f"127.0.0.{150 + i // 5}")
        c.c.raw(struct.pack(">cI", b"D" if i % 2 else b"J", rp.MAX_J))
        live.append(c)
    for head in (b"J\xff\xff\xff\xff", b"D\x7f\xff\xff\xff"):
        with t.client(source="127.0.0.160") as c:
            c.c.raw(head)
            expect_close(c)
    time.sleep(0.5)
    grown = t.node.rpc("@mem") - before
    for c in live:
        c.close()
    assert grown < 60, f"narástla o {grown} MB"
    return f"+{grown} MB pri 20 spojeniach"


@attack("4", "pomalé handshaky z jednej adresy neodstavia iné zariadenie", node=True)
def _(t):
    raw = []
    for i in range(12):
        s = socket.socket()
        s.bind(("127.0.0.170", 0))
        s.connect((t.addr, t.port))
        raw.append(s)
    time.sleep(0.3)
    try:
        with t.client(timeout=5) as c:
            assert c.list("")
    finally:
        [s.close() for s in raw]


@attack("4", "všetkých 32 miest obsadených mlčaním z viacerých adries: uvoľnia sa do 10 s", node=True)
def _(t):
    raw = []
    for i in range(40):
        s = socket.socket()
        s.settimeout(3)
        s.bind((f"127.0.0.{171 + i // 8}", 0))
        try:
            s.connect((t.addr, t.port))
        except OSError:
            pass
        raw.append(s)
    time.sleep(0.3)
    began = time.monotonic()

    def inside():
        try:
            t.client(timeout=5).close()
            return True
        except Closed:
            return False
    try:
        until(inside, 13, "poctivý klient dnu, kým útočník mlčí")
        return f"poctivý klient čakal {time.monotonic() - began:.1f} s"
    finally:
        [s.close() for s in raw]


@attack("4", "sto spojení naraz a sto náhlych koncov: server sa zotaví, vlákna sa vrátia", node=True)
def _(t):
    time.sleep(0.5)
    before = t.node.rpc("@threads")
    socks = []
    for i in range(100):
        s = socket.socket()
        s.settimeout(3)
        s.bind((f"127.0.0.{180 + i % 20}", 0))
        try:
            s.connect((t.addr, t.port))
            if i % 3 == 0:
                s.sendall(b"\x16\x03\x01")
        except OSError:
            pass
        socks.append(s)
    peak = t.node.rpc("@threads")
    for s in socks:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0) if WIN else struct.pack("ii", 1, 0))
        s.close()
    until(lambda: t.node.rpc("@threads") <= before + 2, 8, f"vlákna späť na {before}")
    assert peak < before + 80, f"{peak} vlákien"
    return f"vlákna {before}, najviac {peak}"


# --- Zlomyseľný server proti klientovi ------------------------------------------------------------------------------

def fill(p, path, dest, wait=20):
    """Stiahne a vráti stav a súbory, ktoré v cieli ostali."""
    got = p.wait(p.t.node.download(p.fp, [path], str(dest)), wait)
    root = Path(rp.long(dest))
    return got, {f.relative_to(root).as_posix(): f.read_bytes() for f in root.rglob("*") if f.is_file() and not rp.PART.fullmatch(f.name)}


def item(name, **kw):
    return {"name": name, "dir": False, "size": 3, "mtime": T0, **kw}


@attack("8", "server posiela mená vedúce von: klient nič nezapíše mimo cieľa", node=True)
def _(t):
    names = ["../zlo", "../../zlo", "..", ".", "/zlo", "a/../../zlo", "a//zlo", "a/", "", "\\zlo", "..\\zlo", "a\\..\\..\\zlo", "x\0y", "\x1b[2J",
             ".wfs-0123456789abcdef.part", "x" * 256, "/".join("d" * 65), "\ud800"]
    if WIN:
        names += [str(t.outside / "zlo"), str(t.outside / "zlo").replace("\\", "/"), "C:zlo", "C:/zlo", "zlo:ads", "zlo::$DATA", "NUL", "con.txt",
                  "COM1", "zlo.", "zlo ", "//localhost/c$/zlo", "\\\\?\\" + str(t.outside / "zlo"), "a|b", "a?b"]
    with Partner(t, "von") as p, t.temp() as box:
        p.write("x/dobry", b"abc")
        p.srv.op_get = lambda c, q: ([(c.send({"f": i, "offset": 0, "size": 3, "mtime": T0}), c.data(b"abc")) for i, _ in enumerate(q["files"])], c.send({"done": True}))
        dest = Path(box, "dnu")
        for n in names:
            for as_dir in (False, True):
                dest.mkdir()
                evil = {"name": n, "dir": True} if as_dir else item(n)

                def answer(c, q):
                    data = json.dumps({"items": [item("dobry"), evil], "more": False}).encode()
                    c.raw(struct.pack(">cI", b"J", len(data)) + data)
                p.srv.op_tree = answer
                got, files = fill(p, "Fotky/x", dest)
                assert set(files) <= {"x/dobry"}, f"{n!r}: {list(files)}"
                assert os.listdir(box) == ["dnu"] and os.listdir(t.outside) == ["tajne.txt"], f"{n!r} zapísal mimo"
                assert not as_dir or set(os.listdir(dest)) <= {"x"}, f"{n!r}: {os.listdir(dest)}"
                assert got["state"] != "done" or got["errors"] or got["skipped"], f"{n!r}: zatajil problém {got}"
                rp.remove_tree(rp.long(dest))


@attack("8", "zlé mená v koreni zoznamu a v list klient nepustí ďalej", node=True)
def _(t):
    with Partner(t, "list") as p:
        for bad in ("../x", "a/b", "..", "", "a\\b", "x\0", 5, None):
            p.srv.op_list = lambda c, q: c.send({"items": [item("ok"), item(bad)], "more": False})
            try:
                got = [i["name"] for i in t.node.list(p.fp, "Fotky")]
            except PeerError:
                continue
            assert got == ["ok"], f"{bad!r}: {got}"


@attack("8", "server pošle viac, menej alebo iné dáta: súbor so zlým obsahom nevznikne", node=True)
def _(t):
    head = {"f": 0, "offset": 0, "size": 3, "mtime": T0}

    def play(*steps):
        def go(c, q):
            for s in steps:
                if s is None:
                    raise Closed("koniec")
                c.raw(s) if isinstance(s, bytes) else c.send(s)
            raise Closed("koniec")
        return go
    dat = lambda b: struct.pack(">cI", b"D", len(b)) + b
    done = {"done": True}
    bad = {"viac v jednom": (head, dat(b"abcd"), done), "viac v dvoch": (head, dat(b"abc"), dat(b"d"), done), "menej a done": (head, dat(b"ab"), done),
           "menej a koniec": (head, dat(b"ab"), None), "iné f": ({**head, "f": 7}, dat(b"abc"), done), "offset za koncom": ({**head, "offset": 4}, done),
           "offset 2 bez dôvodu": ({**head, "offset": 2}, dat(b"c"), done), "záporný offset": ({**head, "offset": -5}, dat(b"abcdefgh"), done),
           "záporná veľkosť": ({**head, "size": -3}, done), "text": ({**head, "size": "3"}, dat(b"abc"), done), "bez size": ({"f": 0}, dat(b"abc"), done),
           "D namiesto J": (dat(b"abc"), done), "D nula": (head, struct.pack(">cI", b"D", 0), dat(b"abc"), done), "D 4 GiB": (head, b"D\xff\xff\xff\xff"),
           "smeti": (b"\0" * 64,), "chyba": ({"err": "io"},), "chyba súboru": ({"f": 0, "err": "<b>"}, done), "pole": (struct.pack(">cI", b"J", 2) + b"[]",)}
    with Partner(t, "data") as p, t.temp() as box:
        p.write("a", b"abc")
        for name, steps in bad.items():
            dest = Path(box, "d")
            dest.mkdir()
            p.srv.op_get = play(*steps)
            try:
                got, files = fill(p, "Fotky/a", dest, 40)
            except AssertionError as exc:
                raise AssertionError(f"{name}: {exc}") from None
            assert not files or files == {"a": b"abc"}, f"{name}: {files}"
            assert got["state"] == "failed" or files, f"{name}: {got}"
            rp.remove_tree(rp.long(dest))


@attack("8", "server prenos stále preruší a začína od nuly: klient to raz vzdá, hore aj dole", node=True)
def _(t):
    tries = [0]

    def short(c, q):
        tries[0] += 1
        c.send({"f": 0, "offset": 0, "size": 3, "mtime": T0})
        c.data(b"ab")
        raise Closed("koniec")

    def eat(c, q):
        tries[0] += 1
        c.send({"need": [[0, 0]], "skip": [], "deny": []})
        c.json(), c.frame()
        raise Closed("koniec")
    with Partner(t, "dokola") as p, t.temp() as box:
        p.write("a", b"abc")
        Path(box, "hore").write_bytes(b"x" * 900_000)
        p.srv.op_get, p.srv.op_put, notes = short, eat, []
        for start in (lambda: t.node.download(p.fp, ["Fotky/a"], box), lambda: t.node.upload(p.fp, [str(Path(box, "hore"))], "Fotky")):
            tries[0], tid = 0, start()
            try:
                got = p.wait(tid, 45)
            except AssertionError:
                t.node.cancel(tid)
                raise AssertionError(f"po 45 s a {tries[0]} pokusoch stále beží") from None
            assert got["state"] == "failed", got
            notes.append(tries[0])
        return f"pokusy {notes}"


@attack("7", "cudzie párovanie nevyskočí namiesto dialógu používateľa ani pred overením záväzku", node=True)
def _(t):
    h, victim = fresh(t, "votrelec"), rp.Server(fresh(t, "telefon"), "Telefón")
    ev = threading.Event()
    ev.ok = False
    victim.decide = lambda *a: ev
    victim.start("127.0.0.1", 0)
    try:
        with t.anon(h, source=t.source()) as c:
            begin(c, h)
            time.sleep(0.3)
            early = t.node.pairing()
        t.failed()
        time.sleep(0.5)
        late = t.node.pairing()
        assert not early and not late, f"pred overením ukazuje {early}, po zavretí {late}"
        time.sleep(5.5)
        t.node.pair("127.0.0.1", victim.port)
        mine, stop = t.compare(), threading.Event()

        def hammer():
            with t.anon(h, source="127.0.0.91", name="Telefón") as c:
                while not stop.wait(0.01):
                    try:
                        na, _ = begin(c, h)
                    except PeerError:
                        continue
                    c.c.send({"nonce": na.hex()})
                    stop.wait(4)
        th = threading.Thread(target=hammer)
        th.start()
        try:
            time.sleep(0.4)
            began = time.monotonic()
            ev.set()
            while time.monotonic() - began < 2:
                p = t.node.pairing()
                assert not (p and p["incoming"] and p["code"]), \
                    f"{time.monotonic() - began:.2f} s po konci vlastného párovania ({mine['code']}) svieti cudzí kód {p['code']}"
                time.sleep(0.01)
        finally:
            stop.set()
            th.join(6)
            t.failed()
            t.node.answer(False)
            t.node.dismiss()
    finally:
        victim.stop()


@attack("8", "nekonečný zoznam: prázdny s more aj stále nové položky klient ukončí", node=True)
def _(t):
    with Partner(t, "more") as p, t.temp() as box:
        p.write("x/a", b"abc")
        sent = [0]

        def endless(full):
            def go(c, q):
                n = 0
                while True:
                    c.send({"items": [item(f"{n}-{i}", size=0) for i in range(500)] if full else [], "more": True})
                    n += 1
                    sent[0] = n
            return go
        before, notes = t.node.rpc("@mem"), []
        for full in (False, True):
            sent[0] = 0
            p.srv.op_tree = endless(full)
            got = p.wait(t.node.download(p.fp, ["Fotky/x"], box), 60)
            assert got["state"] == "failed", got
            assert sent[0] < (420 if full else 200), f"prečítal {sent[0]} strán"
            notes.append(sent[0])
            p.srv.op_list = endless(full)
            code_of(lambda: t.node.list(p.fp, "Fotky"))
            del p.srv.op_list
        grown = t.node.rpc("@mem") - before
        assert grown < 250, f"pamäť +{grown} MB"
        return f"strany {notes}, pamäť +{grown} MB"


@attack("8", "zlé typy v zozname a v hello servera uzol prežije", node=True)
def _(t):
    with Partner(t, "typy") as p, t.temp() as box:
        p.write("x/a", b"abc")
        for page in ({"items": 5}, {"items": [5]}, {"items": [None]}, {}, {"items": [{}]}, {"items": [item("a", size=-1)]}, {"items": [item("a", size="x")]},
                     {"items": [item("a", mtime=1 << 70)]}, {"items": [item("a", size=1 << 62)]}, {"items": [item(5)]}, {"items": [item("a"), item("a")]}):
            p.srv.op_tree = lambda c, q: c.send({"more": False, **page})
            got = p.wait(t.node.download(p.fp, ["Fotky/x"], box))
            assert got["state"] in ("failed", "done"), got
        del p.srv.op_tree
        for name, look in ((5, 5), ({"a": 1}, {"theme": "<script>", "background": [], "sounds": "x", "at": 1 << 80}), ("\u0007<b>" + "x" * 500, None)):
            p.srv.name, p.srv.look = name, look
            try:
                t.node.list(p.fp, "")
            except PeerError:
                pass
            rec = next(x for x in t.node.paired() if x["fp"] == p.fp)
            assert isinstance(rec["name"], str) and len(rec["name"]) <= 40 and "\u0007" not in rec["name"], rec
            assert t.node.rpc("@get", "look").get("theme") in rp.THEMES


@attack("4", "server s iným certifikátom než spárovaný: klient skončí pred prvým rámcom", node=True)
def _(t):
    with Partner(t, "zamena") as p, t.temp() as box, t.temp() as src:
        p.write("a", b"abc")
        assert t.node.list(p.fp, "Fotky")
        port = p.srv.port
        p.srv.stop()
        time.sleep(0.3)
        fake, frames = Home(p.root / "falosny"), []
        # podvodník prijme akýkoľvek certifikát a zapíše každý bajt aplikácie
        sock = socket.create_server(("127.0.0.1", port))
        ctx = rp.ssl.SSLContext(rp.ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = rp.ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(fake.cert_file, fake.key_file)
        hits = [0]

        def serve():
            while True:
                try:
                    raw, _ = sock.accept()
                except OSError:
                    return
                hits[0] += 1
                try:
                    raw.settimeout(3)
                    with ctx.wrap_socket(raw, server_side=True) as s:
                        if got := s.recv(1000):
                            frames.append(got)
                except OSError:
                    pass
        threading.Thread(target=serve, daemon=True).start()
        try:
            code_of(lambda: t.node.list(p.fp, "Fotky"))
            got = p.wait(t.node.download(p.fp, ["Fotky/a"], box))
            assert got["state"] == "failed" and not os.listdir(box), got
            Path(src, "tajne").write_bytes(b"tajne")
            assert p.wait(t.node.upload(p.fp, [str(Path(src, "tajne"))], "Fotky"))["state"] == "failed"
            assert hits[0] and not frames, (hits, frames)
        finally:
            sock.close()


@attack("8", "server klame v pláne put: klient pošle iba to, čo ponúkol, a nezasekne sa", node=True)
def _(t):
    with Partner(t, "plan") as p, t.temp() as src:
        Path(src, "a").write_bytes(b"0123456789")
        got_data = []

        def play(plan):
            def go(c, q):
                c.send(plan)
                c.idle, total = 4, b""
                try:
                    while True:
                        f = c.frame()
                        if isinstance(f, bytes):
                            total += f
                            if len(total) >= 10:
                                break
                finally:
                    got_data.append(total)
                c.send({"done": True, "failed": []})
            return go
        for plan in ({"need": [[5, 0]]}, {"need": [[-1, 0]]}, {"need": [[0, 99]]}, {"need": [[0, -5]]}, {"need": [["0", 0]]}, {"need": 5}, {"need": [0]}, {},
                     {"need": [[0, 0]] * 50}, {"need": [], "skip": [7], "deny": [[9, "<b>"]]}, {"need": [], "skip": [], "deny": 5}):
            p.srv.op_put = play({"skip": [], "deny": [], **plan})
            end = p.wait(t.node.upload(p.fp, [str(Path(src, "a"))], "Fotky"), 20)
            assert end["state"] in ("failed", "done"), end
        assert all(d in b"0123456789" for d in got_data), got_data


@attack("7", "server v párovaní: zlá nonce, ok bez rozhodnutia používateľa", node=True)
def _(t):
    def server(play):
        h = Home(t.tmp / f"zly-{secrets.token_hex(2)}")
        srv = rp.Server(h, "Zlý")
        srv._pair = play
        return srv.start("127.0.0.1", 0), h
    for nonce in ("", "ab", "zz" * 32, 5, None, "00" * 33):
        srv, h = server(lambda c, q: (c.send({"nonce": nonce}), time.sleep(1)))
        t.node.pair("127.0.0.1", srv.port)
        got = until(lambda: (lambda x: x if x and x["state"] != "connecting" else None)(t.node.pairing()), 8)
        assert got["state"] == "failed" and not got["code"], (nonce, got)
        t.node.dismiss()
        srv.stop()

    def eager(c, q):
        c.send({"nonce": "11" * 32})
        c.json()
        c.send({"ok": True})
        time.sleep(2)
    srv, h = server(eager)
    t.node.pair("127.0.0.1", srv.port)
    t.compare()
    time.sleep(1)
    assert not any(p["fp"] == h.fp for p in t.node.paired()), "uložil bez súhlasu"
    t.node.answer(False)
    time.sleep(0.5)
    assert not any(p["fp"] == h.fp for p in t.node.paired())
    t.node.dismiss()
    srv.stop()


@attack("8", "súbor, ktorý už v cieli je, sťahovanie nezničí", node=True)
def _(t):
    with Partner(t, "existuje") as p, t.temp() as box:
        p.write("a", b"zo servera")
        Path(box, "a").write_bytes(b"moje dolezite")
        got = p.wait(t.node.download(p.fp, ["Fotky/a"], box))
        left = {f.name: f.read_bytes() for f in Path(box).iterdir()}
        assert b"moje dolezite" in left.values(), f"pôvodný súbor je preč: {left}, {got['state']}"
        return f"stav {got['state']}, súbory {sorted(left)}"


if __name__ == "__main__":
    sys.exit(cf.main(RULES, __doc__))
