"""Obojsmerná synchronizácia priečinka s priečinkom, ktorý iné zariadenie zdieľa s právom „full“.

Beží len na jednej strane a druhej stačí obyčajný protokol. Prvé pravidlo je, že sa nesmie stratiť nič:

- Porovnávajú sa tri stavy: posledná zhoda (uložená v `home`), stav tu a stav tam. Bez zhody sa len zlučuje.
- Nič sa nemaže ani neprepisuje. Starý obsah sa premenovaním presunie medzi verzie na tej istej strane a nový
  sa premenuje z odkladiska na jeho miesto. Premenovanie nikdy nič neprepíše, preto ani zmena, ktorá prišla
  v poslednej chvíli, nezmizne. Medzi dvoma premenovaniami súbor na okamih chýba; keby program skončil práve
  vtedy, ďalšie kolo ho doplní, lebo úprava má prednosť pred zmazaním.
- Po každom kole s prácou sa obe strany prečítajú znova a skončí sa, až keď už nie je čo robiť.

Tu sú verzie v „.wfs-sync.part“ v synchronizovanom priečinku: je to ten istý disk a také meno protokol
zakazuje, takže ho nikomu neukáže ani staršia verzia programu. Tam sú v „.wfs-sync“, lebo zakázané meno by sa
cez protokol nedalo použiť.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import ntpath
import os
import re
import secrets
import stat
import threading
import time
from collections import Counter, namedtuple
from ctypes import wintypes
from pathlib import Path

import fast
from fast import Closed, FastError
from lang import tr

log = logging.getLogger("wifishare")

META = ".wfs-sync"                              # na druhom zariadení; tu má navyše „.part“
SEC = 10 ** 9
NET = {"offline", "timeout", "unpaired", "mismatch"}        # po týchto sa nevie, čo sa stalo; kolo končí
SKIP = {"thumbs.db", "$recycle.bin", "system volume information"}   # Windows si ich robí sám pre seba
PART = re.compile(r"\.wfs-.*\.part", re.I | re.S)

# mtime je tu v nanosekundách a tam v celých sekundách, preto si zhoda pamätá čas každej strany zvlášť.
Entry = namedtuple("Entry", "rel dir size mtime")
Known = namedtuple("Known", "rel dir ls lm rs rm")


class Abort(Exception):
    """Kolo sa nedá dokončiť, `code` je dôvod."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Waiting(Exception):
    """Plán čaká na potvrdenie."""


# --------------------------------------------------------------------------- cesty
def key(rel: str) -> str:
    """Kľúč cesty: Windows nerozlišuje veľkosť písmen a mení ju znak po znaku, na rozdiel od casefold()."""
    return os.path.normcase(rel)


def above(k: str):
    """Kľúče priečinkov nad `k`, od najbližšieho."""
    while (i := k.rfind("\\")) > 0:
        k = k[:i]
        yield k


def parent(rel: str) -> str:
    return rel.rpartition("/")[0]


def base_name(rel: str) -> str:
    return rel.rpartition("/")[2]


def join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def plain(path: str) -> str:
    """Cesta tak, ako ju pozná používateľ."""
    return "\\\\" + path[8:] if path.startswith("\\\\?\\UNC\\") else path.removeprefix("\\\\?\\")


def alike(a: Entry | None, b: Entry | None) -> bool:
    """Je to na tej istej strane stále to isté?"""
    if not a or not b:
        return a is b
    return a.dir and b.dir or not a.dir and not b.dir and (a.size, a.mtime) == (b.size, b.mtime)


def unchanged(e: Entry, b: Known | None, side: int) -> bool:
    return bool(b) and not b.dir and not e.dir and (e.size, e.mtime) == (b[2 + 2 * side], b[3 + 2 * side])


def seconds(e: Entry, side: int) -> int:
    return e.mtime if side else e.mtime // SEC


# --------------------------------------------------------------------------- Windows
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
kernel32.FindFirstChangeNotificationW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD]
kernel32.FindFirstChangeNotificationW.restype = wintypes.HANDLE
kernel32.FindNextChangeNotification.argtypes = [wintypes.HANDLE]
kernel32.FindCloseChangeNotification.argtypes = [wintypes.HANDLE]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.FindFirstFileExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                      wintypes.DWORD]
kernel32.FindFirstFileExW.restype = wintypes.HANDLE
kernel32.FindNextFileW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel32.FindClose.argtypes = [wintypes.HANDLE]
INVALID = wintypes.HANDLE(-1).value


def listing(folder: str) -> list[tuple[str, int, bool, int, int]]:
    """(meno, vlastnosti, je odkaz, veľkosť, čas v ns) pre všetko v priečinku. Robí to isté čo os.scandir(),
    ale bez krátkych mien 8.3 a po väčších kusoch, čo je pri tisícoch súborov asi pätnásťkrát rýchlejšie.
    Neúplný zoznam by vyzeral ako zmazané súbory, preto je každá chyba uprostred výnimka."""
    d = wintypes.WIN32_FIND_DATAW()
    ref, out = ctypes.byref(d), []
    handle = kernel32.FindFirstFileExW(folder.rstrip("\\") + "\\*", 1, ref, 0, None, 2)
    if handle in (None, INVALID):
        if ctypes.get_last_error() == 2:        # prázdny koreň disku
            return out
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        while True:
            name, attrs, when = d.cFileName, d.dwFileAttributes, d.ftLastWriteTime
            if name not in (".", ".."):
                link = bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT and d.dwReserved0 & 0x20000000)
                out.append((name, attrs, link, d.nFileSizeHigh << 32 | d.nFileSizeLow,
                            ((when.dwHighDateTime << 32 | when.dwLowDateTime) - 116444736 * 10 ** 9) * 100))
            if not kernel32.FindNextFileW(handle, ref):
                if ctypes.get_last_error() != 18:
                    raise ctypes.WinError(ctypes.get_last_error())
                return out
    finally:
        kernel32.FindClose(handle)


def check_idle(path: str) -> None:
    """Vyhodí „busy“, ak má niekto súbor otvorený na zápis: jeho obsah ešte nemusí byť celý."""
    handle = kernel32.CreateFileW(path, 0x80000000, 1 | 4, None, 3, 0x200000, None)     # čítanie, bez zápisu iných
    if handle in (None, INVALID):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32.CloseHandle(handle)


def error_code(e: OSError) -> str:
    return "busy" if getattr(e, "winerror", None) in (32, 33) else fast.error_code(e)


class Watch:
    """Povie, že sa v priečinku niečo zmenilo. Na pevnom disku to hlási Windows, takže to nestojí nič.
    Otvorený priečinok by však bránil vysunutiu USB kľúča, preto sa inde občas prečíta zoznam."""

    def __init__(self, path: str):
        self.handle = None
        drive = ntpath.splitdrive(path.removeprefix("\\\\?\\"))[0]
        if kernel32.GetDriveTypeW(drive + "\\") == 3:
            handle = kernel32.FindFirstChangeNotificationW(path, True, 0x1 | 0x2 | 0x8 | 0x10)
            self.handle = None if handle in (None, INVALID) else handle

    def changed(self) -> bool:
        if self.handle is None or kernel32.WaitForSingleObject(self.handle, 0) != 0:
            return False
        if not kernel32.FindNextChangeNotification(self.handle):
            self.close()
        return True

    def close(self) -> None:
        if self.handle is not None:
            kernel32.FindCloseChangeNotification(self.handle)
            self.handle = None


# --------------------------------------------------------------------------- spojenie s uzlom
class _Job(fast.Transfer):
    """Prenos s vlastným zoznamom súborov. Nie je v node.transfers() ani nehlási koniec, aby pri každej
    zosynchronizovanej drobnosti nezahral zvuk. Končí spolu so synchronizáciou."""

    def __init__(self, fp: str, direction: str, base: str, alive):
        super().__init__(fp, direction, ([], base))
        self.alive = alive

    def active(self, run: int) -> bool:
        return self.alive() and super().active(run)


