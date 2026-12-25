"""Synchronizácia priečinkov.

    python tests/test_sync.py                       všetko, asi minútu
    python tests/test_sync.py Pairs                 len dva skutočné uzly na 127.0.0.1
    python tests/test_sync.py --random 600          len náhodné zmeny, 600 sekúnd
    python tests/test_sync.py --seed 12345          zopakuje jeden náhodný prípad
    python tests/test_sync.py --random 600 --real   to isté proti skutočnému uzlu; ide aj so --seed
    python tests/test_sync.py --big                 50 000 súborov: ako dlho trvajú kolá a koľko stojí pokoj
"""
import ctypes
import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path[:0] = [str(HERE.parent / "wifishare"), str(HERE)]
import fast  # noqa: E402
import sync  # noqa: E402
import lang  # noqa: E402

lang.DEFAULT = lang.code = "sk"           # testy čítajú slovenské texty
from fast import FastError  # noqa: E402
from sync import Abort, SyncEngine, key  # noqa: E402

T0 = 1766400000
SHARE = "Zdieľané"
SECONDS = 20                        # koľko z bežného behu dostanú náhodné zmeny


def write(path, data=b"x", mtime=T0):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def until(fn, wait=15.0, what="podmienka"):
    def look():
        try:
            return fn()
        except OSError:                 # súbor sa práve vymieňa
            return None
    end = time.monotonic() + wait
    while not (got := look()):
        if time.monotonic() > end:
            raise AssertionError(f"do {wait} s nenastalo: {what}")
        time.sleep(0.02)
    return got


def wipe(path):
    def force(fn, name, _):
        os.chmod(name, stat.S_IWRITE)
        fn(name)
    shutil.rmtree(fast._long(str(path)), onexc=force, ignore_errors=False)


def locked(path):
    """Otvorí súbor tak, že ho nikto iný neotvorí ani nepremenuje."""
    handle = sync.kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, sync.INVALID), ctypes.get_last_error()
    return handle


def disk(root):
    """{cesta: obsah, alebo None pre priečinok}, bez priečinkov synchronizácie."""
    root, out = fast._long(str(root)), {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.lower().startswith(".wfs-")]
        rel = os.path.relpath(folder, root).replace("\\", "/")
        rel = "" if rel == "." else rel + "/"
        out |= {rel + d: None for d in dirs}
        for f in files:
            with open(os.path.join(folder, f), "rb") as x:
                out[rel + f] = x.read()
    return out


def kept(root, meta):
    """Obsahy vo verziách."""
    return {b for p in Path(fast._long(str(root)), meta).glob("*/versions/**/*") if p.is_file() for b in [p.read_bytes()]}


class Kill(BaseException):
    """Program zabitý uprostred práce."""


class Fake:
    """Druhé zariadenie v pamäti; nahrádza sync.Link. `hook` sa volá pred každou operáciou aj po nej;
    dostane aj cestu, ktorej sa týka."""
    FP = "ab" * 32

    def __init__(self, node=None):
        self.files, self.dirs = {}, {}          # kľúč -> [cesta, obsah, čas] / cesta; bez mena zdieľania
        self.mode, self.up, self.kind = "full", True, "windows"
        self.hook = lambda op, after, rel: None
        self.calls = []

    def device(self, fp):
        return {"fp": fp, "name": "Notebook", "kind": self.kind, "online": self.up} if fp == self.FP else None

    def abort(self):
        pass

    # -- ako disk
    def has(self, rel):
        return key(rel) in self.files or key(rel) in self.dirs

    def parent_ok(self, rel):
        up = sync.parent(rel)
        return not up or key(up) in self.dirs

    def write(self, rel, data, mtime):
        assert key(rel) not in self.dirs and self.parent_ok(rel), rel
        old = self.files.get(key(rel))
        self.files[key(rel)] = [old[0] if old else self.spelled(rel), data, mtime]

    def spelled(self, rel):
        up = sync.parent(rel)
        return sync.join(self.dirs[key(up)] if up else "", sync.base_name(rel))

    def make(self, rel):
        for i, c in enumerate(rel + "/"):
            if c == "/" and not self.has(rel[:i]):
                self.dirs[key(rel[:i])] = self.spelled(rel[:i])

    def move(self, a, b):
        ka, kb = key(a), key(b)
        if not self.has(a):
            raise FastError("notfound")
        if ka != kb and self.has(b):
            raise FastError("exists")
        if not self.parent_ok(b):
            raise FastError("notfound")
        if kb.startswith(ka + "\\"):
            raise FastError("badpath")
        b = self.spelled(b)
        for store in (self.files, self.dirs):
            for k in [k for k in store if k == ka or k.startswith(ka + "\\")]:
                v = store.pop(k)
                old = v if isinstance(v, str) else v[0]
                new = b + old[len(a):]
                store[key(new)] = new if isinstance(v, str) else [new, *v[1:]]

    def drop(self, rel):
        k = key(rel)
        if not self.has(rel):
            raise FastError("notfound")
        for store in (self.files, self.dirs):
            for x in [x for x in store if x == k or x.startswith(k + "\\")]:
                del store[x]

    def user(self):
        """To isté ako disk()."""
        return {rel: data for rel, data in [(v[0], v[1]) for v in self.files.values()] + [(d, None) for d in self.dirs.values()]
                if not rel.startswith(".wfs-")}

    def kept(self):
        return {v[1] for v in self.files.values() if v[0].startswith(".wfs-sync/") and "/versions/" in v[0]}

    def staged(self):
        return [v[0] for v in self.files.values() if v[0].startswith(".wfs-sync/") and "/in/" in v[0]]

    # -- ako spojenie
    def _op(self, name, fn, *args, at=""):
        if not self.up:
            raise Abort("offline")
        self.calls.append(name)
        self.hook(name, False, at)
        out = fn(*args)
        self.hook(name, True, at)
        return out

    @staticmethod
    def _rel(path):
        share, _, rel = path.partition("/")
        fast.split_path(path)
        if share != SHARE:
            raise FastError("notfound")
        return rel

    def _items(self, top, deep):
        if top and key(top) not in self.dirs:
            raise FastError("notfound")
        start, out = key(top) + "\\" if top else "", []
        cut = len(top) + 1 if top else 0
        for store in (self.dirs, self.files):
            for k, v in sorted(store.items()):
                if k.startswith(start) and (deep or "\\" not in k[len(start):]):
                    rel = v if isinstance(v, str) else v[0]
                    out.append({"name": rel[cut:], "dir": True} if isinstance(v, str) else
                               {"name": rel[cut:], "dir": False, "size": len(v[1]), "mtime": v[2]})
        return out

    def list(self, fp, path):
        if not path:
            return self._op("list", lambda: [{"name": SHARE, "dir": True, "mode": self.mode}])
        return self._op("list", lambda: self._items(self._rel(path), False))

    def tree(self, fp, path, alive):
        return self._op("tree", lambda: (self._items(self._rel(path), True), []))

    def mkdir(self, fp, path):
        def run(rel=self._rel(path)):
            if self.has(rel):
                raise FastError("exists")
            if not self.parent_ok(rel):
                raise FastError("notfound")
            self.make(rel)
        self._op("mkdir", run, at=self._rel(path))

    def delete(self, fp, path):
        rel = self._rel(path)
        assert rel.startswith(".wfs-sync/") and ("/in/" in rel or "/versions/" in rel), rel
        self._op("delete", self.drop, rel)

    def rename(self, fp, path, to):
        self._op("rename", self.move, self._rel(path), self._rel(to), at=self._rel(to if "/.wfs-sync/" in path else path))

    def get(self, fp, files, alive):
        def one(path, local, size, mtime):
            x = self.files.get(key(self._rel(path)))
            if not x:
                return "notfound"
            assert not os.path.lexists(local)
            write(local, x[1], x[2])
            return len(x[1]), x[2]
        return [self._op("get", one, *f, at=self._rel(f[0])) for f in files]

    def put(self, fp, base, files, alive):
        self.make(self._rel(base))

        def one(path, local, size, mtime):
            try:
                with open(local, "rb") as f:
                    st, data = os.fstat(f.fileno()), f.read()
            except OSError as e:
                return sync.error_code(e)
            assert path.startswith(base + "/")
            now = st.st_mtime_ns // sync.SEC
            self.write(self._rel(path), data, now)
            return len(data), now
        return [self._op("put", one, *f, at=os.path.basename(f[1])) for f in files]


