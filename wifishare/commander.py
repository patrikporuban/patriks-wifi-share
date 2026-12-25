"""Spojenie s pluginom pre Total Commander.

Plugin nič neprenáša ani nepozná kľúče, len sa cez pomenovanú rúru pýta bežiacej appky. Rúru otvorí iba ten istý
používateľ Windows, zo siete sa k nej nedá.

Rámec: dĺžka ako u32 LE a za ňou texty v UTF-16LE, každý ukončený nulou.
Požiadavka: "1", operácia, parametre. Odpoveď: "ok" a hodnoty, alebo "err", kód, text. Pri kopírovaní pred ňou chodí
"p", hotové, spolu; zavretím rúry sa kopírovanie zruší. Za "ok" náhľadu ide ešte rámec s bodmi BGRX zhora nadol.
Cesta je /zariadenie/priečinok/…; zariadenie je meno zo zoznamu `devices`.
"""
from __future__ import annotations

import ctypes
import io
import logging
import ntpath
import os
import re
import secrets
import stat
import struct
import threading
import time
from ctypes import wintypes

import fast
from fast import Closed, FastError
from lang import tr

log = logging.getLogger("wifishare")
MAX_REQUEST = 1 << 18
ERRORS = {
    "off": "Zdieľanie v appke je vypnuté alebo v tejto sieti nepovolené.", "offline": "Zariadenie nie je dostupné.", "timeout": "Zariadenie neodpovedá.", "mismatch": "Na tej adrese je iné zariadenie.",
    "unpaired": "Druhé zariadenie ťa už nemá medzi prepojenými. Prepoj ich v appke znova.",
    "denied": "Druhé zariadenie to nedovoľuje.", "notfound": "Už tam nie je.", "exists": "Taký názov tam už je.",
    "badpath": "Tento názov sa tu nedá použiť.", "busy": "Zariadenie je zaneprázdnené, skús to o chvíľu.",
    "nospace": "Nie je dosť miesta.", "notempty": "Priečinok nie je prázdny.", "changed": "Súbor sa počas kopírovania menil.",
    "unsupported": "Toto sa tu nedá.", "device": "Také zariadenie medzi prepojenými nie je.", "io": "Čítanie alebo zápis zlyhal.",
}


# --------------------------------------------------------------------------- rúra
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
HANDLE, DWORD = wintypes.HANDLE, wintypes.DWORD
INVALID = ctypes.c_void_p(-1).value


class _Security(ctypes.Structure):
    _fields_ = [("size", DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]


kernel32.CreateNamedPipeW.restype = HANDLE
kernel32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR] + [DWORD] * 6 + [ctypes.POINTER(_Security)]
kernel32.ConnectNamedPipe.argtypes = [HANDLE, ctypes.c_void_p]
kernel32.DisconnectNamedPipe.argtypes = kernel32.FlushFileBuffers.argtypes = kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CancelIoEx.argtypes = [HANDLE, ctypes.c_void_p]
kernel32.ReadFile.argtypes = [HANDLE, ctypes.c_void_p, DWORD, ctypes.POINTER(DWORD), ctypes.c_void_p]
kernel32.WriteFile.argtypes = [HANDLE, ctypes.c_char_p, DWORD, ctypes.POINTER(DWORD), ctypes.c_void_p]
kernel32.GetCurrentProcess.restype = HANDLE
kernel32.LocalFree.argtypes = [ctypes.c_void_p]
advapi32.OpenProcessToken.argtypes = [HANDLE, DWORD, ctypes.POINTER(HANDLE)]
advapi32.GetTokenInformation.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD, ctypes.POINTER(DWORD)]
advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR, DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]


def user_sid() -> str:
    token = HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 8, ctypes.byref(token)):       # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf, n = ctypes.create_string_buffer(256), DWORD()
        if not advapi32.GetTokenInformation(token, 1, buf, len(buf), ctypes.byref(n)):            # TokenUser
            raise ctypes.WinError(ctypes.get_last_error())
        text = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(text)
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)


def pipe_name() -> str:
    return "\\\\.\\pipe\\" + (os.environ.get("WIFISHARE_PIPE") or f"WiFiShare-{user_sid()}")


def pack(*fields) -> bytes:
    # Nula by rozdelila jedno pole na dve, v menách ani cestách nemá čo robiť.
    raw = "".join(str(f).replace("\0", "") + "\0" for f in fields).encode("utf-16-le", "surrogatepass")
    return struct.pack("<I", len(raw)) + raw