class Link:
    """Všetko, čo synchronizácia od FastNode potrebuje. Testy ho nahrádzajú zariadením v pamäti."""

    def __init__(self, node):
        self.node = node
        self.jobs: set[_Job] = set()

    def device(self, fp: str) -> dict | None:
        return next((d for d in self.node.paired() if d["fp"] == fp), None)

    @staticmethod
    def _ask(fn, *args):
        try:
            return fn(*args)
        except FastError as e:
            if e.code in NET:
                raise Abort(e.code) from None
            raise

    def list(self, fp: str, path: str) -> list[dict]:
        return self._ask(self.node.list, fp, path)

    def mkdir(self, fp: str, path: str) -> None:
        self._ask(self.node.mkdir, fp, path)

    def delete(self, fp: str, path: str) -> None:
        self._ask(self.node.delete, fp, path)

    def rename(self, fp: str, path: str, to: str) -> None:
        self._ask(self.node.rename, fp, path, to)

    def tree(self, fp: str, path: str, alive) -> tuple[list[dict], list]:
        """Celý strom a mená, ktoré sa vo Windows použiť nedajú."""
        wire, bad = self._ask(self.node._open, fp), []
        try:
            wire.send({"op": "tree", "path": path})
            return self.node._read_items(wire, tree=True, alive=alive, bad=bad), bad
        except Closed as e:
            raise Abort("toomany" if "priveľa" in str(e) else "offline") from None
        finally:
            self.node._hang_up(wire)

    def get(self, fp: str, files: list[tuple], alive) -> list:
        """[(cesta tam, súbor tu, veľkosť, čas)] -> pre každý (veľkosť, čas) alebo kód chyby."""
        return self._move(_Job(fp, "down", "", alive), files)

    def put(self, fp: str, base: str, files: list[tuple], alive) -> list:
        """To isté opačným smerom; všetky cesty tam ležia v `base`."""
        return self._move(_Job(fp, "up", base, alive), files)

    def _move(self, t: _Job, files: list[tuple]) -> list:
        node = self.node
        t.items = [fast.Item(*f) for f in files]
        t.bytes = sum(i.size for i in t.items)
        jobs, slots = node._jobs(t), node._slot(t.fp)
        self.jobs.add(t)
        try:
            helper = threading.Thread(target=node._work, args=(t, 0, jobs, slots, 1), daemon=True, name="sync-1")
            if len(jobs) > 1:
                helper.start()
            node._work(t, 0, jobs, slots, 0)
            if helper.ident:
                helper.join()
        finally:
            self.jobs.discard(t)
        if not t.alive():
            raise Abort("stopped")
        code = t.problems[0][1] if t.problems else "io"
        if code in NET:
            raise Abort(code)
        out = []
        for i, f in zip(t.items, files):
            done = i.state in ("done", "skipped") and i.local == f[1]       # iné meno: cieľ už bol obsadený
            out.append((i.size, i.mtime) if done else i.code or ("exists" if i.local != f[1] else code))
        return out

    def abort(self) -> None:
        for t in list(self.jobs):
            t.abort()


# --------------------------------------------------------------------------- strany
class Side:
    """Jedna strana synchronizácie. Cesty sú vždy relatívne, s „/“."""
    n: int
    meta: str

    def __init__(self):
        self.map: dict[str, Entry] = {}
        self.hold: dict[str, str] = {}          # kľúč -> prečo sa ho ani ničoho pod ním nemožno dotknúť
        self.anchors: set[str] = set()          # čo sa neprenáša, no priečinok nad tým sa kvôli tomu nesmie zmazať
        self.problems: list[tuple[str, str]] = []
        self.made: set[str] = set()

    def _start(self) -> None:
        self.map, self.hold, self.anchors, self.problems = {}, {}, set(), []

    def _add(self, rel: str, e: Entry) -> None:
        k = key(rel)
        if k in self.map:                       # A.txt a a.txt vedľa seba: tu by to bol jeden súbor
            self.hold[k] = "exists"
            self.problems.append((rel, "exists"))
        self.map[k] = e

    def _refuse(self, rel: str, code: str, hold: bool = True) -> None:
        self.anchors.add(key(rel))
        self.problems.append((rel, code))
        if hold:
            self.hold[key(rel)] = code

    def ready(self) -> None:
        self.made = {k for k, e in self.map.items() if e.dir}

    def spell(self, rel: str) -> str:
        """Cesta tak, ako sú jej priečinky napísané na tejto strane."""
        folder = parent(rel)
        if not folder:
            return rel
        e = self.map.get(key(folder))
        return join(e.rel if e else self.spell(folder), base_name(rel))

    def ensure(self, folder: str) -> None:
        parts = folder.split("/") if folder else []
        for i in range(1, len(parts) + 1):
            rel = "/".join(parts[:i])
            if key(rel) in self.made:
                continue
            try:
                self.mkdir(rel)
            except FastError as e:
                if e.code != "exists":
                    raise
            self.made.add(key(rel))

    def now(self, k: str, rel: str) -> Entry | None:
        """Čo je na tomto mieste práve teraz. Ak podľa zoznamu chýba celý priečinok, pýta sa naň: súbory
        v ňom by chýbali aj vtedy, keď sa priečinok len nedá prečítať."""
        while "/" in rel and key(parent(rel)) not in self.map:
            rel = parent(rel)
        return self.look(rel)

    def forget(self) -> None:
        """Zabudne, čo si odpamätal; ďalšie look() sa pozrie znova."""


class Local(Side):
    n, meta_root = 0, META + ".part"

    def __init__(self, root: str, ident: str, depth: int):
        super().__init__()
        self.root, self.depth = root.rstrip("\\"), depth
        self.meta = f"{self.meta_root}/{ident}"
        self.solid: set[str] = set()

    def full(self, rel: str) -> str:
        return self.root + "\\" + rel.replace("/", "\\")

    def _check(self, rel: str) -> str:
        """Cesta na disku, ak nevedie cez odkaz."""
        parts = rel.split("/")
        for i in range(1, len(parts)):
            folder = "/".join(parts[:i])
            if folder in self.solid:
                continue
            try:
                if fast._is_link(os.lstat(self.full(folder))):
                    raise FastError("link")
            except OSError:
                break
            self.solid.add(folder)
        return self.full(rel)

    def forget(self) -> None:
        self.solid.clear()

    def scan(self, base: dict[str, Known], alive) -> None:
        self._start()
        self._walk("", self._add, base, alive)

    def _walk(self, top: str, add, base: dict, alive) -> None:
        stack = [top]
        while stack:
            folder = stack.pop()
            if not alive():
                raise Abort("stopped")
            try:
                entries = listing(self.full(folder) if folder else self.root)
            except OSError as e:
                if folder == top:
                    raise Abort("local_missing") from None
                self._refuse(folder, error_code(e))
                continue
            start = f"{folder}/" if folder else ""
            for name, attrs, link, size, mtime in entries:
                rel = start + name
                b = base.get(key(rel))
                if (not b or b.rel != rel) and not self._wanted(name, rel, attrs):      # známe mená už raz prešli
                    continue
                if link:
                    self._refuse(rel, "link")
                    continue
                if attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
                    add(rel, Entry(rel, True, 0, 0))
                    stack.append(rel)
                    continue
                entry = Entry(rel, False, size, mtime)
                if not unchanged(entry, b, 0):
                    # Zoznam vo Windows býva pozadu, kým je súbor otvorený alebo má viac mien.
                    try:
                        st = os.lstat(self.full(rel))
                    except OSError as x:
                        self._refuse(rel, error_code(x))
                        continue
                    entry = Entry(rel, False, st.st_size, st.st_mtime_ns)
                add(rel, entry)

    def _wanted(self, name: str, rel: str, attrs: int) -> bool:
        low = name.lower()
        part = PART.fullmatch(name)
        if low in SKIP or part or low == META or low.startswith("~$"):
            if low == META or low.startswith("~$") or part and attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
                self.anchors.add(key(rel))
            return False
        if not fast.good_part(name) or rel.count("/") >= self.depth:
            self._refuse(rel, "badpath")
            return False
        return True

    def below(self, top: str, alive) -> dict[str, Entry]:
        out, saved = {}, (self.anchors, self.problems, self.hold)
        self.anchors, self.problems, self.hold = set(), [], {}
        try:
            self._walk(top, lambda rel, e: out.__setitem__(rel[len(top) + 1:], e), {}, alive)
        except Abort as e:
            if e.code != "local_missing":
                raise
        finally:
            self.anchors, self.problems, self.hold = saved
        return out

    def look(self, rel: str) -> Entry | None:
        full = self._check(rel)
        try:
            st = os.lstat(full)
        except (FileNotFoundError, NotADirectoryError):
            if not os.path.isdir(self.root + "\\"):
                raise Abort("local_missing") from None
            return None
        except OSError as e:
            raise FastError(error_code(e)) from None
        if fast._is_link(st):
            raise FastError("link")
        return Entry(rel, True, 0, 0) if stat.S_ISDIR(st.st_mode) else Entry(rel, False, st.st_size, st.st_mtime_ns)

    def rename(self, a: str, b: str) -> None:
        a, b = self._check(a), self._check(b)
        for wait in (0.05, 0.1, 0.2, None):
            try:
                os.rename(a, b)                 # vo Windows nikdy neprepíše
                return
            except OSError as e:                # nový súbor si na chvíľu otvára antivírus
                if wait is None or not isinstance(e, PermissionError) or os.path.lexists(b) and key(a) != key(b):
                    raise FastError("exists" if os.path.lexists(b) and key(a) != key(b) else error_code(e)) from None
                time.sleep(wait)

    def mkdir(self, rel: str) -> None:
        try:
            os.mkdir(self._check(rel))
        except OSError as e:
            raise FastError(error_code(e)) from None

    def delete(self, rel: str) -> None:
        """Len pre odkladisko a staré verzie."""
        full = self._check(rel)
        try:
            os.chmod(full, stat.S_IWRITE)
            os.unlink(full)
        except OSError as e:
            raise FastError(error_code(e)) from None

    def check_idle(self, rel: str) -> None:
        try:
            check_idle(self._check(rel))
        except OSError as e:
            raise FastError(error_code(e)) from None

    def carry(self, old: str, new: str) -> None:
        """„Len na čítanie“ patrí súboru, nie obsahu, takže ho má aj nová verzia."""
        try:
            if os.lstat(self.full(old)).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
                os.chmod(self.full(new), stat.S_IREAD)
        except OSError:
            pass

    # -- značka: je to stále ten istý priečinok a v tom istom čase?
    def mark(self, gen: int) -> None:
        path = self.full(f"{self.meta}/zhoda")
        with open(path + ".tmp", "w", encoding="ascii") as f:
            f.write(str(gen))
        os.replace(path + ".tmp", path)

    def marked(self) -> int | None:
        try:
            with open(self.full(f"{self.meta}/zhoda"), encoding="ascii") as f:
                return int(f.read(20))
        except (OSError, ValueError):
            return None

    def prepare(self) -> None:
        self.ensure(f"{self.meta}/in")
        kernel32.SetFileAttributesW(self.full(self.meta_root), 0x2 | 0x2000)       # skrytý a mimo vyhľadávania