class Far(sync.Link):
    """Skutočný uzol s tým istým rozhraním pre testy, aké má Fake."""

    def __init__(self, node, root):
        super().__init__(node)
        self.root = root
        self.hook = lambda op, after, rel: None

    def user(self):
        return disk(self.root)

    def kept(self):
        return kept(self.root, ".wfs-sync")

    def staged(self):
        return [p for p in Path(self.root).glob(".wfs-sync/*/in/*") if p.is_file()]

    def _op(self, name, at, fn, *args):
        at = at.partition(self.root.name + "/")[2] or at        # cesta v páre, bez zdieľania
        self.hook(name, False, at)
        out = fn(*args)
        self.hook(name, True, at)
        return out

    def list(self, fp, path):
        return self._op("list", "", super().list, fp, path)

    def tree(self, fp, path, alive):
        return self._op("tree", "", super().tree, fp, path, alive)

    def mkdir(self, fp, path):
        self._op("mkdir", path, super().mkdir, fp, path)

    def delete(self, fp, path):
        assert "/.wfs-sync/" in path, path
        self._op("delete", "", super().delete, fp, path)

    def rename(self, fp, path, to):
        self._op("rename", to if "/.wfs-sync/" in path else path, super().rename, fp, path, to)

    def get(self, fp, files, alive):
        return self._op("get", files[0][0], super().get, fp, files, alive)

    def put(self, fp, base, files, alive):
        return self._op("put", os.path.basename(files[0][1]), super().put, fp, base, files, alive)


class FakeEngine(SyncEngine):
    SETTLE = 0
    fake = None

    def LINK(self, node):               # noqa: N802
        return self.fake


class World:
    """Miestny priečinok na disku, vzdialený v pamäti a motor nad nimi."""

    def __init__(self, base, real=None):
        self.dir = Path(tempfile.mkdtemp(prefix="s-", dir=base))
        self.root, self.home = self.dir / "tu", self.dir / "home"
        self.root.mkdir()
        self.engine = None
        if real:                        # (uzol, odtlačok druhého, zdieľanie, jeho priečinok na disku)
            node, fp, share, far = real
            self.fake = Far(node, far / self.dir.name)
            self.fake.root.mkdir()
            share = f"{share}/{self.dir.name}"
        else:
            node, fp, share = SimpleNamespace(name="Počítač", home=self.home), Fake.FP, SHARE
            self.fake = Fake()
        self.node = node
        self.boot()
        self.id = self.engine.add(fp, share, str(self.root))

    def boot(self):
        self.close()
        kind = type("Engine", (FakeEngine,), {"fake": self.fake})
        self.engine = kind(self.node, self.home)

    def close(self):
        for p in self.engine.pairs.values() if self.engine else ():
            if p.watch:
                p.watch.close()
                p.watch = None

    @property
    def pair(self):
        return self.engine.pairs[self.id]

    def turn(self):
        self.engine._turn(self.pair)
        return self.engine.list()[0]

    def settle(self, limit=12):
        """Opakuje kolá a potvrdzuje plány, kým nie je pokoj."""
        for _ in range(limit):
            got = self.turn()
            if got["state"] == "waiting":
                assert self.engine.confirm(self.id)
            elif got["state"] == "idle" and not self.pair.again and not got["problems"]:
                return got
        raise AssertionError(f"neustálilo sa: {got}")

    def equal(self):
        here, there = disk(self.root), self.fake.user()
        assert here == there, f"\ntu:  {sorted(here.items())}\ntam: {sorted(there.items())}"
        return here

    def present(self):
        return {v for v in disk(self.root).values() if v is not None} | {v for v in self.fake.user().values() if v is not None} \
            | kept(self.root, ".wfs-sync.part") | self.fake.kept()