class Pipe:
    def __init__(self, handle: int):
        self.handle, self.lock = handle, threading.Lock()

    def _read(self, size: int) -> bytes:
        out, buf, n = bytearray(), ctypes.create_string_buffer(min(size, 65536)), DWORD()
        while len(out) < size:
            if not kernel32.ReadFile(self.handle, buf, min(size - len(out), len(buf)), ctypes.byref(n), None) or not n.value:
                raise EOFError
            out += buf.raw[:n.value]
        return bytes(out)

    def request(self) -> list[str]:
        size = struct.unpack("<I", self._read(4))[0]
        if not 4 <= size <= MAX_REQUEST or size % 2:
            raise EOFError
        text = self._read(size).decode("utf-16-le", "surrogatepass")
        if not text.endswith("\0"):
            raise EOFError
        return text[:-1].split("\0")

    def write(self, data: bytes) -> None:
        n = DWORD()
        for at in range(0, len(data), 65536):
            part = data[at:at + 65536]
            if not kernel32.WriteFile(self.handle, part, len(part), ctypes.byref(n), None) or n.value != len(part):
                raise EOFError

    def cancel(self) -> None:
        """Preruší čakanie na ďalšiu požiadavku."""
        with self.lock:
            if self.handle:
                kernel32.CancelIoEx(self.handle, None)

    def close(self) -> None:
        with self.lock:
            handle, self.handle = self.handle, None
        kernel32.DisconnectNamedPipe(handle)
        kernel32.CloseHandle(handle)


# --------------------------------------------------------------------------- operácie
class _Job(fast.Transfer):
    """Kopírovanie jedného súboru. Priebeh ukazuje Total Commander, preto v zozname prenosov appky nie je."""


def device_names(devices: list[dict]) -> dict[str, dict]:
    """Mená zariadení ako priečinky: platné vo Windows a každé iné, aj keď sa dve zariadenia volajú rovnako."""
    out: dict[str, dict] = {}
    used = set()
    for d in sorted(devices, key=lambda d: d["fp"]):
        base = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", d["name"]).strip().rstrip(". ") or tr("Zariadenie")
        name, n = base, 1
        while name.lower() in used:
            n += 1
            name = f"{base} ({n})"
        used.add(name.lower())
        out[name] = d
    return out