class Remote(Side):
    n, meta_root = 1, META

    def __init__(self, link: Link, fp: str, root: str, ident: str):
        super().__init__()
        self.link, self.fp, self.root = link, fp, root
        self.ident, self.meta = ident, f"{META}/{ident}"
        self.own: dict[str, Entry] | None = None            # naše odkladisko a verzie, None = chýba
        self.strange: list[str] = []
        self.lists: dict[str, dict[str, Entry]] = {}
        self.loose = False

    def full(self, rel: str) -> str:
        return f"{self.root}/{rel}" if rel else self.root

    def check(self) -> None:
        """Priečinok musí existovať a dať sa meniť."""
        name = self.root.partition("/")[0]
        share = next((s for s in self.link.list(self.fp, "") if s["name"] == name), None)
        if not share:
            raise Abort("remote_missing")
        if share.get("mode") != "full":
            raise Abort("denied")
        if "/" in self.root:
            try:
                self.link.list(self.fp, self.root)
            except FastError as e:
                raise Abort("remote_missing" if e.code == "notfound" else e.code) from None
        self.loose = (self.link.device(self.fp) or {}).get("kind") == "android"

    def scan(self, base: dict[str, Known], alive) -> None:
        self._start()
        self.own = None
        try:
            items, bad = self.link.tree(self.fp, self.root, alive)
        except FastError as e:
            raise Abort("remote_missing" if e.code == "notfound" else e.code) from None
        for i in items:
            rel = i["name"]
            e = Entry(rel, True, 0, 0) if i["dir"] else Entry(rel, False, i["size"], i["mtime"])
            b = base.get(key(rel))
            if b and b.rel == rel:
                self._add(rel, e)
                continue
            parts = rel.split("/")
            if parts[0].lower() == META:
                if len(parts) > 1 and parts[1] == self.ident:
                    self.own = self.own or {}
                    self.own["/".join(parts[2:])] = e
                continue
            low = [p.lower() for p in parts]
            if META in low or any(p in SKIP or p.startswith("~$") for p in low):
                if low[-1] not in SKIP:
                    self.anchors.add(key(rel))
                continue
            self._add(rel, e)
        self.strange = [b for b in bad if isinstance(b, str)]
        for b in self.strange:
            if not b.lower().startswith(META + "/"):
                self._refuse(b.replace("\\", "_"), "badpath", hold=False)

    def below(self, top: str, alive) -> dict[str, Entry]:
        try:
            items, _ = self.link.tree(self.fp, self.full(top), alive)
        except FastError as e:
            if e.code != "notfound":
                raise
            return {}
        return {i["name"]: Entry(join(top, i["name"]), i["dir"], i.get("size", 0), i.get("mtime", 0)) for i in items}

    def ready(self) -> None:
        super().ready()
        self.made |= {key(f"{self.meta}/{rel}".rstrip("/")) for rel, e in (self.own or {}).items() if e.dir}

    def forget(self) -> None:
        self.lists.clear()

    def look(self, rel: str) -> Entry | None:
        folder = parent(rel)
        if folder not in self.lists:
            self.lists[folder] = {key(i["name"]): Entry(join(folder, i["name"]), i["dir"], i.get("size", 0),
                                                        i.get("mtime", 0)) for i in self.link.list(self.fp, self.full(folder))}
        return self.lists[folder].get(key(base_name(rel)))

    def rename(self, a: str, b: str) -> None:
        self.link.rename(self.fp, self.full(a), self.full(b))

    def mkdir(self, rel: str) -> None:
        self.link.mkdir(self.fp, self.full(rel))

    def delete(self, rel: str) -> None:
        self.link.delete(self.fp, self.full(rel))

    def prepare(self) -> None:
        self.ensure(self.meta)


# --------------------------------------------------------------------------- plán
class Plan:
    """Čo treba urobiť. Strana je vždy tá, na ktorej sa niečo zmení."""

    def __init__(self):
        self.adopt: list[tuple] = []            # (k, l, r) je zhodné, len sa to zapíše
        self.gone: list[str] = []               # zmizlo na oboch stranách
        self.compare: list[tuple] = []          # (k, l, r) rovnako veľké s iným časom: rozhodne obsah
        self.clash: list[tuple] = []            # (k, strana) tento súbor ustúpi pod iné meno
        self.remove: list[tuple] = []           # (strana, k, položka, {kľúče pod ňou})
        self.mkdir: list[tuple] = []            # (k, strana, položka)
        self.copy: list[tuple] = []             # (k, strana, nová, stará alebo None)
        self.recase: list[tuple] = []           # (k, strana, meno)

    def __bool__(self) -> bool:
        return any((self.compare, self.clash, self.remove, self.mkdir, self.copy, self.recase))

    def keys(self):
        for ops, i in ((self.compare, 0), (self.clash, 0), (self.mkdir, 0), (self.copy, 0), (self.recase, 0)):
            for op in ops:
                yield op[i]
        for _, k, _, inner in self.remove:
            yield k
            yield from inner

    def risky(self, maps) -> dict[str, tuple[int, str, str]]:
        """Zmazania a nahradenia. V označení je aj veľkosť a čas, aby sa potvrdilo presne toto."""
        out = {}
        for s, k, e, inner in self.remove:
            for x in [e] + [maps[s][i] for i in inner]:
                if not x.dir:
                    out[f"delete|{s}|{x.rel}|{x.size}|{x.mtime}"] = (s, "delete", x.rel)
        for k, s, new, old in self.copy:
            if old:
                out[f"replace|{s}|{old.rel}|{old.size}|{old.mtime}|{new.size}|{new.mtime}"] = (s, "replace", old.rel)
        return out


def loser(l: Entry, r: Entry) -> int:
    """Pod pôvodným menom ostane novší súbor. Hodiny sa môžu líšiť, preto ostávajú oba."""
    return 1 if seconds(l, 0) >= r.mtime else 0