# --------------------------------------------------------------------------- náhodné zmeny
NAMES = ["a", "b", "C", "d.txt", "E.txt", "žltý kôň.doc"]


class Chaos:
    """Jeden náhodný prípad. Všetko závisí len od semienka."""

    def __init__(self, seed, base, real=None):
        self.seed, self.rnd, self.w = seed, random.Random(seed), World(base, real)
        self.log, self.need, self.live, self.count, self.clock = [], set(), set(), 0, T0
        self.skew = 2 * self.rnd.randint(-5000, 5000) + 1       # hodiny druhej strany; nepárne, takže časy sa nezhodnú
        self.runs = self.breaks = self.edits = 0
        self.budget = None

    # -- obsah
    def data(self):
        self.count += 1
        return f"{self.count}:".encode() + b"." * self.rnd.randint(0, 12)

    def tick(self):
        self.clock += 2 * self.rnd.randint(1, 3)
        return self.clock

    def check(self, where):
        lost = self.need - self.w.present()
        assert not lost, f"stratené {where}: {lost}"

    # -- používateľ
    def user(self, aim=""):
        """Náhodná zmena; `aim` je cesta, na ktorej motor práve pracuje."""
        self.check("pred zmenou")
        side = self.rnd.random() < 0.5
        seen = self.w.fake.user if side else lambda: disk(self.w.root)
        before = Counter(seen().values())
        if side and isinstance(self.w.fake, Far):
            self.here(aim, self.w.fake.root, self.skew)
        else:
            (self.there if side else self.here)(aim)
        after = Counter(seen().values())
        self.edits += 1
        self.need = self.w.present()
        self.live = (self.live - set(before - after) | set(after - before)) - {None}    # čo nikto nezmazal ani neprepísal

    def pick(self, seen, dirs):
        found = sorted(k for k, v in seen.items() if (v is None) == dirs)
        return self.rnd.choice(found) if found else None

    def name(self, seen):
        folder = self.pick(seen, True) if self.rnd.random() < 0.6 else ""
        name = self.rnd.choice(NAMES)
        if self.rnd.random() < 0.2:
            name = name.swapcase()
        rel = f"{folder}/{name}" if folder else name
        return rel if rel.count("/") < 4 else name

    def choose(self, seen, aim):
        if aim:
            real = next((r for r in seen if key(r) == key(aim)), None)
            return self.rnd.choice(["new", "edit", "same", "delete", "swap", "rename"] if real and seen[real] is not None else
                                   ["rmtree", "rename"] if real else ["new", "new", "mkdir"]), real, self.name(seen) if real else aim
        what = self.rnd.choice(["new", "new", "new", "edit", "edit", "edit", "delete", "delete", "mkdir", "rmtree", "rename", "rename",
                                "case", "swap", "touch", "readonly", "same"])
        return what, self.pick(seen, what in ("rmtree",) or what in ("rename", "case") and self.rnd.random() < 0.3), self.name(seen)

    def here(self, aim, root=None, skew=0):
        root = root or self.w.root
        seen = disk(root)
        what, rel, new = self.choose(seen, aim)
        self.log.append(("tam" if skew else "tu", what, rel, new))
        full = lambda r: root / r                        # noqa: E731
        try:
            if what == "new" and not os.path.lexists(full(new)):
                write(full(new), self.data(), self.tick() + skew)
            elif what == "mkdir":
                full(new).mkdir(exist_ok=True)
            elif not rel:
                return
            elif what in ("edit", "same", "touch"):
                data = full(rel).read_bytes()
                data = self.data() if what == "edit" else data if what == "touch" else self.same(data)
                os.chmod(full(rel), stat.S_IWRITE)
                write(full(rel), data, self.tick() + skew)
            elif what == "delete":
                os.chmod(full(rel), stat.S_IWRITE)
                full(rel).unlink()
            elif what == "rmtree":
                wipe(full(rel))
            elif what == "rename" and not os.path.lexists(full(new)):
                os.rename(full(rel), full(new))
            elif what == "case":
                os.rename(full(rel), full(rel).with_name(full(rel).name.swapcase()))
            elif what == "swap":
                os.chmod(full(rel), stat.S_IWRITE)
                full(rel).unlink()
                full(rel).mkdir()
            elif what == "readonly":
                os.chmod(full(rel), stat.S_IREAD)
        except OSError as e:
            self.log.append(("chyba", str(e)))

    def same(self, data):
        self.count += 1
        return (f"{self.count}:".encode() + b"." * len(data))[:max(len(data), len(str(self.count)) + 1)]

    def there(self, aim):
        f, seen = self.w.fake, self.w.fake.user()
        what, rel, new = self.choose(seen, aim)
        self.log.append(("tam", what, rel, new))
        if what == "new" and f.parent_ok(new) and not f.has(new):
            f.write(new, self.data(), self.tick() + self.skew)
        elif what == "mkdir" and f.parent_ok(new) and not f.has(new):
            f.make(new)
        elif not rel:
            return
        elif what in ("edit", "same", "touch"):
            old = f.files[key(rel)][1]
            f.write(rel, self.data() if what == "edit" else old if what == "touch" else self.same(old), self.tick() + self.skew)
        elif what in ("delete", "rmtree", "swap"):
            f.drop(rel)
            if what == "swap":
                f.make(rel)
        elif what in ("rename", "case"):
            to = new if what == "rename" else sync.join(sync.parent(rel), sync.base_name(rel).swapcase())
            try:
                f.move(rel, to)
            except FastError:
                pass

    # -- prerušenia
    def hook(self, op, after, rel):
        self.budget -= 1
        if self.budget > 0:
            return
        self.budget = self.rnd.randint(1, self.rnd.choice((6, 20, 60)))
        what = self.rnd.choice(["user", "user", "offline", "kill"])
        self.log.append((what, op, after, rel))
        if what == "user":
            for _ in range(self.rnd.randint(1, 3)):
                self.user(rel if self.rnd.random() < 0.6 and not rel.startswith(".wfs-") else "")
            return
        self.breaks += 1
        raise Kill if what == "kill" else Abort("offline")

    def disturbed(self):
        """Jedno kolo, do ktorého niečo zasiahne."""
        self.budget = self.rnd.randint(1, self.rnd.choice((6, 20, 60)))
        self.w.fake.hook = self.hook
        real = sync.Local.rename

        def rename(side, a, b):
            at = b if a.startswith(".wfs-") else a
            self.hook("rename tu", False, at)
            real(side, a, b)
            self.hook("rename tu", True, at)
        sync.Local.rename = rename
        try:
            got = self.w.turn()
            if got["state"] == "waiting" and self.rnd.random() < 0.5:
                self.w.engine.confirm(self.w.id)
        except Kill:
            self.w.boot()                       # čo bolo len v pamäti, je preč
        finally:
            sync.Local.rename = real
            self.w.fake.hook = lambda op, after, rel: None
        self.runs += 1

    def damage(self):
        state = self.w.home / "sync" / f"{self.w.id}.json"
        if state.exists():
            raw = state.read_bytes()
            state.write_bytes(raw[:self.rnd.randint(0, len(raw) - 1)])
            self.w.boot()
            self.log.append(("poškodený stav",))
            self.live.clear()                   # nedokončené kolo si už nemá odkiaľ pamätať; obsah je vo verziách

    def play(self, rounds=8):
        try:
            for _ in range(rounds):
                if not self.w.pair.watch and self.rnd.random() < 0.5:     # s hlásením zmien od Windows aj bez neho
                    self.w.pair.watch = sync.Watch(self.w.pair.local)
                    assert self.w.pair.watch.handle
                for _ in range(self.rnd.randint(0, 6)):
                    self.user()
                if self.rnd.random() < 0.04:
                    self.damage()
                handle = None
                if self.rnd.random() < 0.15 and (rel := self.pick(disk(self.w.root), False)):
                    self.log.append(("zamknuté", rel))
                    handle = locked(self.w.root / rel)
                    try:
                        self.w.turn()
                        self.runs += 1
                    finally:
                        sync.kernel32.CloseHandle(handle)
                    self.check("po kole so zamknutým súborom")
                for _ in range(self.rnd.randint(0, 3)):
                    self.disturbed()
                    self.check("po prerušenom kole")
                self.w.settle()
                self.runs += 1
                self.check("po kole")
                gone = self.live - set(self.w.equal().values())
                assert not gone, f"úprava ostala len vo verziách: {gone}"
                assert not self.w.fake.staged() and not list(self.w.root.glob(".wfs-sync.part/*/in/*")), "odkladisko"
            return self
        except BaseException as e:
            for line in self.log[-60:]:
                print("  ", *line)
            print(f"SEMIENKO {self.seed}: {type(e).__name__}: {e}")
            raise
        finally:
            self.w.close()
            wipe(self.w.dir)