class Session:
    """Jedno spojenie s pluginom. Medzi súbormi si necháva otvorené spojenie so zariadením, aby malé súbory išli rýchlo."""
    FRESH = 3.0                                 # ako dlho platí prečítaný zoznam priečinka

    def __init__(self, server: "Server", pipe: Pipe):
        self.server, self.pipe = server, pipe
        self.wire, self.wire_fp = None, ""

    @property
    def node(self):
        node = self.server.node()
        if node is None:                        # zastavený uzol by sa von pripojil aj tak
            raise FastError("off")
        return node

    def run(self) -> None:
        try:
            while not self.server.quit:
                req = self.pipe.request()
                try:
                    fn = self.OPS.get(req[1]) if req[0] == "1" and len(req) > 1 else None
                    if not fn or fn.__code__.co_argcount != len(req) - 1:
                        raise FastError("unsupported")
                    out = fn(self, *req[2:])
                    head, tail = out if isinstance(out, tuple) else (out or [], None)
                    answer = pack("ok", *head) + (struct.pack("<I", len(tail)) + tail if tail is not None else b"")
                except FastError as e:
                    answer = pack("err", e.code, tr(ERRORS.get(e.code, ERRORS["io"])))
                except OSError as e:
                    code = fast.error_code(e)
                    answer = pack("err", code, tr(ERRORS.get(code, ERRORS["io"])))
                self.pipe.write(answer)
        except EOFError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("Total Commander")
        finally:
            self._drop()
            self.server.sessions.discard(self)
            self.pipe.close()

    # -- cesty
    def _where(self, path: str, least: int) -> tuple[str, str]:
        """/zariadenie/a/b -> (odtlačok, „a/b“); `least` je najmenší počet častí za zariadením."""
        device, _, rest = path.strip("/").partition("/")
        d = device_names(self.node.paired()).get(device)
        if not d:
            raise FastError("device")
        if len(fast.split_path(rest)) < least:
            raise FastError("denied")
        return d["fp"], rest

    def _list(self, fp: str, path: str, fresh: bool = False) -> list[dict]:
        cache, now = self.server.cache, time.monotonic()
        old = cache.get((fp, path))
        if old and not fresh and now - old[0] < self.FRESH:
            return old[1]
        items = self.node.list(fp, path)
        if len(cache) > 50:
            cache.clear()
        cache[fp, path] = (now, items)
        return items

    def _entry(self, fp: str, path: str, fresh: bool = False) -> dict | None:
        """Položka na druhej strane; veľkosť písmen nerozhoduje ako vo Windows."""
        folder, _, name = path.rpartition("/")
        items = self._list(fp, folder, fresh)
        return next((i for i in items if i["name"] == name), None) or \
            next((i for i in items if i["name"].lower() == name.lower()), None)

    def _touched(self, fp: str, *paths: str) -> None:
        for path in paths:
            self.server.cache.pop((fp, path.rpartition("/")[0]), None)

    # -- prezeranie
    def devices(self):
        return [x for name, d in device_names(self.node.paired()).items() for x in (name, int(d["online"]), d["kind"])]

    def list(self, path: str):
        fp, rest = self._where(path, 0)
        out = []
        for i in self._list(fp, rest, fresh=True):
            if i["name"].lower() == ".wfs-sync":        # staré verzie zo synchronizácie
                continue
            out += ["d" if i["dir"] else "f", i.get("size", 0), i.get("mtime", 0), i["name"]]
        return out

    # -- zmeny
    def mkdir(self, path: str):
        fp, rest = self._where(path, 2)
        self.node.mkdir(fp, rest)
        self._touched(fp, rest)

    def delete(self, path: str):
        """Len súbor. Priečinok by zariadenie zmazalo aj s obsahom."""
        fp, rest = self._where(path, 2)
        entry = self._entry(fp, rest, fresh=True)
        if not entry:
            raise FastError("notfound")
        if entry["dir"]:
            raise FastError("denied")
        self.node.delete(fp, rest)
        self._touched(fp, rest)

    def rmdir(self, path: str):
        """Len prázdny priečinok. Čo v ňom Total Commander nezmazal, to sa nesmie stratiť spolu s ním."""
        fp, rest = self._where(path, 2)
        node, bad = self.node, []
        if node._request(fp, {"op": "list", "path": rest}, read=lambda w, end: node._read_items(w, end, bad=bad)) or bad:
            raise FastError("notempty")
        node.delete(fp, rest)
        self._touched(fp, rest)
        self.server.cache.pop((fp, rest), None)

    def rename(self, old: str, new: str, replace: str):
        fp, a = self._where(old, 2)
        fp2, b = self._where(new, 2)
        if fp != fp2:
            raise FastError("unsupported")
        aside = ""
        try:
            there = self._entry(fp, b, fresh=True)
            if there and a.lower() != b.lower():
                if replace != "1" or there["dir"]:
                    raise FastError("exists")
                folder = b.rpartition("/")[0]
                aside = f"{folder}/{secrets.token_hex(6)}.wfs-old"      # pôvodný súbor zmizne, až keď je nový na mieste
                self.node.rename(fp, b, aside)
            try:
                self.node.rename(fp, a, b)
            except FastError:
                if aside:
                    self.node.rename(fp, aside, b)
                raise
            if aside:
                self.node.delete(fp, aside)
        finally:
            self._touched(fp, a, b)

    # -- kopírovanie
    def _drop(self) -> None:
        wire, self.wire = self.wire, None
        node = self.server.node()
        if wire and node:
            node._hang_up(wire)

    def _move(self, t: _Job, item: fast.Item) -> fast.Item:
        """Prenesie súbor a pritom hlási priebeh. Zavretá rúra prenos zruší."""
        node = self.node
        t.items, t.bytes = [item], item.size
        done, slots = threading.Event(), node._slot(t.fp)

        def work():
            attempts, held = [0], False
            try:
                while not (held := slots.acquire(timeout=0.1)):
                    if not t.active(0):
                        return
                if self.wire and (self.wire_fp != t.fp or not self.wire.quiet()):
                    self._drop()
                while item.state == "todo" and t.active(0):
                    gain = t.gain
                    try:
                        if self.wire is None:
                            self.wire, self.wire_fp = node._connect(t, 0, attempts), t.fp
                        t.wires.add(self.wire)
                        (node._get if t.direction == "down" else node._put)(t, 0, self.wire, [item])
                    except Closed:
                        self._drop()
                        if t.gain != gain:
                            attempts[0] = 0
                        elif attempts[0] >= len(node.WAITS):
                            t.end(item, "error", "offline")
                        else:
                            time.sleep(0.05)
                            attempts[0] += 1
            except fast.Stop as e:
                t.end(item, "error", e.code)
                self._drop()
            except Exception:  # noqa: BLE001
                log.exception("Total Commander")
                t.end(item, "error", "io")
                self._drop()
            finally:
                if held:
                    slots.release()
                done.set()
        worker = threading.Thread(target=work, daemon=True, name="commander-copy")
        worker.start()
        try:
            while not done.wait(0.1):
                self.pipe.write(pack("p", item.got, item.size))
        except EOFError:
            node._finish(t, 0, "cancelled")
            t.abort()
            done.wait(20)
            raise
        if item.state == "error":
            raise FastError(item.code or "io")
        return item

    def get(self, path: str, local: str, replace: str):
        fp, rest = self._where(path, 1)
        if not ntpath.isabs(local):
            raise FastError("badpath")
        entry = self._entry(fp, rest)
        if not entry or entry["dir"]:
            raise FastError("notfound")
        target = fast._long(local)
        if os.path.lexists(target) and replace != "1":
            raise FastError("exists")
        t = _Job(fp, "down", ([], ""))
        stage = f"{ntpath.dirname(target)}\\{secrets.token_hex(6)}.wfs-new"      # cieľ sa zmení, až keď je súbor celý
        item = fast.Item(rest, stage, entry["size"], entry["mtime"])
        try:
            self._move(t, item)
            (os.replace if replace == "1" else os.rename)(stage, target)
        finally:
            fast._unlink(stage)
            part = self.node._local_part(t, item)
            if self.node._claim(part, t):
                fast._unlink(part)
                self.node._release(part, t)

    def put(self, local: str, path: str, replace: str):
        fp, rest = self._where(path, 2)
        if not ntpath.isabs(local):
            raise FastError("badpath")
        source = fast._long(local)
        st = os.stat(source)
        if not stat.S_ISREG(st.st_mode):
            raise FastError("denied")
        try:
            there = self._entry(fp, rest)
        except FastError as e:
            if e.code != "notfound":            # priečinok ešte nie je, založí ho samo kopírovanie
                raise
            there = None
        if there and (there["dir"] or replace != "1"):
            raise FastError("exists")
        if there:                               # prepísať treba ten súbor, ktorý tam je, aj s jeho veľkosťou písmen
            rest = f"{rest.rpartition('/')[0]}/{there['name']}"
        item = self._move(_Job(fp, "up", ([], rest.rpartition("/")[0])), fast.Item(rest, source, st.st_size, fast._mtime(st)))
        old = self.server.cache.get((fp, rest.rpartition("/")[0]))
        if old and not there:                   # pri tisícoch súborov sa priečinok nemusí po každom čítať znova
            old[1].append({"name": rest.rpartition("/")[2], "dir": False, "size": item.size, "mtime": item.mtime})

    def thumb(self, path: str, longest: str):
        fp, rest = self._where(path, 2)
        from PIL import Image
        size = min(512, max(64, int(longest))) if longest.isdecimal() and len(longest) < 6 else 256
        im = Image.open(io.BytesIO(self.node.thumb(fp, rest, size)), formats=["JPEG"])
        if max(im.size) > 1024:
            raise FastError("io")
        im = im.convert("RGB")
        return list(im.size), im.tobytes("raw", "BGRX")

    OPS = {"devices": devices, "list": list, "mkdir": mkdir, "delete": delete, "rmdir": rmdir, "rename": rename,
           "get": get, "put": put, "thumb": thumb}