def make_plan(maps, base: dict[str, Known], hold: dict[str, str], anchors) -> Plan:
    out, (L, R) = Plan(), maps
    kill: tuple[set, set] = (set(), set())
    fold: tuple[dict, dict] = ({}, {})          # priečinky na zmazanie; hodnota: na druhej strane je súbor
    held = set()

    def names(k, l, r, b):
        x, y = base_name(l.rel), base_name(r.rel)
        if x != y:
            here = b and base_name(b.rel) == x                  # premenovali to tam
            out.recase.append((k, 0, y) if here else (k, 1, x))

    for k in sorted(L.keys() | R.keys() | base.keys()):
        l, r, b = L.get(k), R.get(k), base.get(k)
        if l and r and b and (l.rel == r.rel == b.rel) and (
                l.dir and r.dir and b.dir or unchanged(l, b, 0) and unchanged(r, b, 1)):
            continue
        if hold and (k in hold or any(a in hold for a in above(k))):
            held.add(k)
            continue
        if not l and not r:
            out.gone.append(k)
        elif l and r and l.dir and r.dir:
            if not b or not b.dir:
                out.adopt.append((k, l, r))
            names(k, l, r, b)
        elif l and r and (l.dir or r.dir):
            f = 1 if l.dir else 0               # strana, kde je súbor
            if unchanged(maps[f][k], b, f):     # tam súbor zmazali a na jeho mieste je priečinok
                kill[f].add(k)
            elif b and b.dir:                   # tu priečinok nahradil súbor
                fold[1 - f][k] = True
            else:
                out.clash.append((k, f))
        elif l and r:
            here, there = unchanged(l, b, 0), unchanged(r, b, 1)
            if here and there:
                if base_name(l.rel) == base_name(r.rel) and b.rel != l.rel:
                    out.adopt.append((k, l, r))                 # zmenilo sa len meno niektorého priečinka
                names(k, l, r, b)
            elif there:
                out.copy.append((k, 1, l, r))
            elif here:
                out.copy.append((k, 0, r, l))
            elif l.size == r.size and seconds(l, 0) == r.mtime:
                out.adopt.append((k, l, r))
                names(k, l, r, b)
            elif l.size == r.size:
                out.compare.append((k, l, r))
            else:
                out.clash.append((k, loser(l, r)))
        else:
            s, e = (0, l) if l else (1, r)
            if e.dir:
                if b and b.dir:
                    fold[s][k] = False
                else:
                    out.mkdir.append((k, 1 - s, e))
            elif unchanged(e, b, s):
                kill[s].add(k)
            else:
                out.copy.append((k, 1 - s, e, None))            # nový, alebo upravený a tam zmazaný

    for s in (0, 1):
        gone: set[str] = set()
        if fold[s]:
            live, stuck = set(), set()          # nad niečím, čo ostáva; nad niečím, čoho sa nemožno dotknúť

            def climb(k, into):
                for a in above(k):
                    if a in into:
                        break
                    into.add(a)
            for k in maps[s]:
                if k in held:
                    climb(k, stuck)
                elif k not in kill[s] and k not in fold[s]:
                    climb(k, live)
            for k in list(hold) + list(anchors[s]):
                climb(k, stuck)
            for k in sorted(fold[s], key=lambda k: -k.count("\\")):
                if k in live:
                    climb(k, live)
                    out.clash.append((k, 1 - s)) if fold[s][k] else out.mkdir.append((k, 1 - s, maps[s][k]))
                elif k in stuck:
                    climb(k, stuck)
                else:
                    gone.add(k)
        tops: dict[str, set] = {}
        for k in sorted(gone | kill[s]):
            top = k
            for a in above(k):
                if a not in gone:
                    break
                top = a
            tops.setdefault(top, set())
            if top != k:
                tops[top].add(k)
        out.remove += [(s, k, maps[s][k], inner) for k, inner in tops.items()]
    out.mkdir.sort(key=lambda op: op[0].count("\\"))
    return out