def chaos(seconds, seeds=None, real=None):
    base = tempfile.mkdtemp(prefix="wfs-sync-", dir=os.environ.get("WFS_TEST_DIR"))
    first = random.SystemRandom().randrange(1, 10 ** 9)
    runs = breaks = edits = n = 0
    end = time.monotonic() + seconds
    try:
        for seed in seeds or iter(lambda: first + n, None):
            if not seeds and time.monotonic() > end:
                break
            c = Chaos(seed, base, real).play()
            n, runs, breaks, edits = n + 1, runs + c.runs, breaks + c.breaks, edits + c.edits
    finally:
        print(f"náhodné{' so skutočným uzlom' if real else ''}: semienka {seeds or f'{first} až {first + n}'}, prípady {n}, kolá {runs}, prerušenia {breaks}, zmeny {edits}",
              flush=True)
        shutil.rmtree(base, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wfs-sync-", dir=os.environ.get("WFS_TEST_DIR")))
        self.addCleanup(wipe, self.tmp)

    def refused(self, code, fn, *args):
        with self.assertRaises(FastError) as c:
            fn(*args)
        self.assertEqual(c.exception.code, code)


class Rules(Base):
    """Jednotlivé pravidlá proti zariadeniu v pamäti."""

    def setUp(self):
        super().setUp()
        self.w = World(self.tmp)
        self.root, self.fake = self.w.root, self.w.fake

    def there(self, rel, data, mtime=T0 + 1):
        self.fake.make(sync.parent(rel)) if "/" in rel else None
        self.fake.write(rel, data, mtime)

    def many(self, n=40):
        for i in range(n):
            write(self.root / "p" / f"{i}.txt", b"%d" % i)
        self.w.settle()

    def test_first_run_merges(self):
        write(self.root / "rovnaký.txt", b"r", T0)
        self.there("rovnaký.txt", b"r", T0)
        write(self.root / "čas.txt", b"obsah", T0)
        self.there("čas.txt", b"obsah", T0 + 500)
        write(self.root / "iný.txt", b"starsi", T0)
        self.there("iný.txt", b"novsi obsah", T0 + 9)
        write(self.root / "dĺžka.txt", b"abc", T0 + 100)
        self.there("dĺžka.txt", b"abd", T0)
        write(self.root / "len tu/a", b"1")
        self.there("len tam/b", b"2")
        (self.root / "prázdny").mkdir()
        self.w.settle()
        got = self.w.equal()
        self.assertEqual((got["iný.txt"], got["dĺžka.txt"], got["čas.txt"], got["rovnaký.txt"]), (b"novsi obsah", b"abc", b"obsah", b"r"))
        copies = {k: v for k, v in got.items() if "(konflikt" in k}
        self.assertEqual(sorted(copies.values()), [b"abd", b"starsi"])
        for name, device in (("iný", "Počítač"), ("dĺžka", "Notebook")):
            self.assertTrue(any(k.startswith(f"{name} (konflikt, {device}, 20") and k.endswith(").txt") for k in copies), copies)
        self.assertIn("prázdny", got)
        self.assertFalse(kept(self.root, ".wfs-sync.part") | self.fake.kept(), "prvé kolo nesmie nič nahradiť")
        self.assertEqual(len(self.w.engine.list()[0]["conflicts"]), 2)

    def test_replace_and_delete_keep_versions(self):
        self.many(12)
        write(self.root / "p/0.txt", b"nove tu", T0 + 50)
        self.there("p/1.txt", b"nove tam", T0 + 51)
        (self.root / "p/2.txt").unlink()
        self.fake.drop("p/3.txt")
        self.w.settle()
        got = self.w.equal()
        self.assertEqual((got["p/0.txt"], got["p/1.txt"]), (b"nove tu", b"nove tam"))
        self.assertFalse({"p/2.txt", "p/3.txt"} & got.keys())
        self.assertEqual(self.fake.kept(), {b"0", b"2"})
        self.assertEqual(kept(self.root, ".wfs-sync.part"), {b"1", b"3"})

    def test_edit_beats_delete(self):
        self.many(12)
        write(self.root / "p/0.txt", b"uprava tu", T0 + 50)
        self.fake.drop("p/0.txt")
        (self.root / "p/1.txt").unlink()
        self.there("p/1.txt", b"uprava tam", T0 + 51)
        self.w.settle()
        got = self.w.equal()
        self.assertEqual((got["p/0.txt"], got["p/1.txt"]), (b"uprava tu", b"uprava tam"))

    def test_edited_file_keeps_deleted_folder(self):
        self.many(3)
        self.fake.drop("p")
        write(self.root / "p/1.txt", b"uprava", T0 + 50)
        self.w.settle()
        self.assertEqual(self.w.equal(), {"p": None, "p/1.txt": b"uprava"})

    def test_many_waits_for_exact_plan(self):
        self.many()
        for i in range(20):
            (self.root / "p" / f"{i}.txt").unlink()
        got = self.w.turn()
        self.assertEqual((got["state"], got["plan"]["why"], got["plan"]["delete_remote"]), ("waiting", ["many"], 20))
        self.assertEqual(len(self.fake.user()), 41)
        self.assertFalse(self.w.engine.confirm(self.w.id, "iný"))
        (self.root / "p/20.txt").unlink()               # po ukázaní pribudlo ďalšie
        self.assertTrue(self.w.engine.confirm(self.w.id))
        got = self.w.turn()
        self.assertEqual((got["state"], got["plan"]["delete_remote"]), ("waiting", 21))
        self.assertEqual(len(self.fake.user()), 41)
        old = self.w.pair.plan["token"]
        (self.root / "p/21.txt").unlink()
        self.w.engine._turn(self.w.pair)                # plán sa zmenil skôr, než ho okno prečítalo
        self.assertFalse(self.w.engine.confirm(self.w.id, old))
        self.assertFalse(self.w.engine.confirm(self.w.id), "tento plán ešte nikto nevidel")
        self.assertEqual(self.w.engine.list()[0]["plan"]["delete_remote"], 22)
        self.assertTrue(self.w.engine.confirm(self.w.id))
        self.w.settle()
        self.assertEqual(len(self.w.equal()), 19)
        self.assertEqual(self.fake.kept(), {b"%d" % i for i in range(22)})

    def test_many_replaced(self):
        self.many()
        for i in range(15):
            self.there(f"p/{i}.txt", b"zasifrovane", T0 + 99)
        got = self.w.turn()
        self.assertEqual((got["state"], got["plan"]["replace_local"]), ("waiting", 15))
        self.assertEqual((self.root / "p/0.txt").read_bytes(), b"0")

    def test_empty_and_missing_root(self):
        self.many(3)
        wipe(self.root / "p")
        got = self.w.turn()
        self.assertEqual((got["state"], got["plan"]["why"]), ("waiting", ["empty_local"]))
        self.assertEqual(len(self.fake.user()), 4)
        os.rename(self.root, str(self.root) + "-")
        got = self.w.turn()
        self.assertEqual((got["state"], got["code"], got["plan"]), ("error", "local_missing", None))
        self.assertFalse(self.w.engine.confirm(self.w.id))
        self.root.mkdir()                               # na jeho mieste je iný, prázdny priečinok
        got = self.w.turn()
        self.assertEqual((got["state"], got["plan"]["why"], got["plan"]["delete_remote"]),
                         ("waiting", ["empty_local", "other_local"], 0))
        self.assertFalse(list(self.root.iterdir()))
        self.w.engine.confirm(self.w.id)
        self.w.settle()
        self.assertEqual(len(self.w.equal()), 4)

    def test_remote_gone_or_other(self):
        self.many(3)
        self.fake.mode = "read"
        self.assertEqual(self.w.turn()["code"], "denied")
        self.fake.mode, files, dirs = "full", self.fake.files, self.fake.dirs
        self.fake.files, self.fake.dirs = {}, {}
        got = self.w.turn()
        self.assertEqual((got["state"], got["plan"]["why"], got["plan"]["delete_local"]), ("waiting", ["empty_remote", "other_remote"], 0))
        self.fake.files, self.fake.dirs = files, dirs
        self.assertEqual(self.w.settle()["state"], "idle")
        self.fake.up = False
        self.assertEqual(self.w.turn()["state"], "offline")
        self.assertEqual(len(disk(self.root)), 4)

    def test_restored_backup_only_merges(self):
        self.many(3)
        shutil.copytree(self.root, self.tmp / "záloha")
        self.many(6)
        write(self.root / "p/0.txt", b"nova verzia", T0 + 70)
        self.w.settle()
        wipe(self.root)
        shutil.copytree(self.tmp / "záloha", self.root)
        self.w.settle()
        got = self.w.equal()
        self.assertLessEqual({b"%d" % i for i in range(6)} | {b"nova verzia"}, set(got.values()))

    def test_damaged_state_only_merges(self):
        self.many(6)
        state = self.w.home / "sync" / f"{self.w.id}.json"
        for raw in (b"", b"{}", state.read_bytes()[:-1], state.read_bytes().replace(b'"v":1', b'"v":2')):
            state.write_bytes(raw)
            (self.root / "p/0.txt").unlink(missing_ok=True)
            self.w.boot()
            self.w.settle()
            self.assertIn("p/0.txt", self.w.equal(), "bez stavu sa nesmie mazať")

    def test_type_changes(self):
        self.many(8)
        (self.root / "p/0.txt").unlink()
        write(self.root / "p/0.txt/x", b"v priecinku")
        self.fake.drop("p/1.txt")
        self.fake.make("p/1.txt")
        self.w.settle()
        got = self.w.equal()
        self.assertEqual((got["p/0.txt"], got["p/0.txt/x"], got["p/1.txt"]), (None, b"v priecinku", None))
        write(self.root / "nové", b"subor")
        self.there("nové/y", b"priecinok")
        self.w.settle()
        got = self.w.equal()
        self.assertEqual(got["nové/y"], b"priecinok")
        self.assertIn(b"subor", got.values())

    def test_case_only_rename(self):
        self.many(3)
        self.fake.calls.clear()
        os.rename(self.root / "p/0.txt", self.root / "p/0.TXT")
        self.fake.move("p", "P")
        self.w.settle()
        self.assertEqual(sorted(self.w.equal()), ["P", "P/0.TXT", "P/1.txt", "P/2.txt"])
        self.assertNotIn("put", self.fake.calls)

    def test_locked_written_and_readonly(self):
        self.many(8)
        self.there("p/0.txt", b"nove", T0 + 60)
        handle = locked(self.root / "p/0.txt")
        try:
            got = self.w.turn()
            self.assertEqual(got["problems"], [["p/0.txt", "busy"]])
        finally:
            sync.kernel32.CloseHandle(handle)
        with open(self.root / "p/1.txt", "ab") as f:    # niekto do neho práve píše
            f.write(b"polo")
            f.flush()
            os.utime(self.root / "p/1.txt", (T0 + 70, T0 + 70))
            self.w.turn()
            self.assertEqual(self.fake.user()["p/1.txt"], b"1")
        os.chmod(self.root / "p/2.txt", stat.S_IREAD)
        self.there("p/2.txt", b"nove aj tak", T0 + 60)
        self.w.settle()
        got = self.w.equal()
        self.assertEqual((got["p/0.txt"], got["p/1.txt"], got["p/2.txt"]), (b"nove", b"1polo", b"nove aj tak"))
        self.assertTrue(os.stat(self.root / "p/2.txt").st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)

    def test_links_and_names(self):
        out = self.tmp / "mimo"
        write(out / "tajné.txt", b"mimo")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "odkaz"), str(out)], check=True, capture_output=True)
        write("\\\\?\\" + str(self.root / "bodka."), b"b")
        write(self.root / "Thumbs.db", b"t")
        write(self.root / "~$dokument.docx", b"z")
        write(self.root / "ok.txt", b"ok")
        self.there("odkaz/x", b"x")
        got = self.w.turn()
        self.assertEqual(self.fake.user(), {"odkaz": None, "odkaz/x": b"x", "ok.txt": b"ok"})
        self.assertEqual(sorted(map(tuple, got["problems"])), [("bodka.", "badpath"), ("odkaz", "link")])
        self.assertEqual([p.name for p in out.iterdir()], ["tajné.txt"])
        os.rmdir(self.root / "odkaz")

    def test_link_in_deleted_folder(self):
        self.many(8)
        out = self.tmp / "mimo"
        write(out / "a.txt", b"mimo")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "p/odkaz"), str(out)], check=True, capture_output=True)
        write(self.root / "ostatné", b"o")
        self.w.turn()
        self.fake.drop("p")
        self.w.turn()
        if self.w.pair.plan:
            self.w.engine.confirm(self.w.id)
            self.w.turn()
        self.assertEqual(os.listdir(self.root / "p"), ["odkaz"])
        self.assertTrue((out / "a.txt").exists())
        self.assertNotIn("p", self.fake.user())
        os.rmdir(self.root / "p/odkaz")

    def test_long_paths(self):
        rel = "/".join(["veľmi dlhý priečinok " + "x" * 60] * 4) + "/súbor.txt"
        write(fast._long(str(self.root / rel)), b"dlhe")
        self.there("tam/" + rel, b"dlhe tam")
        self.w.settle()
        self.assertEqual(self.w.equal()["tam/" + rel], b"dlhe tam")

    def test_prune(self):
        self.many(8)
        engine = type(self.w.engine)
        for i in range(6):
            write(self.root / "p/0.txt", b"v%d" % i * 10, T0 + 100 + i)
            self.w.settle()
        (self.root / "p/1.txt").unlink()
        self.w.settle()
        self.assertEqual(len(self.fake.kept()), 7)
        engine.KEEP_BYTES = 50                          # posledné verzie 0.txt a 1.txt a čo sa ešte zmestí
        write(self.root / "p/2.txt", b"nove", T0 + 200)
        self.w.settle()
        self.assertEqual(self.fake.kept(), {b"v4" * 10, b"v3" * 10, b"1", b"2"})
        engine.KEEP_BYTES, engine.KEEP_DAYS = 1 << 30, -1       # všetko je pristaré
        write(self.root / "p/3.txt", b"nove", T0 + 200)
        self.w.settle()
        self.assertEqual(self.fake.kept(), {b"v4" * 10, b"1", b"2", b"3"}, "najnovšia verzia ostáva")

    def test_nothing_to_do_writes_nothing(self):
        self.many(8)
        state = self.w.home / "sync" / f"{self.w.id}.json"
        before = state.stat().st_mtime_ns
        self.fake.calls.clear()
        self.w.turn()
        self.assertEqual(self.fake.calls, ["list", "tree"])
        self.assertEqual(state.stat().st_mtime_ns, before)

    def test_refused_pairs(self):
        e, other = self.w.engine, self.tmp / "iný"
        (other / "vnútri").mkdir(parents=True)
        (self.root / "vnútri").mkdir()
        self.refused("unpaired", e.add, "cd" * 32, SHARE, str(other))
        self.refused("exists", e.add, Fake.FP, "Iné", str(self.root / "vnútri"))
        self.refused("exists", e.add, Fake.FP, "Iné", str(self.root).upper())
        self.refused("exists", e.add, Fake.FP, SHARE + "/pod", str(other))
        self.refused("denied", e.add, Fake.FP, "Iné", str(self.w.dir))
        self.refused("denied", e.add, Fake.FP, "Iné", str(self.w.home / "sync"))
        self.refused("notfound", e.add, Fake.FP, "Iné", str(self.tmp / "nie je"))
        for bad in ("", "a/../b", "Iné/.wfs-sync", "a\\b"):
            self.refused("badpath", e.add, Fake.FP, bad, str(other))
        new = e.add(Fake.FP, "Iné", str(other))
        self.w.boot()
        self.assertEqual({p["id"] for p in self.w.engine.list()}, {self.w.id, new})
        self.w.engine.remove(new)
        self.assertEqual(len(self.w.engine.list()), 1)