# --------------------------------------------------------------------------- server
class Server:
    def __init__(self, node, name: str | None = None):
        """`node` vráti práve používaný FastNode alebo None."""
        self.node, self.name = node, name or pipe_name()
        self.cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
        self.sessions: set[Session] = set()
        self.quit = False

    def start(self) -> bool:
        try:
            first = self._create(True)
        except OSError as e:                    # meno už niekto drží; za appku sa vydávať nesmie ani my nesmieme ísť k nemu
            log.warning("Spojenie s Total Commanderom sa nedá otvoriť: %s", e)
            return False
        threading.Thread(target=self._serve, args=(first,), daemon=True, name="commander").start()
        return True

    def _create(self, first: bool) -> int:
        descriptor = ctypes.c_void_p()
        sid = user_sid()
        sddl = f"O:{sid}D:P(D;;GA;;;NU)(A;;GA;;;{sid})"      # podľa vlastníka plugin spozná, že je naša
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            security = _Security(ctypes.sizeof(_Security), descriptor, False)
            handle = kernel32.CreateNamedPipeW(self.name, 3 | (0x80000 if first else 0),      # obojsmerne, prvá inštancia
                                               8, 32, 65536, 65536, 0, ctypes.byref(security))   # nie zo siete
            if handle in (None, INVALID):
                raise ctypes.WinError(ctypes.get_last_error())
            return handle
        finally:
            kernel32.LocalFree(descriptor)

    def _serve(self, handle: int) -> None:
        while True:
            ok = kernel32.ConnectNamedPipe(handle, None) or ctypes.get_last_error() == 535     # už pripojený
            if self.quit:
                kernel32.CloseHandle(handle)
                return
            following = None
            while following is None and not self.quit:
                try:
                    following = self._create(False)
                except OSError:                 # všetky inštancie sú obsadené
                    time.sleep(0.2)
            if ok:
                session = Session(self, Pipe(handle))
                self.sessions.add(session)
                threading.Thread(target=session.run, daemon=True, name="commander-session").start()
            else:
                kernel32.CloseHandle(handle)
            if following is None:
                return
            handle = following

    def stop(self) -> None:
        self.quit = True
        for session in list(self.sessions):
            session.pipe.cancel()
        try:
            open(self.name, "r+b", buffering=0).close()        # zobudí čakanie na pripojenie
        except OSError:
            pass