# --------------------------------------------------------------------------- jedno kolo
class Run:
    """Dovedie obe strany do zhody, alebo skončí výnimkou. Kedykoľvek sa preruší, ďalšie kolo začne tým, čo
    naozaj nájde na oboch stranách."""

    def __init__(self, engine: "SyncEngine", p: "Pair"):
        self.e, self.p, self.link = engine, p, engine.link
        self.alive = lambda: not engine._over(p) and not p.paused
        depth = 64 - 4 - p.remote.count("/") - 1                # .wfs-sync / pár / versions / čas
        self.local, self.remote = Local(p.local, p.id, depth), Remote(self.link, p.fp, p.remote, p.id)
        self.sides = (self.local, self.remote)
        self.skip: dict[str, str] = {}          # čo sa v tomto kole nepodarilo
        self.failed: list[tuple[str, str]] = []
        self.keep: set[str] = set()             # odkladisko, ktoré sa ešte zíde
        self.unseen: tuple[set, set] = (set(), set())       # priečinky verzií, ktoré treba ešte prezrieť
        self.stats: Counter = Counter()
        self.spent = 0
        self.again = False                      # niečo sa práve mení, treba sa čoskoro vrátiť
        self.saved = time.monotonic()

    def _alive(self) -> None:
        if not self.alive():
            raise Abort("stopped")

    def go(self) -> bool:
        """Vráti, či bolo treba niečo robiť."""
        p, waits, worked = self.p, 0, False
        if not os.path.isdir(p.local):
            raise Abort("local_missing")
        self.remote.check()
        self._recover()
        passes = 0
        while passes < self.e.PASSES:
            self._scan()
            base, why = self._base()
            hold = self.local.hold | self.remote.hold | self.skip
            maps, anchors = (self.local.map, self.remote.map), (self.local.anchors, self.remote.anchors)
            plan = make_plan(maps, base, hold, anchors)
            hot = self._unsettled(plan)
            if hot and waits < self.e.WAITS:
                waits += 1
                p.quit.wait(self.e.SETTLE)
                self._alive()
                continue
            if hot:                             # niekto do toho stále píše; ostatné nech nečaká
                self.again = True
                plan = make_plan(maps, base, hold | dict.fromkeys(hot, "changed"), anchors)
            if plan:
                self._guard(plan, why, base)
            p.base = base
            for side in self.sides:
                side.ready()
            if not p.gen or why or self.local.marked() is None or self.remote.own is None:
                self._mark()
            self._adopt(plan)
            passes += 1
            if not plan:
                break
            p.listed = None
            did = self._execute(plan)
            p.pending, p.dirty = ({}, {}), True
            if not did:
                break
            worked = True
        else:
            self.again = True                   # mení sa rýchlejšie, než sa to stíha
        self._finish()
        return worked

    # -- stav
    def _recover(self) -> None:
        """Kolo skončilo skôr, než si pozrelo, čo presunulo medzi verzie. Čakať sa tam malo to, čo je v zhode.
        Zo zhody to potom zmizne: chýba to preto, že sme to presunuli my, nie že by to používateľ zmazal."""
        p = self.p
        if not any(p.pending):
            return
        for s, tops in enumerate(p.pending):
            known = {k: Entry(b.rel, False, b[2 + 2 * s], b[3 + 2 * s]) for k, b in p.base.items() if not b.dir}
            for top in tops:
                tops[top] = known | tops[top]
                self.unseen[s].add(top)
                for rel in self.sides[s].below(top, self.alive):
                    p.base.pop(key(rel), None)
        self._recheck()
        p.pending, p.dirty = ({}, {}), True

    def _scan(self) -> None:
        p, began = self.p, time.monotonic()
        # Kým Windows hlási, že sa tu nič nezmenilo, stačí posledný zoznam; pre istotu nie dlhšie než pár minút.
        if not p.watch or p.watch.changed() or not p.watch.handle or not p.listed or began - p.listed[0] > self.e.TRUST:
            self.local.scan(p.base, self.alive)
            p.listed = (began, self.local.map, self.local.hold, self.local.anchors, self.local.problems)
        else:
            _, self.local.map, self.local.hold, self.local.anchors, self.local.problems = p.listed
        self.remote.scan(p.base, self.alive)
        p.cost = time.monotonic() - began
        now = time.monotonic()
        for s, side in enumerate(self.sides):
            old, since = p.seen[s], p.since[s]
            if old is None:
                old = {k: Entry(b.rel, b.dir, b[2 + 2 * s], b[3 + 2 * s]) for k, b in p.base.items()}
            for k, e in side.map.items():
                if old.get(k) != e and not alike(old.get(k), e):
                    since[k] = now
            for k in old.keys() - side.map.keys():
                since[k] = now
            for k in [k for k, t in since.items() if now - t >= self.e.SETTLE]:
                del since[k]
            p.seen[s] = side.map

    def _unsettled(self, plan: Plan) -> set[str]:
        """Zmeny, ktoré musia vydržať dva pohľady. Hodiny druhej strany netreba, a kým prejdú aspoň dve
        sekundy, posunie sa aj čas súboru, ktorý protokol pozná len na sekundy."""
        since = self.p.since
        return {k for k in plan.keys() if k in since[0] or k in since[1]}

    def _base(self) -> tuple[dict[str, Known], set[str]]:
        """Posledná zhoda a dôvody, prečo jej neveriť bez opýtania."""
        p, why = self.p, set()
        if not p.gen:
            return {}, why
        base, mark = p.base, self.local.marked()
        if mark is None:                        # iný disk pod tým istým písmenom, alebo nový priečinok
            why.add("other_local")
        elif mark not in (p.gen, p.gen - 1):    # jedna zo strán je obnovená zo zálohy: len zlúčiť
            log.warning("Synchronizácia: uložený stav nesedí s priečinkom, začína sa odznova")
            p.base, p.gen = {}, 0
            return {}, why
        if self.remote.own is None:
            why.add("other_remote")
        files = [any(not e.dir for e in side.map.values()) for side in self.sides]
        if any(not b.dir for b in p.base.values()) and files[0] != files[1]:
            why.add("empty_remote" if files[0] else "empty_local")
        if why & {"other_local", "other_remote"}:
            base = {}
        return base, why

    def _guard(self, plan: Plan, why: set[str], base: dict[str, Known]) -> None:
        """Hromadné mazanie alebo podozrivý priečinok počká na potvrdenie práve tohto plánu."""
        p, risky = self.p, plan.risky((self.local.map, self.remote.map))
        fresh = [r for r in risky if r not in p.approved]
        total = sum(not b.dir for b in base.values())
        ask = {w for w in why if w not in p.approved}
        # Potvrdenie platí len pre ukázaný plán: čo k nemu medzitým pribudlo, čaká znova, aj keby toho bolo málo.
        if len(fresh) + self.spent > min(self.e.MANY, max(5, total // 4)) or p.approved and fresh:
            ask.add("many")
        if not ask:
            self.spent += len(fresh)
            return
        ids = set(risky) | why
        clash = [f"clash|{s}|{k}" for k, s in plan.clash]
        text = "\n".join(sorted(ids) + sorted(clash) + sorted(ask))
        token = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
        count = Counter((s, what) for s, what, _ in risky.values())
        new = Counter(s for _, s, _, old in plan.copy if not old)
        shown = {"token": token, "why": sorted(ask), "files": total,
                 "delete_local": count[0, "delete"], "delete_remote": count[1, "delete"],
                 "replace_local": count[0, "replace"], "replace_remote": count[1, "replace"],
                 "copy_local": new[0], "copy_remote": new[1], "conflicts": len(plan.clash),
                 "sample": [["remote" if s else "local", what, rel] for s, what, rel in list(risky.values())[:100]]}
        with self.e.lock:
            p.plan, p.plan_ids = shown, ids
        raise Waiting

    def _mark(self) -> None:
        self.local.prepare()
        self.remote.prepare()
        self.local.mark(self.p.gen + 1)         # vopred, aby pád pred zápisom stavu nevyzeral ako cudzí priečinok
        self.p.dirty = True
        self._save()

    def _save(self) -> None:
        if self.p.dirty:
            self.e._save_state(self.p)
            self.local.mark(self.p.gen)
        self.saved = time.monotonic()

    def _know(self, k: str, rel: str, l: Entry, r: Entry) -> None:
        self.p.base[k] = Known(rel, l.dir, l.size, l.mtime, r.size, r.mtime)
        self.p.dirty = True

    def _adopt(self, plan: Plan) -> None:
        for k, l, r in plan.adopt:
            b = self.p.base.get(k)
            self._know(k, join(parent(l.rel), base_name(b.rel if b else l.rel)), l, r)
        for k in plan.gone:
            del self.p.base[k]
            self.p.dirty = True

    # -- práca
    def _try(self, k: str, rel: str, fn, *args) -> bool:
        self._alive()
        try:
            fn(*args)
        except (FastError, OSError) as e:
            code = e.code if isinstance(e, FastError) else error_code(e)
            if code == "nospace":
                raise Abort(code) from None
            self.skip[k] = code
            if code in ("changed", "notfound"):
                self.again = True
            else:
                self.failed.append((rel, code))
            for side in self.sides:             # možno zmizol priečinok, o ktorom sme si mysleli, že je
                side.made.clear()
            return False
        self.done += 1
        self.p.progress[0] += 1
        if time.monotonic() - self.saved > 30:
            self._save()
        return True

    def _blocked(self, k: str, s: int) -> bool:
        """Na mieste niektorého priečinka je ešte súbor; dôjde naň v ďalšom prechode."""
        found = self.sides[s].map
        return any(a in found and not found[a].dir for a in above(k))

    def _execute(self, plan: Plan) -> int:
        self.done = 0
        if plan.remove or any(old for *_, old in plan.copy):
            self.stamp = self._stamp()
        self.p.progress = [0, len(plan.compare) + len(plan.clash) + len(plan.remove) + len(plan.mkdir) + len(plan.copy)
                           + len(plan.recase)]
        self.e._set(self.p, "running")
        for side in self.sides:
            side.forget()
        self._compare(plan)
        for k, s in plan.clash:
            self._try(k, self.sides[s].map[k].rel, self._clash, k, s)
        for i, (s, k, e, inner) in enumerate(plan.remove):
            if i % 200 == 0:
                self._recheck()
            self._try(k, e.rel, self._remove, s, k, e, inner)
        self._recheck()
        for k, s, e in plan.mkdir:
            if not self._blocked(k, s):
                self._try(k, e.rel, self._mkdir, k, s, e)
        for s in (0, 1):
            batch, size = [], 0
            for op in plan.copy:
                if op[1] != s or self._blocked(op[0], s):
                    continue
                if batch and (len(batch) == 200 or size + op[2].size > 64 << 20):
                    self._copy(batch, s)
                    batch, size = [], 0
                batch.append(op)
                size += op[2].size
            if batch:
                self._copy(batch, s)
        for k, s, name in plan.recase:
            if k in self.p.base:
                self._try(k, self.sides[s].map[k].rel, self._recase, k, s, name)
        return self.done

    def _agrees(self, s: int, k: str, rel: str) -> None:
        """Posledný pohľad: platí ešte to, z čoho vychádzal plán?"""
        side = self.sides[s]
        if not alike(side.now(k, side.spell(rel)), side.map.get(k)):
            raise FastError("changed")

    def _stage(self, side: Side, source: int, e: Entry) -> str:
        """Miesto v odkladisku. Je v ňom aj veľkosť a čas, takže po prerušení sa dá pokračovať."""
        name = hashlib.sha256(f"{source}\n{e.rel}\n{e.size}\n{e.mtime}".encode()).hexdigest()[:32]
        return f"{side.meta}/in/{name}"

    def _stamp(self) -> str:
        """Meno priečinka s verziami. Čas nikdy nejde späť, aby sa dalo určiť, ktorá verzia je najnovšia.
        Zapíše sa vopred, aby sa ním po páde programu dalo začať."""
        p = self.p
        p.stamp = max(int(time.time()), p.stamp + 1)
        name = time.strftime("%Y-%m-%d %H.%M.%S", time.gmtime(p.stamp))
        for side in self.sides:
            p.pending[side.n][f"{side.meta}/versions/{name}"] = {}
        p.dirty = True
        self._save()
        return name

    def _aside(self, side: Side, rel: str, old: Entry, inner: dict[str, Entry]) -> str:
        """Presunie súbor alebo celý priečinok medzi verzie."""
        for _ in range(5):
            top = f"{side.meta}/versions/{self.stamp}"
            side.ensure(parent(f"{top}/{rel}"))
            try:
                side.rename(rel, f"{top}/{rel}")
                break
            except FastError as e:
                if e.code != "exists":
                    raise
                self.stamp = self._stamp()
        else:
            raise FastError("exists")
        want = self.p.pending[side.n][top]
        self.unseen[side.n].add(top)
        want[key(rel)] = old
        want.update(inner)
        self.stats["versions"] += 1
        return f"{top}/{rel}"

    def _recheck(self) -> None:
        """Nepresunulo sa medzi verzie niečo, čo plán nepoznal? Také sa vráti, lebo je to nová úprava."""
        for side in self.sides:
            side.forget()
            while self.unseen[side.n]:
                top = self.unseen[side.n].pop()
                want = self.p.pending[side.n][top]
                for rel, e in side.below(top, self.alive).items():
                    old = want.get(key(rel))
                    # Android pri premenovaní mení čas súboru; keby to predsa bola úprava, ostane vo verziách.
                    if e.dir or old and (alike(old, e) or side.n and self.remote.loose and old.size == e.size):
                        continue
                    self.again = True
                    try:
                        side.ensure(parent(rel))
                        side.rename(f"{top}/{rel}", rel)
                    except FastError:
                        self._rescue(side, f"{top}/{rel}", rel)

    def _rescue(self, side: Side, source: str, rel: str) -> None:
        """Miesto je už obsadené: vráti súbor pod iným menom. Na mieste jeho priečinka môže byť medzitým súbor,
        preto skúša aj priečinky nad ním."""
        where = rel
        while True:
            try:
                self._rename_conflict(side, source, where)
                return
            except FastError as e:
                if not parent(where):
                    self.failed.append((rel, e.code))
                    return
                where = join(parent(parent(where)), base_name(where))

    def _remove(self, s: int, k: str, e: Entry, inner: set[str]) -> None:
        side = self.sides[s]
        self._agrees(1 - s, k, e.rel)
        self._agrees(s, k, e.rel)
        if not e.dir and s == 0:
            self.local.check_idle(e.rel)
        self._aside(side, e.rel, e, {i: side.map[i] for i in inner})
        for i in inner | {k}:
            self.p.base.pop(i, None)
            side.made.discard(i)
        self.p.dirty = True
        self.stats["deleted"] += sum(not side.map[i].dir for i in inner | {k})

    def _mkdir(self, k: str, s: int, e: Entry) -> None:
        side, rel = self.sides[s], self.sides[s].spell(e.rel)
        side.ensure(parent(rel))
        try:
            side.mkdir(rel)
        except FastError as x:
            # Môže tam byť odkaz, ktorý zoznam neukazuje. Keby sa zapísala zhoda, nabudúce by vyzeral ako zmazaný.
            raise FastError("changed" if x.code == "exists" else x.code) from None
        side.made.add(k)
        self._know(k, e.rel, e, e)

    def _recase(self, k: str, s: int, name: str) -> None:
        side = self.sides[s]
        rel = side.map[k].rel
        side.rename(rel, join(parent(rel), name))
        self.p.base[k] = self.p.base[k]._replace(rel=join(parent(self.p.base[k].rel), name))
        self.p.dirty = True

    # -- konflikty
    def _rename_conflict(self, side: Side, source: str, rel: str) -> str:
        device = self.e.node.name if side.n == 0 else (self.link.device(self.p.fp) or {}).get("name") or tr("zariadenie")
        device = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]', "_", device)
        now = time.time()
        note = f" ({tr('konflikt')}, {device}, {time.strftime('%Y-%m-%d %H.%M', time.localtime(now))}"
        stem, ext = ntpath.splitext(base_name(rel))
        if len(ext.encode()) > 40:
            stem, ext = stem + ext, ""
        room = 250 - len((note + ") 99" + ext).encode())
        stem = stem.encode()[:room].decode("utf-8", "ignore")
        for n in range(1, 100):
            new = join(parent(rel), f"{stem}{note}{f', {n}' if n > 1 else ''}){ext}")
            if any(key(new) in x.map for x in self.sides):
                continue
            try:
                side.rename(source, new)
            except FastError as e:
                if e.code == "exists":
                    continue
                raise
            break
        else:
            raise FastError("exists")
        with self.e.lock:
            self.p.conflicts = (self.p.conflicts + [{"path": rel, "copy": new, "device": device, "at": int(now)}])[-50:]
        self.stats["conflicts"] += 1
        return new

    def _clash(self, k: str, s: int) -> None:
        """Ustupujúci súbor dostane na svojej strane iné meno. Ďalší prechod potom oba len skopíruje."""
        side = self.sides[s]
        e = side.map[k]
        self._agrees(s, k, e.rel)
        self._rename_conflict(side, e.rel, e.rel)
        if self.p.base.pop(k, None):
            self.p.dirty = True

    def _compare(self, plan: Plan) -> None:
        for i in range(0, len(plan.compare), 100):
            ops = plan.compare[i:i + 100]
            got = self._fetch([r for _, _, r in ops])
            self.remote.forget()
            for (k, l, r), code in zip(ops, got):
                self._try(k, l.rel, self._decide, plan, k, l, r, code)

    def _decide(self, plan: Plan, k: str, l: Entry, r: Entry, code) -> None:
        self._got(code, r)
        self._agrees(1, k, r.rel)
        stage = self._stage(self.local, 1, r)
        same = self._equal(self.local.full(l.rel), self.local.full(stage))
        self._agrees(0, k, l.rel)
        self.keep.discard(base_name(stage))
        if same:
            self._know(k, l.rel, l, r)
        else:
            plan.clash.append((k, loser(l, r)))

    def _equal(self, a: str, b: str) -> bool:
        with open(a, "rb") as x, open(b, "rb") as y:
            while True:
                self._alive()
                one, two = x.read(1 << 20), y.read(1 << 20)
                if one != two or not one:
                    return one == two

    # -- kopírovanie
    @staticmethod
    def _got(got, e: Entry) -> None:
        """Výsledok prenosu. Iná veľkosť alebo čas znamená, že sa súbor medzitým zmenil."""
        if isinstance(got, str):
            raise FastError(got)
        if got[0] != e.size:
            raise FastError("changed")

    def _fetch(self, entries: list[Entry]) -> list:
        """Stiahne súbory do odkladiska. Čo tam už celé je, znova neťahá."""
        self.local.ensure(f"{self.local.meta}/in")
        out, ask = [], []
        for e in entries:
            stage = self._stage(self.local, 1, e)
            self.keep.add(base_name(stage))
            have = self.local.look(stage)
            if have and (have.size, seconds(have, 0)) == (e.size, e.mtime):
                out.append((e.size, e.mtime))
                continue
            if have:
                self.local.delete(stage)
            out.append(None)
            ask.append((self.remote.full(e.rel), self.local.full(stage), e.size, e.mtime))
        got = iter(self.link.get(self.p.fp, ask, self.alive) if ask else ())
        out = [x or next(got) for x in out]
        return ["changed" if isinstance(x, tuple) and x != (e.size, e.mtime) else x for x, e in zip(out, entries)]

    def _send(self, entries: list[Entry]) -> list:
        base = f"{self.remote.meta}/in"
        files = []
        for e in entries:
            stage = self._stage(self.remote, 0, e)
            self.keep.add(base_name(stage))
            files.append((self.remote.full(stage), self.local.full(e.rel), e.size, seconds(e, 0)))
        got = self.link.put(self.p.fp, self.remote.full(base), files, self.alive)
        return ["changed" if isinstance(x, tuple) and x != f[2:] else x for x, f in zip(got, files)]

    def _copy(self, batch: list[tuple], s: int) -> None:
        source, target = self.sides[1 - s], self.sides[s]
        self.local.forget()
        if s:
            batch = [op for op in batch if self._ready(op)]
            if not batch:
                return
        entries = [op[2] for op in batch]
        got = self._send(entries) if s else self._fetch(entries)
        for side in self.sides:
            side.forget()
        for (k, _, new, old), code in zip(batch, got):
            self._try(k, new.rel, self._place, k, source, target, new, old, code)
        self._recheck()

    def _ready(self, op: tuple) -> bool:
        """Dá sa miestny súbor poslať? Úspech sa ešte nepočíta."""
        k, _, e, _ = op

        def check():
            if not alike(self.local.look(e.rel), e):
                raise FastError("changed")
            self.local.check_idle(e.rel)
        ok = self._try(k, e.rel, check)
        self.done -= ok
        self.p.progress[0] -= ok
        return ok

    def _place(self, k: str, source: Side, target: Side, new: Entry, old: Entry | None, got) -> None:
        """Vymení starý súbor za nový z odkladiska: starý medzi verzie, nový na jeho miesto."""
        self._got(got, new)
        stage = self._stage(target, source.n, new)
        staged = target.look(stage)             # skutočný čas na cieľovom disku, premenovaním sa nezmení
        if not staged or staged.size != new.size or not alike(source.look(new.rel), new):
            raise FastError("changed")
        rel = old.rel if old else target.spell(new.rel)
        now, version = target.look(rel), None
        if now and not (old and alike(now, old)):
            raise FastError("changed")
        target.ensure(parent(rel))
        if now:
            if target is self.local:
                target.check_idle(rel)
            try:
                version = self._aside(target, rel, old, {})
            except FastError as e:
                if e.code != "notfound":        # medzitým ho zmazali: úprava má prednosť
                    raise
        try:
            target.rename(stage, rel)
        except FastError:
            if version:                         # vrátiť starý, ak na jeho mieste medzitým nie je nič iné
                try:
                    target.rename(version, rel)
                except FastError:
                    pass
            raise
        if version and target is self.local:
            self.local.carry(version, rel)
        self.keep.discard(base_name(stage))
        b = self.p.base.get(k)
        l, r = (staged, new) if target is self.local else (new, staged)
        self._know(k, join(parent(rel), base_name(b.rel)) if old and b else rel, l, r)
        self.stats["down" if target is self.local else "up"] += 1

    # -- upratovanie
    def _finish(self) -> None:
        p = self.p
        now = time.time()
        if self.stats["versions"] or now - p.pruned > 86400:
            p.pruned = now
            tops = self.local.below(f"{self.local.meta}/versions", self.alive)
            own = {rel[9:]: e for rel, e in (self.remote.own or {}).items() if rel.startswith("versions/")}
            self._prune(self.local, tops, now)
            self._prune(self.remote, own, now)
        there = {rel[3:]: e for rel, e in (self.remote.own or {}).items() if rel.startswith("in/")}
        here = self.local.below(f"{self.local.meta}/in", self.alive)
        for side, names in ((self.local, here), (self.remote, there)):
            for name, e in names.items():
                if not e.dir and name not in self.keep:
                    self._alive()
                    self._quietly(side.delete, f"{side.meta}/in/{name}")
        if not self.keep:                       # rozpracované súbory zoznam vynecháva
            with os.scandir(self.local.full(f"{self.local.meta}/in")) as it:
                for name in [e.name for e in it if PART.fullmatch(e.name)]:
                    self._quietly(self.local.delete, f"{self.local.meta}/in/{name}")
        self._save()
        files = [b.dir for b in p.base.values()]
        problems = list(dict.fromkeys(self.local.problems + self.remote.problems + self.failed))
        with self.e.lock:
            p.counts = {"files": files.count(False), "folders": files.count(True), "problems": len(problems)}
            if self.stats:
                p.recent = {k: self.stats[k] for k in ("up", "down", "deleted", "conflicts")}
            p.problems = problems[:100]
            p.plan, p.approved = None, set()
            p.last = int(now)
        p.again = self.again

    @staticmethod
    def _quietly(fn, *args) -> bool:
        try:
            fn(*args)
            return True
        except (FastError, OSError) as e:
            log.debug("Synchronizácia, upratovanie: %s", e)
            return False

    def _prune(self, side: Side, found: dict[str, Entry], now: float) -> None:
        """Staré verzie podľa veku a veľkosti. Najnovšia verzia každého súboru ostáva vždy."""
        stamps: dict[str, list] = {}
        for rel, e in found.items():
            stamp, _, rest = rel.partition("/")
            if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d", stamp):
                stamps.setdefault(stamp, [])
                if not e.dir:
                    stamps[stamp].append((rest, e.size))
        limit = lambda days: time.strftime("%Y-%m-%d %H.%M.%S", time.gmtime(now - days * 86400))      # noqa: E731
        newest: set[str] = set()
        spare, total = [], 0
        for stamp in sorted(stamps, reverse=True):
            for rest, size in stamps[stamp]:
                total += size
                if key(rest) in newest:
                    spare.append((stamp, rest, size))
                newest.add(key(rest))
        for stamp, rest, size in reversed(spare):               # od najstaršej
            if stamp > limit(self.e.KEEP_DAYS) and total <= self.e.KEEP_BYTES:
                continue
            self._alive()
            if self._quietly(side.delete, f"{side.meta}/versions/{stamp}/{rest}"):
                total -= size
                stamps[stamp].remove((rest, size))
        for stamp, files in stamps.items():
            if files or stamp > limit(1) or any(f"/versions/{stamp}/" in b for b in self.remote.strange):
                continue
            top = f"{side.meta}/versions/{stamp}"
            if side.n:                          # celý strom je prázdny, takže rekurzívne mazanie nič nezoberie
                self._quietly(side.delete, top)
                continue
            for folder, _, _ in os.walk(self.local.full(top), topdown=False):
                self._quietly(os.rmdir, folder)


# --------------------------------------------------------------------------- páry
class Pair:
    def __init__(self, ident: str, fp: str, remote: str, local: str, paused: bool = False, last: int = 0,
                 conflicts: list | None = None, recent: dict | None = None):
        self.id, self.fp, self.remote, self.local = ident, fp, remote, local
        self.paused, self.last, self.conflicts, self.recent = paused, last, conflicts or [], recent or {}
        self.state, self.code = "paused" if paused else "idle", ""
        self.told: tuple = ()                   # čo už okno vie
        self.counts: dict = {}
        self.problems: list = []
        self.progress = [0, 0]
        self.plan: dict | None = None
        self.plan_ids: set[str] = set()
        self.handed: str | None = None          # plán, ktorý naposledy dostalo okno
        self.approved: set[str] = set()
        self.base: dict[str, Known] = {}
        self.gen = self.stamp = 0
        self.pending: tuple[dict, dict] = ({}, {})          # presunuté medzi verzie a ešte neprezreté, pre každú stranu
        self.loaded = self.dirty = False
        self.seen: list = [None, None]          # predošlý zoznam oboch strán
        self.since: tuple[dict, dict] = ({}, {})
        self.listed: tuple | None = None        # posledný zoznam odtiaľto a kedy vznikol
        self.cost = self.pruned = 0.0
        self.again = False
        self.watch: Watch | None = None
        self.quit, self.wake = threading.Event(), threading.Event()
        self.forced = True
        self.removed = False
        self.thread: threading.Thread | None = None

    def config(self) -> dict:
        return {"id": self.id, "fp": self.fp, "remote": self.remote, "local": self.local, "paused": self.paused,
                "last": self.last, "conflicts": self.conflicts, "recent": self.recent}


class SyncEngine:
    """add() odmietne pár s FastError: unpaired, badpath, notfound (priečinok tu nie je), exists (prekrýva sa
    s iným párom), denied (je v ňom priečinok programu). `on_change` sa volá bez argumentov z vlákien párov."""

    LINK = Link
    TICK, QUIET, LATEST = 1.0, 1.5, 15.0        # s; po poslednej zmene chvíľu počká, no nie donekonečna
    SETTLE, WAITS = 2.0, 4                      # ako dlho musí zmena vydržať a koľkokrát sa na to čaká
    REMOTE, REMOTE_MAX = 20.0, 120.0            # ako často sa pozerá na druhú stranu
    RETRY, RETRY_MAX = 60.0, 600.0              # pokusy, kým je druhé zariadenie nedostupné
    TRUST = 600.0                               # ako dlho sa verí hláseniam Windows bez vlastného pohľadu
    PASSES, MANY = 10, 1000
    KEEP_DAYS, KEEP_BYTES = 30, 5 << 30

    def __init__(self, node, home: Path, on_change=lambda: None):
        self.node, self.on_change = node, on_change
        self.home = Path(home) / "sync"
        self.link = self.LINK(node)
        self.lock = threading.RLock()           # len krátke zmeny; nikdy nie počas siete alebo disku
        self.running = False
        self.private = [fast._long(str(p)) for p in {str(Path(home)), str(getattr(node, "home", home))}]
        self.pairs: dict[str, Pair] = self._load()

    # -- uložené údaje
    def _load(self) -> dict[str, Pair]:
        path = self.home / "pairs.json"
        try:
            pairs = [Pair(str(d["id"]), str(d["fp"]), str(d["remote"]), str(d["local"]), bool(d["paused"]), int(d["last"]),
                          list(d["conflicts"]), dict(d["recent"])) for d in json.loads(path.read_text("utf-8"))["pairs"]]
            return {p.id: p for p in pairs if re.fullmatch("[0-9a-f]{8}", p.id)}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError):
            log.exception("pairs.json sa nedá prečítať")
            try:
                os.replace(path, path.with_suffix(".bad"))
            except OSError:
                pass
            return {}

    def _write(self, name: str, data: bytes) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        path, tmp = self.home / name, self.home / (name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for wait in (0.02, 0.05, 0.1, 0.2, None):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:             # súbor práve číta antivírus
                if wait is None:
                    raise
                time.sleep(wait)

    def _save_pairs(self) -> None:
        with self.lock:
            self._write("pairs.json", json.dumps({"v": 1, "pairs": [p.config() for p in self.pairs.values()]},
                                                 ensure_ascii=False, indent=1).encode("utf-8", "replace"))

    def _save_state(self, p: Pair) -> None:
        """Zhoda s číslom, ktoré je aj v synchronizovanom priečinku: podľa neho sa pozná stav zo zálohy."""
        p.gen += 1
        items = {b.rel: 0 if b.dir else b[2:] for b in p.base.values()}
        raw = json.dumps({"v": 1, "gen": p.gen, "stamp": p.stamp, "items": items, "pending": p.pending}, ensure_ascii=False,
                         separators=(",", ":")).encode()
        self._write(f"{p.id}.json", hashlib.sha256(raw).hexdigest().encode() + b"\n" + raw)
        p.dirty = False

    def _load_state(self, p: Pair) -> None:
        """Poškodený alebo chýbajúci stav znamená prvé spustenie, teda len zlúčenie."""
        p.base, p.gen, p.pending, p.loaded = {}, 0, ({}, {}), True
        try:
            digest, _, raw = (self.home / f"{p.id}.json").read_bytes().partition(b"\n")
            if hashlib.sha256(raw).hexdigest().encode() != digest:
                raise ValueError("kontrolný súčet")
            data = json.loads(raw)
            if data["v"] != 1:
                raise ValueError("verzia")
            base = {}
            for rel, v in data["items"].items():
                ls, lm, rs, rm = v or (0, 0, 0, 0)
                base[key(rel)] = Known(rel, not v, ls, lm, rs, rm)
            pending = tuple({top: {k: Entry(*e) for k, e in want.items()} for top, want in side.items()}
                            for side in data["pending"])
            if len(pending) != 2:
                raise ValueError("pending")
            p.pending = pending
            p.base, p.gen, p.stamp = base, int(data["gen"]), int(data["stamp"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("Synchronizácia: stav %s sa nedá použiť (%s), začína sa odznova", p.id, e)

    # -- pre okno
    def _changed(self) -> None:
        try:
            self.on_change()
        except Exception:  # noqa: BLE001
            log.exception("Synchronizácia: on_change")

    @staticmethod
    def _ids(path: str) -> list[tuple[int, int]]:
        """Priečinok a všetky nad ním podľa čísla na disku: prezradí aj ten istý priečinok pod iným menom."""
        out = []
        while True:
            try:
                st = os.stat(path)
                out.append((st.st_dev, st.st_ino))
            except OSError:
                out.append((0, 0))
            up = ntpath.dirname(path)
            if up == path:
                return out
            path = up

    def _overlap(self, a: str, b: str) -> bool:
        if fast._inside(a, b) or fast._inside(b, a):
            return True
        x, y = self._ids(a), self._ids(b)
        return x[0] != (0, 0) and x[0] in y or y[0] != (0, 0) and y[0] in x

    def add(self, fp: str, remote: str, local: str) -> str:
        if not self.link.device(fp):
            raise FastError("unpaired")
        if not isinstance(remote, str) or not remote or META in remote.lower().split("/"):
            raise FastError("badpath")
        if len(fast.split_path(remote)) > 40:
            raise FastError("badpath")
        local = os.path.realpath(fast._long(str(local)))
        if not os.path.isdir(local):
            raise FastError("notfound")
        if any(PART.fullmatch(x) or x.lower() == META for x in local.split("\\")):
            raise FastError("badpath")
        if any(self._overlap(local, os.path.realpath(x)) for x in self.private):
            raise FastError("denied")
        with self.lock:
            for p in self.pairs.values():
                a, b = key(remote) + "\\", key(p.remote) + "\\"
                if self._overlap(local, p.local) or fp == p.fp and (a.startswith(b) or b.startswith(a)):
                    raise FastError("exists")
            p = Pair(secrets.token_hex(4), fp, remote, local)
            self.pairs[p.id] = p
            self._save_pairs()
            if self.running:
                self._launch(p)
        self._changed()
        return p.id

    def remove(self, id: str) -> None:
        """Zruší pár. Súbory aj verzie ostanú na oboch stranách."""
        with self.lock:
            p = self.pairs.pop(id, None)
            if not p:
                return
            p.removed = True
            self._save_pairs()
        p.quit.set()
        p.wake.set()
        self.link.abort()                       # ostatné páry si len otvoria nové spojenie
        if p.thread and p.thread is not threading.current_thread():
            p.thread.join(1.5)
        for name in (f"{id}.json", f"{id}.json.tmp"):
            fast._unlink(str(self.home / name))
        self._changed()

    def pause(self, id: str, on: bool) -> None:
        with self.lock:
            p = self.pairs.get(id)
            if not p or p.paused == bool(on):
                return
            p.paused = bool(on)
            if on:
                p.state, p.code, p.plan, p.approved = "paused", "", None, set()
            else:
                p.state, p.forced = "idle", True
            self._save_pairs()
        if on:
            self.link.abort()
        p.wake.set()
        self._changed()

    def sync_now(self, id: str) -> None:
        p = self.pairs.get(id)
        if p and not p.paused:
            p.forced = True
            p.wake.set()

    def confirm(self, id: str, token: str | None = None) -> bool:
        """Potvrdí presne ten plán, ktorý naposledy vrátil list(), alebo ten s daným `token`. Ak už platí iný,
        nepotvrdí nič a vráti False; nový plán je v list()."""
        with self.lock:
            p = self.pairs.get(id)
            if not p or not p.plan or p.plan["token"] != (token or p.handed):
                return False
            p.approved, p.plan, p.handed, p.forced = set(p.plan_ids), None, None, True
        p.wake.set()
        return True

    def list(self) -> list[dict]:
        """state: idle, running, waiting (plan čaká na confirm), paused, offline, error (dôvod je v code)."""
        out = []
        with self.lock:
            for p in self.pairs.values():
                p.handed = p.plan["token"] if p.plan else None
                device = self.link.device(p.fp)
                out.append({
                    "id": p.id, "fp": p.fp, "name": device["name"] if device else "", "remote": p.remote,
                    "local": plain(p.local), "state": p.state, "code": p.code,
                    "last": p.last, "counts": dict(p.counts), "recent": dict(p.recent),
                    "done": p.progress[0], "total": p.progress[1], "plan": dict(p.plan) if p.plan else None,
                    "conflicts": [dict(c) for c in reversed(p.conflicts)], "problems": [list(x) for x in p.problems],
                    "versions_local": plain(f"{p.local.rstrip('\\')}\\{Local.meta_root}\\{p.id}\\versions"),
                    "versions_remote": f"{p.remote}/{META}/{p.id}/versions"})
        return out

    # -- život
    def start(self) -> None:
        with self.lock:
            if self.running:
                return
            self.running = True
            for p in self.pairs.values():
                self._launch(p)

    def _launch(self, p: Pair) -> None:
        before, p.quit, p.forced = p.thread, threading.Event(), True
        p.thread = threading.Thread(target=self._loop, args=(p, p.quit, before), daemon=True, name=f"sync-{p.id}")
        p.thread.start()

    def stop(self) -> None:
        with self.lock:
            self.running = False
            threads = [p.thread for p in self.pairs.values() if p.thread]
            for p in self.pairs.values():
                p.quit.set()
                p.wake.set()
        self.link.abort()
        end = time.monotonic() + 1.5            # rozbehnuté premenovanie sa nechá dobehnúť, no nečaká sa naň dlho
        for t in threads:
            if t is not threading.current_thread():
                t.join(max(0.0, end - time.monotonic()))
        try:
            if self.pairs:
                self._save_pairs()              # čas poslednej zhody
        except OSError as e:
            log.warning("Synchronizácia: %s", e)

    def _over(self, p: Pair) -> bool:
        return p.removed or p.quit.is_set()

    def _set(self, p: Pair, state: str, code: str = "") -> None:
        with self.lock:
            if p.paused:
                state, code = "paused", ""
            now = (state, code, p.plan["token"] if p.plan else "")
            if p.told == now:
                return
            p.told, p.state, p.code = now, state, code
        self._changed()

    def _turn(self, p: Pair) -> bool:
        """Jedno kolo aj s výsledkom pre okno. Vráti, či bolo čo robiť."""
        worked = False
        quiet = p.state in ("idle", "waiting")  # pravidelná kontrola bez práce nech v okne nebliká
        if not quiet:
            self._set(p, "running")
        run = None
        try:
            if not p.loaded:
                self._load_state(p)
            run = Run(self, p)
            p.again = False
            worked = run.go()
            self._set(p, "idle")
            if worked:
                self._save_pairs()
                self._changed()
        except Waiting:
            self._set(p, "waiting")
        except Abort as e:
            if e.code != "stopped":
                with self.lock:
                    p.plan = None
                self._set(p, "offline" if e.code in ("offline", "timeout") else "error", e.code)
        except Exception as e:  # noqa: BLE001
            log.exception("Synchronizácia")
            self._set(p, "error", e.code if isinstance(e, FastError) else error_code(e) if isinstance(e, OSError) else "io")
        if run and p.dirty and not p.removed:
            try:
                run._save()
            except (OSError, FastError) as e:
                log.warning("Synchronizácia: stav sa nepodarilo uložiť (%s)", e)
        return worked

    def _moved(self, p: Pair) -> bool:
        """Zmenilo sa niečo tu? Pre disky, na ktorých to Windows nehlási."""
        side = Local(p.local, p.id, 60)
        try:
            side.scan(p.base, lambda: not self._over(p))
        except Abort:
            return True
        old = p.seen[0]
        return old is None or old.keys() != side.map.keys() or any(not alike(old[k], e) for k, e in side.map.items())

    def _loop(self, p: Pair, quit_: threading.Event, before: threading.Thread | None) -> None:
        if before:
            before.join()
        mono = time.monotonic
        first = last = poll = remote = retry = 0.0
        again, every, fails, online, reached = float("inf"), self.REMOTE, 0, False, False
        try:
            while not quit_.is_set() and not p.removed:
                if p.paused:
                    if p.watch:
                        p.watch.close()
                        p.watch = None
                    p.wake.wait()
                    p.wake.clear()
                    p.forced = True
                    continue
                now = mono()
                if not p.watch or p.watch.handle is None and now >= poll:
                    fresh = p.watch is None
                    p.watch, p.listed = Watch(p.local), None    # priečinok sa medzitým mohol vrátiť
                    began = mono()
                    if p.watch.handle is None and (fresh or self._moved(p)):
                        first, last = first or now, now
                    poll = mono() + max(5.0, 20 * (mono() - began))
                if p.watch.changed():
                    p.listed = None
                    first, last = first or now, now
                was, online = online, bool((self.link.device(p.fp) or {}).get("online"))
                if online and not was:          # práve sa objavilo
                    remote = retry = now
                near = online or reached
                due = first and (now - last >= self.QUIET or now - first >= self.LATEST) or now >= again \
                    or near and now >= remote
                if p.forced or due and (near or now >= retry):
                    p.forced, first, again = False, 0.0, float("inf")
                    worked = self._turn(p)
                    now = mono()
                    reached = p.code not in NET
                    if reached:
                        fails, every = 0, self.REMOTE if worked else min(self.REMOTE_MAX, every * 1.5)
                        remote = now + max(every, 30 * p.cost)
                        if p.again:
                            again = now + 10
                    else:                       # pozrie sa, až keď sa ozve, alebo po dlhšej pauze kvôli zmene tu
                        fails += 1
                        retry = now + min(self.RETRY_MAX, self.RETRY * 2 ** (fails - 1))
                        remote, first = retry, first or now
                p.wake.wait(self.TICK)
                p.wake.clear()
        finally:
            if p.watch:
                p.watch.close()
                p.watch = None