class Pairs(Base):
    """Dva skutočné uzly, motor beží vo vlastných vláknach."""
    CHAOS = 8, None                     # sekundy a semienka pre test_random

    def setUp(self):
        from test_fast import Peer, Proxy
        super().setUp()
        self.proxy = Proxy
        self.a, self.b = Peer(self.tmp, "Počítač"), Peer(self.tmp, "Notebook")
        self.addCleanup(self.a.node.stop)
        self.addCleanup(self.b.node.stop)
        a, b = self.a.node, self.b.node
        a.pair("127.0.0.1", b.port)
        until(lambda: all((n.pairing() or {}).get("state") == "compare" for n in (a, b)), what="porovnanie")
        a.answer(True)
        b.answer(True)
        until(lambda: a.paired() and b.paired() and not a.pairing() and not b.pairing(), what="prepojenie")
        self.route(b.port)
        self.root, self.far = self.tmp / "tu", self.b.disk["Všetko"]
        self.root.mkdir()
        self.events = []
        self.engine = self.make()
        self.addCleanup(lambda: self.engine.stop())

    def make(self):
        engine = SyncEngine(self.a.node, self.a.home, lambda: self.events.append(1))
        engine.TICK, engine.QUIET, engine.SETTLE, engine.REMOTE, engine.REMOTE_MAX, engine.RETRY = 0.1, 0.2, 1.0, 0.5, 1.0, 0.5
        return engine

    def route(self, port):
        node, fp = self.a.node, self.b.node.fp
        with node._lock:
            node._paired[fp].update(addr="127.0.0.1", port=port, seen=None)
            wire = node._controls.pop(fp, None)
        if wire:
            node._hang_up(wire)

    def begin(self, remote="Všetko"):
        self.engine.start()
        return self.engine.add(self.b.node.fp, remote, str(self.root))

    def same(self, wait=20):
        def check():
            try:
                x, y = disk(self.root), disk(self.far)
            except OSError:
                return False
            return x == y and self.engine.list()[0]["state"] == "idle"
        until(check, wait, f"zhoda: {self.engine.list()}")
        return disk(self.root)

    def test_both_ways(self):
        for i in range(30):
            write(self.root / f"tu/{i}.txt", b"t%d" % i, T0 + i)
            write(self.far / f"tam/{i}.txt", b"f%d" % i, T0 + i)
        write(self.root / "veľký.bin", os.urandom(6 << 20))
        (self.far / "prázdny").mkdir()
        self.begin()
        until(lambda: len(disk(self.root)) == 64, what="prvé kolo")
        self.same()
        for f in ("tu/1.txt", "tam/1.txt", "veľký.bin"):
            self.assertEqual(os.stat(self.root / f).st_mtime_ns, os.stat(self.far / f).st_mtime_ns)
        began = time.monotonic()
        write(self.root / "tu/0.txt", b"uprava tu", T0 + 900)
        until(lambda: (self.far / "tu/0.txt").read_bytes() == b"uprava tu", what="zmena odtiaľto")
        here = time.monotonic() - began
        write(self.far / "tam/0.txt", b"uprava tam", T0 + 901)
        until(lambda: (self.root / "tam/0.txt").read_bytes() == b"uprava tam", what="zmena odtiaľ")
        (self.root / "tu/2.txt").unlink()
        shutil.rmtree(self.far / "prázdny")
        os.rename(self.root / "tu/3.txt", self.root / "tu/3.TXT")
        until(lambda: not (self.far / "tu/2.txt").exists() and not (self.root / "prázdny").exists(), what="zmazanie")
        until(lambda: "3.TXT" in os.listdir(self.far / "tu"), what="veľkosť písmen")
        self.same()
        self.assertEqual(kept(self.far, ".wfs-sync"), {b"t0", b"t2"})
        self.assertEqual(kept(self.root, ".wfs-sync.part"), {b"f0"})
        self.assertFalse([d for d in self.a.kinds("transfer_done")], "synchronizácia nesmie hlásiť prenosy")
        self.assertFalse(self.a.node.transfers())
        print(f"zmena tu bola tam za {here:.1f} s", end=" ")

    def test_hidden_from_others(self):
        """Miestne verzie nevidí ani zariadenie, ktorému je tento priečinok zdieľaný."""
        write(self.root / "a", b"1")
        for i in range(8):
            write(self.root / f"{i}", b"x")
        self.begin()
        self.same()
        write(self.far / "a", b"22", T0 + 5)
        until(lambda: (self.root / "a").read_bytes() == b"22")
        self.assertTrue(kept(self.root, ".wfs-sync.part"))
        self.a.node.set_shares([SimpleNamespace(path=str(self.root), name="S", mode="full", enabled=True)])
        with self.b.node._lock:
            self.b.node._paired[self.a.node.fp].update(addr="127.0.0.1", port=self.a.node.port)
        self.assertEqual(len(self.b.node.list(self.a.node.fp, "S")), 9)

    def test_broken_connection(self):
        """Spojenie padá uprostred súborov aj medzi nimi, program sa medzitým reštartuje."""
        for i in range(20):
            write(self.root / f"{i}.bin", os.urandom(300_000), T0 + i)
            write(self.far / f"f{i}.bin", os.urandom(300_000), T0 + i)
        self.begin()
        for n, cut in enumerate((40_000, 900_000, 2_500_000, 5_000_000)):
            proxy = self.proxy(self.b.node.port, cut=cut, up=bool(n % 2))
            self.addCleanup(proxy.close)
            self.route(proxy.addr)
            time.sleep(0.7)
            if n == 2:
                self.engine.stop()
                self.engine = self.make()
                self.engine.start()
        self.assertEqual(len(self.same(40)), 40)
        self.assertFalse([p for p in self.far.glob(".wfs-sync/*/in/*") if p.is_file()])

    def test_offline_and_back(self):
        write(self.root / "a", b"1")
        id = self.begin()
        self.same()
        port = self.b.node.port
        self.b.node.stop()
        write(self.root / "b", b"2")
        until(lambda: self.engine.list()[0]["state"] == "offline", 30, "offline")
        self.b.start(port)
        self.route(self.b.node.port)
        self.engine.sync_now(id)
        until(lambda: (self.far / "b").exists(), 20, "po návrate")

    def test_pause_and_stop(self):
        write(self.root / "a", b"1")
        id = self.begin()
        self.same()
        self.engine.pause(id, True)
        time.sleep(0.5)
        write(self.root / "b", b"2")
        write(self.root / "veľký", b"x" * (300 << 20))
        time.sleep(1.5)
        self.assertEqual(self.engine.list()[0]["state"], "paused")
        self.assertFalse((self.far / "b").exists())
        self.engine.pause(id, False)
        until(lambda: any(p.stat().st_size > 1 << 20 for p in self.far.glob(".wfs-sync/*/in/.wfs-*")), what="začatý prenos")
        began = time.monotonic()
        self.engine.stop()
        took = time.monotonic() - began
        self.assertLess(took, 1.6)
        self.assertFalse((self.far / "veľký").exists())
        self.engine = self.make()
        self.engine.start()
        self.same(40)
        print(f"stop {took:.2f} s", end=" ")

    def test_random(self):
        """Náhodné zmeny a prerušenia aj proti skutočnému serveru a dvom skutočným priečinkom."""
        chaos(*self.CHAOS, (self.a.node, self.b.node.fp, "Všetko", self.far))

    def test_modes(self):
        id = self.begin("Čítanie")
        until(lambda: self.engine.list()[0]["code"] == "denied", what="odmietnuté")
        self.engine.remove(id)
        self.begin("Nie je")
        until(lambda: self.engine.list()[0]["code"] == "remote_missing", what="chýba")

    def test_unreadable_there(self):
        """Priečinok, ktorý sa tam nedá prečítať, vyzerá v strome prázdny. Nesmie sa kvôli tomu mazať tu."""
        for i in range(20):
            write(self.far / f"{i}", b"x")
        write(self.far / "p/a", b"1")
        self.begin()
        self.same()
        real = os.scandir

        def scandir(path="."):
            if str(path).endswith("Všetko\\p") or str(path).endswith("full\\p"):
                raise PermissionError(13, "odopreté")
            return real(path)
        with unittest.mock.patch("fast.os.scandir", scandir):
            time.sleep(3)
            self.assertEqual((self.root / "p/a").read_bytes(), b"1")
        self.same()


class Random(unittest.TestCase):
    def test_random(self):
        chaos(SECONDS)


def big(n=50_000):
    """Koľko stojí veľký priečinok cez skutočné uzly."""
    case = Pairs()
    case.setUp()
    try:
        for i in range(n):
            for top in (case.root, case.far) if i >= 2000 else (case.root,):      # prvých 2000 treba poslať
                folder = top / f"{i // 1000}" / f"{i // 100 % 10}"
                if i % 100 == 0:
                    folder.mkdir(parents=True)
                write(folder / f"súbor {i}.txt", b"%d" % i)
        engine = SyncEngine(case.a.node, case.a.home)
        id = engine.add(case.b.node.fp, "Všetko", str(case.root))
        p = engine.pairs[id]
        for what in ("prvé kolo", "kontrola bez zmien", "ďalšia kontrola"):
            began, cpu = time.monotonic(), time.process_time()
            engine._turn(p)
            got = engine.list()[0]
            print(f"{what}: {time.monotonic() - began:.1f} s, procesor {time.process_time() - cpu:.1f} s (obe strany), {got['state']} {got['counts']}",
                  flush=True)
        began = time.monotonic()
        engine._moved(p)
        print(f"zoznam len tu: {time.monotonic() - began:.2f} s")
        engine.start()
        time.sleep(10)
        cpu = time.process_time()
        time.sleep(60)
        print(f"minúta v pokoji: procesor {time.process_time() - cpu:.2f} s (obe strany)")
        began = time.monotonic()
        write(case.root / "0/0/súbor 0.txt", b"nove", T0 + 9)
        until(lambda: (case.far / "0/0/súbor 0.txt").read_bytes() == b"nove", 60)
        print(f"jedna zmena je tam za {time.monotonic() - began:.1f} s")
        engine.pause(id, True)
        time.sleep(3)
        cpu = time.process_time()
        time.sleep(10)
        print(f"10 s pozastavené: procesor {time.process_time() - cpu:.2f} s")
        engine.stop()
    finally:
        case.doCleanups()


if __name__ == "__main__":
    os.environ.setdefault("WFS_TEST_DIR", tempfile.gettempdir())
    seconds, seeds = 0.0, None
    if "--seed" in sys.argv:
        seeds = [int(sys.argv[sys.argv.index("--seed") + 1])]
    elif "--random" in sys.argv:
        seconds = float(sys.argv[sys.argv.index("--random") + 1])
    if "--big" in sys.argv:
        big()
    elif "--real" in sys.argv:
        Pairs.CHAOS = seconds, seeds
        unittest.main(argv=[sys.argv[0], "Pairs.test_random"])
    elif seconds or seeds:
        chaos(seconds, seeds)
    else:
        unittest.main(verbosity=2)
