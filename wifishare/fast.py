"""Rýchly šifrovaný režim medzi dvoma zariadeniami s WiFi Share. Pravidlá sú v PROTOCOL.md.

Každé spojenie obsluhuje vlastné vlákno a na sokete čaká len ono. Zo spojenia číta a píše vždy len
jeho vlákno, ostatné ho môžu iba prerušiť cez Wire.abort().
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import ctypes
import errno
import functools
import hashlib
import hmac
import io
import ipaddress
import itertools
import json
import logging
import msvcrt
import ntpath
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import struct
import threading
import time
import unicodedata
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import identity
import lang
import mdns
from lang import tr

log = logging.getLogger("wifishare")

PORT = 2122
KIND = "windows"
KINDS = ("windows", "android")
THEMES = ("royal", "midnight", "lagoon", "forest", "dusk", "graphite")
BACKGROUNDS = ("none", "dots", "waves", "veil")
CODES = ("unpaired", "denied", "notfound", "exists", "badpath", "badrequest", "busy", "rejected", "timeout", "io",
         "nospace", "changed")
CAN = ("note", "thumb", "find", "qr")   # čo vieme navyše; druhej strane to povie hello

JSON, DATA = 0x4A, 0x44
SLICE = 0.2                         # s; po tomto čase si čakajúce vlákno všimne, že má skončiť
MAX_FRAME = 1 << 20
CHUNK = 256 * 1024
MAX_ITEMS, MAX_FILES, MAX_TOTAL = 500, 1000, 200_000
MAX_INT = 2 ** 63 - 1
MAX_NOTE, MAX_TEXT, MAX_FOUND = 65536, 100, 500
THUMB_BYTES, THUMB_FILE, THUMB_PIXELS = 256 * 1024, 100 << 20, 100_000_000


class FastError(Exception):
    """Kód z protokolu, k nim navyše „offline“ (nedá sa pripojiť), „mismatch“ (na adrese je iné zariadenie)
    a „unsupported“ (druhé zariadenie to nevie)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Fatal(FastError):
    """Chyba, po ktorej sa spojenie zavrie."""


class Closed(Exception):
    """Spojenie skončilo alebo druhá strana porušila protokol."""

    def __init__(self, why: str, refused: bool = False):
        super().__init__(why)
        self.refused = refused          # druhá strana odmietla náš certifikát


def clean_name(name) -> str:
    if not isinstance(name, str):
        return ""
    bad = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"        # otáčajú smer textu
    name = "".join(c for c in name if unicodedata.category(c) not in ("Cc", "Cs") and c not in bad)
    return name[:40].strip()


def _seen_port(msg: dict) -> dict:
    """Port servera druhej strany z hello, ak je platný."""
    port = msg.get("port")
    return {"seen_port": port} if _is_int(port, 1, 65535) else {}


def _abilities(value) -> list[str]:
    """Zoznam `can` od druhej strany. Čo nepoznáme, vynechá."""
    return [c for c in CAN if isinstance(value, list) and c in value]


def shown_name(instance: str, txt: dict) -> str:
    """Meno z mDNS. Windows mená s diakritikou vracia malými písmenami, preto je pôvodné aj v TXT ako
    `n` (base64url z UTF-8). Je to len pomôcka na zobrazenie: iné meno než v zázname neplatí."""
    n = txt.get("n", "")
    try:
        name = clean_name(base64.urlsafe_b64decode(n + "=" * (-len(n) % 4)).decode())
    except ValueError:
        name = ""
    if name and instance.lower().startswith(name.lower()):
        return name + instance[len(name):]          # „ (1)“, ak ho pri zhode mien pridal Windows
    return clean_name(instance)


def files_text(n: int) -> str:
    return lang.files(n)


def pair_commit(na: bytes) -> str:
    return hashlib.sha256(b"wfs-commit" + na).hexdigest()


def pair_code(fp_a: str, fp_b: str, na: bytes, nb: bytes) -> str:
    digest = hashlib.sha256(b"wfs-code" + bytes.fromhex(fp_a) + bytes.fromhex(fp_b) + na + nb).digest()
    return f"{int.from_bytes(digest[:8]) % 1_000_000:06d}"


def qr_proof(secret: bytes, fp_a: str, fp_b: str) -> str:
    return hmac.digest(secret, b"wfs-qr" + bytes.fromhex(fp_a) + bytes.fromhex(fp_b), "sha256").hex()


def note_text(text) -> str:
    """Text správy bez riadiacich znakov; riadky a tabulátory ostanú."""
    if isinstance(text, str):
        text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)
        try:
            if 1 <= len(text.encode()) <= MAX_NOTE:
                return text
        except UnicodeEncodeError:              # osamelá polovica znaku sa v UTF-8 poslať nedá
            pass
    raise FastError("badrequest")


def fold(text: str) -> str:
    """Podoba na hľadanie: bez veľkých písmen a diakritiky."""
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def part_name(fp: str, target: str, size: int, mtime: int) -> str:
    return f".wfs-{hashlib.sha256(f'{fp}\n{target}\n{size}\n{mtime}'.encode()).hexdigest()[:16]}.part"


# --------------------------------------------------------------------------- cesty
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]')
_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³]) *(\..*)?", re.I | re.S)
_PARTIAL = re.compile(r"\.wfs-.*\.part", re.I | re.S)
_SURROGATE = 0x20000000             # značka „meno je odkaz inam“: symlink, junction, pripojený disk
_CLOUD = 0x441000                   # OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS: obsah na disku nie je


def good_part(part: str) -> bool:
    try:
        size = len(part.encode())
    except UnicodeEncodeError:
        return False
    return bool(part) and size <= 255 and part[-1] not in ". " and not _FORBIDDEN.search(part) \
        and not _RESERVED.fullmatch(part) and not _PARTIAL.fullmatch(part)


def split_path(path) -> list[str]:
    if not isinstance(path, str):
        raise FastError("badrequest")
    parts = path.split("/") if path else []
    if len(parts) > 64 or not all(map(good_part, parts)):
        raise FastError("badpath")
    return parts


def _long(path: str) -> str:
    """Cesta, ktorú Windows neskracuje ani neupravuje (bez limitu 260 znakov, bez mien ako NUL)."""
    if path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def _inside(path: str, base: str) -> bool:
    path, base = os.path.normcase(path).rstrip("\\"), os.path.normcase(base).rstrip("\\")
    return path == base or path.startswith(base + "\\")


def _is_link(st: os.stat_result) -> bool:
    return bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and st.st_reparse_tag & _SURROGATE)


def _mtime(st: os.stat_result) -> int:
    return st.st_mtime_ns // 10 ** 9


def _is_int(value, low: int = 0, high: int = MAX_INT) -> bool:
    return type(value) is int and low <= value <= high


@dataclass(frozen=True)
class Root:
    """Zdieľaný priečinok, alebo cieľ sťahovania."""
    name: str
    path: str           # ako ju zadal používateľ
    base: str           # skutočná cesta po rozbalení odkazov
    mode: str = "full"
    private: str = ""   # priečinok appky s kľúčom; ten sa nezdieľa, ani keď je vnútri

    def join(self, parts: list[str]) -> str:
        return self.base.rstrip("\\") + "\\" + "\\".join(parts) if parts else self.base

    def locate(self, parts: list[str], known: set[str]) -> str:
        """Cesta na disku. Priečinok nad cieľom musí aj po rozbalení odkazov ležať vnútri.
        `known` sú priečinky, ktoré už táto požiadavka overila."""
        full = self.join(parts)
        if self.hidden(full):
            raise FastError("notfound")
        for i, part in enumerate(parts):
            if "~" in part and _alias(self.join(parts[:i + 1]), part):
                raise FastError("badpath")
        parent = self.join(parts[:-1])
        if len(parts) > 1 and parent not in known:
            self._verify(os.path.realpath(parent))
            known.add(parent)
        return full

    def hidden(self, full: str) -> bool:
        return bool(self.private) and _inside(full, self.private)

    def _verify(self, real: str) -> None:
        if not _inside(real, self.base):
            raise FastError("badpath")
        if self.hidden(real):
            raise FastError("notfound")

    def stat(self, full: str) -> os.stat_result:
        """Vlastnosti cieľa. Odkaz smie viesť len dovnútra."""
        st = os.lstat(full)
        if _is_link(st):
            self._verify(os.path.realpath(full, strict=True))
            st = os.stat(full)
        return st


def make_root(name: str, path: str, mode: str = "full", private: str = "") -> Root:
    return Root(name, path, os.path.realpath(_long(path)), mode, private)


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
kernel32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]


def _alias(full: str, part: str) -> bool:
    """Je časť cesty krátkym menom 8.3 (PROGRA~1) niečoho, čo sa volá inak?"""
    buffer = ctypes.create_unicode_buffer(32768)
    n = kernel32.GetLongPathNameW(full, buffer, len(buffer))
    return bool(n) and os.path.normcase(ntpath.basename(buffer.value)) != os.path.normcase(part)


def error_code(e: OSError) -> str:
    if e.errno == errno.ENOSPC or e.winerror in (39, 112):
        return "nospace"
    if isinstance(e, FileExistsError):
        return "exists"
    if e.winerror in (123, 206):                    # neplatné alebo pridlhé meno
        return "badpath"
    return "notfound" if isinstance(e, (FileNotFoundError, NotADirectoryError)) else "io"


class Part:
    """Rozpracovaný súbor. Zápis, čas aj premenovanie idú cez jedno otvorenie: Defender kontroluje
    každé zatvorenie, takže pri malých súboroch je to dvakrát rýchlejšie."""

    def __init__(self, path: str, offset: int):
        handle = kernel32.CreateFileW(path, 0x40010080, 1, None, 4, 0x80, None)     # zápis + premenovanie, OPEN_ALWAYS
        if handle in (None, wintypes.HANDLE(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        self.path, self.handle = path, handle
        self.fd: int | None = msvcrt.open_osfhandle(handle, os.O_BINARY)
        try:
            if os.lseek(self.fd, 0, os.SEEK_END) != offset:
                os.ftruncate(self.fd, offset)
                os.lseek(self.fd, offset, os.SEEK_SET)
        except OSError:
            self.close()
            raise

    def write(self, data: memoryview) -> None:
        while data:
            data = data[os.write(self.fd, data):]

    def finish(self, target: str, mtime: int, replace: bool) -> None:
        """Nastaví čas a premenuje na cieľ. Bez `replace` nikdy nič neprepíše, ani v súbehu."""
        when = ctypes.c_int64((mtime + 11644473600) * 10 ** 7)
        if not kernel32.SetFileTime(self.handle, None, None, ctypes.byref(when)):
            raise ctypes.WinError(ctypes.get_last_error())
        name = target.encode("utf-16-le")
        info = struct.pack("<IxxxxQI", replace, 0, len(name)) + name + b"\0\0"      # FILE_RENAME_INFO
        if kernel32.SetFileInformationByHandle(self.handle, 3, info, len(info)):
            self.close()
            return
        e = ctypes.get_last_error()
        if e not in (1, 50, 87):                    # súborový systém to nevie: po starom
            raise ctypes.WinError(e)
        self.close()
        (os.replace if replace else os.rename)(self.path, target)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def leave(self) -> None:
        """Zatvorí rozpracovaný súbor a nechá ho na pokračovanie."""
        if self.fd is not None:
            empty = os.fstat(self.fd).st_size == 0
            self.close()
            if empty:
                _unlink(self.path)

    def discard(self) -> None:
        self.close()
        _unlink(self.path)


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _part_size(path: str, size: int) -> int:
    """Koľko už je hotové. Dlhší súbor, než má byť, zahodí."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if stat.S_ISREG(st.st_mode) and not _is_link(st) and st.st_size <= size:
        return st.st_size
    _unlink(path)
    return 0


def _remove(path: str, alive) -> None:
    """Zmaže súbor alebo celý priečinok. Z odkazu zmaže len odkaz."""
    st = os.lstat(path)
    folder = bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
    if folder and not _is_link(st):
        with os.scandir(path) as it:
            names = [e.name for e in it]
        for name in names:
            if not alive():
                raise Closed("koniec")
            _remove(path.rstrip("\\") + "\\" + name, alive)
    if st.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY and not _is_link(st):
        os.chmod(path, stat.S_IWRITE)
    (os.rmdir if folder else os.unlink)(path)


# --------------------------------------------------------------------------- náhľady
_HUGE = threading.Lock()            # rozbalený veľký obrázok má stovky MB, preto idú po jednom


@functools.cache
def _pillow():
    """Pillow, alebo None. Načíta sa až pri prvom spojení a bez neho sa len neohlasujú náhľady."""
    try:
        from PIL import Image, ImageOps
    except Exception:  # noqa: BLE001           (chýba, alebo sa nedá načítať jeho knižnica)
        return None
    Image.MAX_IMAGE_PIXELS = THUMB_PIXELS // 2  # Pillow odmietne obrázok od dvojnásobku, ešte pred rozbalením
    return Image, ImageOps


def make_thumb(file, longest: int) -> bytes:
    """Malý JPEG z otvoreného súboru. Vyhodí čokoľvek, čo vyhodí Pillow, keď to obrázok nie je."""
    Image, ImageOps = _pillow()
    # Len bežné formáty: ostatné čítačky sú zbytočné riziko a EPS by dokonca spúšťal Ghostscript.
    with Image.open(file, formats=("JPEG", "PNG", "WEBP", "GIF", "BMP")) as im, \
            _HUGE if im.width * im.height > 16_000_000 else contextlib.nullcontext():
        if im.mode in ("1", "P", "PA"):         # indexy farieb sa pri zmenšovaní nedajú spriemerovať
            im = im.convert("RGBA")
        im.thumbnail((longest, longest))
        im = ImageOps.exif_transpose(im)
        if im.mode.startswith("I;16"):
            im = im.point(lambda v: v / 256)
        im = im.convert("RGBA")
        clean = Image.new("RGB", im.size, "white")      # nový obrázok, aby neprešli údaje o mieste a prístroji
        clean.paste(im, mask=im.getchannel("A"))
    for quality in (82, 65, 45, 25):
        out = io.BytesIO()
        clean.save(out, "JPEG", quality=quality)
        if out.tell() <= THUMB_BYTES:
            break
    return out.getvalue()


# --------------------------------------------------------------------------- spojenie
class Wire:
    """Rámce nad TLS. Malé rámce sa zbierajú a odchádzajú jedným zápisom."""

    IN = CHUNK + 5 + 32 * 1024
    OUT = CHUNK + 5 + 64 * 1024

    def __init__(self, sock: ssl.SSLSocket, idle: float):
        self.sock, self.idle = sock, idle
        self.limit = float("inf")               # dokedy smie spojenie žiť
        self.buf = bytearray(self.IN)
        self.view = memoryview(self.buf)
        self.start = self.end = 0
        self.out = bytearray(self.OUT)
        self.oview = memoryview(self.out)
        self.olen = 0
        self.heard = time.monotonic()
        self.fp: str | None = None
        self.can: list[str] = []                # čo druhá strana ohlásila v hello
        self.aborted = False

    def _io(self, call, deadline: float) -> int:
        """Zavolá recv_into alebo send. Čaká po kúskoch, lebo čakanie na sokete vo Windows
        z iného vlákna bezpečne prerušiť nejde: shutdown() ho nezobudí a close() by uvoľnil jeho číslo."""
        deadline = min(deadline, self.limit)
        while not self.aborted:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Closed("timeout")
            try:
                self.sock.settimeout(min(left, SLICE))
                return call()
            except TimeoutError:
                continue
            except ssl.SSLError as e:
                raise Closed(str(e), refused="ALERT" in (e.reason or "").upper()) from None
            except (OSError, ValueError) as e:
                raise Closed(str(e)) from None
        raise Closed("prerušené")

    # -- čítanie
    def _more(self, deadline: float) -> None:
        if self.start == self.end:
            self.start = self.end = 0
        elif len(self.buf) - self.end < 16 * 1024:
            n = self.end - self.start
            self.view[:n] = bytes(self.view[self.start:self.end])
            self.start, self.end = 0, n
        n = self._io(lambda: self.sock.recv_into(self.view[self.end:]), deadline)
        if not n:
            raise Closed("eof")
        self.end += n
        self.heard = time.monotonic()

    def _head(self, deadline: float) -> tuple[int, int]:
        """Typ a dĺžka ďalšieho rámca. Hlavičku nechá v zásobníku."""
        while self.end - self.start < 5:
            self._more(deadline)
        kind, size = struct.unpack_from(">BI", self.buf, self.start)
        if kind not in (JSON, DATA) or not 1 <= size <= MAX_FRAME:
            raise Closed("neplatný rámec")
        return kind, size

    def read(self, timeout: float | None = None) -> dict:
        deadline = time.monotonic() + (self.idle if timeout is None else timeout)
        kind, size = self._head(deadline)
        if kind != JSON:
            raise Closed("dáta namiesto správy")
        if size + 5 > len(self.buf):
            grown = bytearray(size + 5 + 16 * 1024)
            n = self.end - self.start
            grown[:n] = self.view[self.start:self.end]
            self.buf, self.view, self.start, self.end = grown, memoryview(grown), 0, n
        while self.end - self.start < size + 5:
            self._more(deadline)
        raw = bytes(self.view[self.start + 5:self.start + 5 + size])
        self.start += 5 + size
        try:
            msg = json.loads(raw.decode())
        except (ValueError, RecursionError):
            raise Closed("neplatný JSON") from None
        if not isinstance(msg, dict):
            raise Closed("neplatný JSON")
        return msg

    def poll(self, timeout: float) -> dict | None:
        """Správa, alebo None, ak do `timeout` neprišla celá."""
        try:
            return self.read(timeout)
        except Closed as e:
            if str(e) == "timeout" and time.monotonic() < self.limit:
                return None
            raise

    def receive(self, left: int, write) -> None:
        """Prijme presne `left` bajtov dát. Pri výpadku ešte odovzdá, čo prišlo."""
        while left:
            deadline = time.monotonic() + self.idle
            kind, size = self._head(deadline)
            if kind != DATA or size > left:
                raise Closed("nečakaný rámec")
            self.start += 5
            left -= size
            while size:
                have = min(size, self.end - self.start)
                if have < size and have < CHUNK:
                    try:
                        self._more(deadline)
                    except Closed:
                        if have:
                            write(self.view[self.start:self.start + have])
                        raise
                    continue
                write(self.view[self.start:self.start + have])
                self.start += have
                size -= have

    def quiet(self) -> bool:
        """Je spojenie stále otvorené a bez nečakaných správ?"""
        try:
            self.sock.settimeout(0)
            self.sock.recv_into(self.view[self.end:])
        except ssl.SSLWantReadError:
            return self.start == self.end
        except (OSError, ValueError):
            pass
        return False

    def gone(self) -> bool:
        """Zavrela druhá strana spojenie? Pre dlhú prácu, počas ktorej sa nič neposiela. Čo prišlo, ostane."""
        if self.aborted:
            return True
        if len(self.buf) - self.end < 16 * 1024:        # poslala ďalšie požiadavky, takže čaká
            return False
        try:
            self.sock.settimeout(0)
            n = self.sock.recv_into(self.view[self.end:])
        except ssl.SSLWantReadError:
            return False
        except (OSError, ValueError):
            return True
        self.end += n
        return not n

    # -- písanie
    def put(self, msg: dict | bytes) -> None:
        raw = msg if isinstance(msg, bytes) else json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > MAX_FRAME:
            raise Closed("priveľká správa")
        if self.olen + 5 + len(raw) > self.OUT:
            self.flush()
        if 5 + len(raw) > self.OUT:
            self._send(struct.pack(">BI", JSON, len(raw)) + raw)
            return
        struct.pack_into(">BI", self.out, self.olen, JSON, len(raw))
        self.oview[self.olen + 5:self.olen + 5 + len(raw)] = raw
        self.olen += 5 + len(raw)

    def send(self, msg: dict | bytes) -> None:
        self.put(msg)
        self.flush()

    def send_file(self, file, left: int, progress) -> None:
        """Pošle presne `left` bajtov súboru; keď sa medzitým skrátil, spojenie končí."""
        while left:
            room = self.OUT - self.olen - 5
            if room < min(left, CHUNK):
                self.flush()
                continue
            n = min(left, CHUNK)
            at = self.olen + 5
            try:
                n = file.readinto(self.oview[at:at + n])
            except OSError as e:
                raise Closed(f"čítanie: {e}") from None
            if not n:
                raise Closed("súbor sa skrátil")
            struct.pack_into(">BI", self.out, self.olen, DATA, n)
            self.olen = at + n
            left -= n
            progress(n)

    def flush(self) -> None:
        if self.olen:
            n, self.olen = self.olen, 0
            self._send(self.oview[:n])

    def _send(self, data) -> None:
        data, deadline = memoryview(data), time.monotonic() + self.idle
        while data:                             # OpenSSL odošle naraz jeden záznam, najviac 16 KB
            data = data[self._io(lambda: self.sock.send(data), deadline):]

    # -- koniec
    def abort(self) -> None:
        """Preruší spojenie z ľubovoľného vlákna. Zavrie ho až vlákno, ktoré ho používa."""
        self.aborted = True
        _shutdown(self.sock)

    def close(self, polite: bool = False) -> None:
        """`polite` počká, kým si druhá strana prečíta posledné správy (inak by ich RST zahodil)."""
        if polite:
            try:
                self.flush()
                self.sock.settimeout(0)
                try:
                    self.sock.unwrap()
                except (OSError, ValueError):
                    pass
                _linger(self.sock)
            except Closed:
                pass
        self.sock.close()


def _greet(sock: ssl.SSLSocket, seconds: float, alive) -> None:
    """TLS handshake po kúskoch, z rovnakého dôvodu ako Wire._io()."""
    end = time.monotonic() + seconds
    while True:
        sock.settimeout(max(0.01, min(SLICE, end - time.monotonic())))
        try:
            return sock.do_handshake()
        except TimeoutError:
            if time.monotonic() >= end or not alive():
                raise


def _shutdown(sock: socket.socket, how: int = socket.SHUT_RDWR) -> None:
    # SSLSocket.shutdown() by popri tom vyplo šifrovanie a cudzie vlákno by písalo ďalej otvorene.
    try:
        socket.socket.shutdown(sock, how)
    except OSError:
        pass


def _linger(sock: socket.socket, wait: float = 0.5) -> None:
    _shutdown(sock, socket.SHUT_WR)
    end = time.monotonic() + wait
    try:
        while (left := end - time.monotonic()) > 0:
            sock.settimeout(left)
            if not socket.socket.recv(sock, 65536):
                return
    except (OSError, ValueError):
        pass


def _reply(wire: Wire, timeout: float | None = None) -> dict:
    msg = wire.read(timeout)
    if "err" in msg:
        raise FastError(msg["err"] if msg["err"] in CODES else "io")
    return msg


# --------------------------------------------------------------------------- párovanie
class Pairing:
    def __init__(self, name: str, kind: str, incoming: bool, ip: str):
        self.name, self.kind, self.incoming, self.ip = name, kind, incoming, ip
        self.state, self.code, self.error = "connecting", None, None
        self.decision: bool | None = None
        self.wire: Wire | None = None
        self.shown = False                      # používateľ už videl kód
        self.dropped = False

    def drop(self) -> None:
        self.dropped = True
        if self.wire:
            self.wire.abort()

    def dict(self) -> dict:
        code = f"{self.code[:3]} {self.code[3:]}" if self.code else None
        return {"name": self.name, "kind": self.kind, "incoming": self.incoming, "state": self.state, "code": code,
                "error": self.error}


# --------------------------------------------------------------------------- server
class Session:
    """Jedno prijaté spojenie."""

    def __init__(self, node: "FastNode", sock: socket.socket, ip: str):
        self.node, self.sock, self.ip = node, sock, ip
        self.wire: Wire | None = None
        self.thread: threading.Thread | None = None
        self.fp: str | None = None
        self.anonymous = False
        self.name = self.kind = ""
        self.can: list[str] = []
        self.where: dict = {"seen": ip}         # kam sa dá zavolať späť, keď mDNS nič neukáže
        self.file: str | None = None            # čo sa práve prenáša, pre okno
        self.share: str | None = None
        self.direction: str | None = None
        self.size = self.done = 0
        self.moved = 0                          # bajty súborov za celé spojenie; píše len jeho vlákno
        self.active = False
        self.at = self.left = 0.0

    def abort(self) -> None:
        if self.wire:
            self.wire.abort()
        else:
            _shutdown(self.sock)

    def alive(self) -> bool:
        return self in self.node._sessions and not self.node._closing(self)

    def run(self) -> None:
        polite = False
        try:
            if self._handshake():
                self._serve()
        except FastError as e:                  # Fatal
            polite = True
            try:
                self.wire.put({"err": e.code})
            except Closed:
                pass
        except Closed as e:
            log.debug("Spojenie z %s: %s", self.ip, e)
        except Exception:  # noqa: BLE001
            log.exception("Spojenie")
        finally:
            if self.wire:
                self.wire.close(polite)
            else:
                self.sock.close()
            self.node._ended(self)

    def _handshake(self) -> bool:
        node = self.node
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            tls = node._server_ctx.wrap_socket(self.sock, server_side=True, do_handshake_on_connect=False)
        except (OSError, ValueError):
            return False
        self.sock = tls
        try:
            _greet(tls, node.HANDSHAKE, lambda: not node._closing(self))
            der = tls.getpeercert(True)
        except (OSError, ValueError):
            _linger(tls, 0.3)                   # nech druhá strana dostane dôvod, nie len prerušenie
            return False
        self.wire = Wire(tls, node.IDLE)
        if der is None:
            self.wire.idle, self.wire.limit = node.ANON_IDLE, time.monotonic() + node.ANON_LIFE
            return node._admit(self, None)
        return node._admit(self, identity.fingerprint(der))

    def _serve(self) -> None:
        ops = {"list": self._list, "tree": self._tree, "get": self._get, "put": self._put, "mkdir": self._mkdir,
               "delete": self._delete, "rename": self._rename, "look": self._look, "note": self._note,
               "thumb": self._thumb, "find": self._search}
        greeted = False
        while True:
            msg = self.wire.read()
            op = msg.get("op")
            try:
                if self.fp and self.fp not in self.node._paired:
                    raise Fatal("unpaired")
                if op == "hello":
                    self._hello(msg)
                    greeted = True
                elif not greeted:
                    raise Fatal("badrequest")
                elif self.anonymous:
                    if op != "pair":
                        raise FastError("unpaired")
                    self.node._pair_in(self, msg)
                    return
                elif op == "unpair":
                    self.node._forget(self.fp, keep=self)
                    self.wire.put({"ok": True})
                    self.wire.close(True)
                    return
                elif isinstance(op, str) and op in ops:
                    ops[op](msg)
                else:
                    raise FastError("badrequest")
            except Fatal:
                raise
            except FastError as e:
                self.wire.put({"err": e.code})
            except OSError as e:
                self.wire.put({"err": error_code(e)})
            self.wire.flush()

    def _hello(self, msg: dict) -> None:
        if type(msg.get("v")) is not int or msg["v"] != 1:
            raise Fatal("badrequest")
        self.name = clean_name(msg.get("name")) or self.ip
        self.kind = msg["kind"] if msg.get("kind") in KINDS else ""
        self.where = {"seen": self.ip} | _seen_port(msg)
        self.can = self.wire.can = _abilities(msg.get("can"))
        out = self.node._about() | {"paired": not self.anonymous}
        if not self.anonymous:
            self.node._met(self.fp, self.name, self.kind, can=self.can, **self.where)
            if self.node.share_look:
                out["look"] = self.node._own_look()
        self.wire.put(out)

    # -- práva
    def _root(self, parts: list[str], *modes: str) -> Root:
        root = self.node._roots.get(parts[0]) if parts else None
        if parts and not root:
            raise FastError("notfound")
        if modes and (not root or root.mode not in modes):
            raise FastError("denied")
        return root

    def _check(self, root: Root) -> None:
        """Vlastník mohol medzitým zdieľanie zmeniť; vtedy sa rozbehnutý prenos nedokončí."""
        if self.node._roots.get(root.name) != root:
            raise Closed("zdieľanie sa zmenilo")

    @staticmethod
    def _find(root: Root, parts: list[str], known: set[str]) -> tuple[str, os.stat_result]:
        full = root.locate(parts, known)
        return full, root.stat(full)

    # -- zoznamy
    def _items(self, items, end: bytes = b"") -> None:
        """`end` je doplnok posledného rámca."""
        batch, size = [], 0
        for item in items:
            raw = json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode()
            if len(batch) == MAX_ITEMS or size + len(raw) + 1 > MAX_FRAME - 64:
                self.wire.send(b'{"items":[' + b",".join(batch) + b'],"more":true}')
                batch, size = [], 0
            batch.append(raw)
            size += len(raw) + 1
        self.wire.put(b'{"items":[' + b",".join(batch) + b'],"more":false' + end + b"}")

    def _entries(self, root: Root, folder: str, links: bool):
        """(meno, je priečinok, vlastnosti) po abecede, bez toho, čo sa cez protokol nedá pomenovať."""
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
        for e in entries:
            if not good_part(e.name):
                continue
            full = folder.rstrip("\\") + "\\" + e.name
            try:
                st = e.stat(follow_symlinks=False)
                if _is_link(st):
                    if not links:
                        continue
                    st = root.stat(full)
            except (OSError, FastError):
                continue
            folder_ = stat.S_ISDIR(st.st_mode)
            if not root.hidden(full) and (folder_ or stat.S_ISREG(st.st_mode)):
                yield e.name, folder_, st

    @staticmethod
    def _item(name: str, folder: bool, st: os.stat_result) -> dict:
        return {"name": name, "dir": True} if folder else \
            {"name": name, "dir": False, "size": st.st_size, "mtime": _mtime(st)}

    def _list(self, msg: dict) -> None:
        parts = split_path(msg.get("path"))
        root = self._root(parts)
        if not root:
            self._items({"name": r.name, "dir": True, "mode": r.mode} for r in self.node._roots.values()
                        if os.path.isdir(r.base))
            return
        full, st = self._find(root, parts[1:], set())
        if not stat.S_ISDIR(st.st_mode):
            raise FastError("notfound")
        self._items(self._item(*e) for e in self._entries(root, full, True))

    def _tree(self, msg: dict) -> None:
        parts = split_path(msg.get("path"))
        root = self._root(parts)
        if not root:
            raise FastError("badpath")
        full, st = self._find(root, parts[1:], set())
        if not stat.S_ISDIR(st.st_mode):
            self._items([self._item(parts[-1], False, st)])
            return

        def walk():
            stack = [(full, "", len(parts))]
            while stack:
                folder, prefix, depth = stack.pop()
                if depth == 64:
                    continue
                try:
                    entries = list(self._entries(root, folder, False))
                except OSError:                 # priečinok bez prístupu
                    continue
                for name, is_dir, st in entries:
                    yield self._item(prefix + name, is_dir, st)
                    if is_dir:
                        stack.append((folder.rstrip("\\") + "\\" + name, f"{prefix}{name}/", depth + 1))
        self._items(walk())

    def _shared(self, root: Root) -> bool:
        """Zdieľa sa to ešte? Zmena režimu čítaniu nevadí."""
        now = self.node._roots.get(root.name)
        return bool(now) and now.base == root.base

    def _search(self, msg: dict) -> None:
        text = msg.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT:
            raise FastError("badrequest")
        text, parts = fold(text), split_path(msg.get("path"))
        found: list[tuple[Root, dict]] = []
        queue: deque[tuple[Root, str, str, int]] = deque()
        only = self._root(parts)
        if only:
            full, st = self._find(only, parts[1:], set())
            if stat.S_ISDIR(st.st_mode):
                queue.append((only, full, "", len(parts)))
            elif text in fold(parts[-1]):       # súbor je sám sebe jedinou položkou, ako pri tree
                found.append((only, self._item(parts[-1], False, st)))
        for root in () if only else list(self.node._roots.values()):
            try:
                full, st = self._find(root, [], set())
            except (OSError, FastError):        # odpojený disk
                continue
            if text in fold(root.name):
                found.append((root, self._item(root.name, True, st)))
            queue.append((root, full, f"{root.name}/", 1))
        end, look = time.monotonic() + self.node.FIND_TIME, 0.0

        def late() -> bool:
            nonlocal look
            now = time.monotonic()
            if now >= look:                     # výsledky idú až na konci, takže koniec spojenia treba zisťovať
                look = now + 0.25
                if self.wire.gone() or not self.alive():
                    raise Closed("koniec")
            return now >= end
        cut = False
        while queue and not cut:                # po vrstvách: čo je plytko, je skôr a zmestí sa
            root, folder, prefix, depth = queue.popleft()
            cut = late()
            if cut or depth == 64 or not self._shared(root):
                continue
            try:
                for name, is_dir, st in self._entries(root, folder, False):
                    if text in fold(name):
                        found.append((root, self._item(prefix + name, is_dir, st)))
                    if cut := len(found) >= MAX_FOUND or late():
                        break
                    if is_dir:
                        queue.append((root, folder.rstrip("\\") + "\\" + name, f"{prefix}{name}/", depth + 1))
            except OSError:                     # priečinok bez prístupu
                continue
        if only and not self._shared(only):
            raise FastError("notfound")
        self._items((item for root, item in found if self._shared(root)), b',"cut":true' if cut else b"")

    # -- správy a náhľady
    def _note(self, msg: dict) -> None:
        text = note_text(msg.get("text"))
        if not self.node._note_allowed(self.fp):
            raise FastError("busy")
        self.node._emit("note", {"fp": self.fp, "name": self.name, "text": text})
        self.node._activity("note", tr("{0}: prišiel text", self.name))      # obsah do záznamu nepatrí
        self.wire.put({"ok": True})

    def _thumb(self, msg: dict) -> None:
        if not _pillow() or not _is_int(msg.get("max"), 64, 512):
            raise FastError("badrequest")
        parts = split_path(msg.get("path"))
        root = self._root(parts)
        if len(parts) < 2:
            raise FastError("notfound")
        if not self.node._thumb_begin(self.fp):
            raise FastError("busy")
        try:
            full, st = self._find(root, parts[1:], set())
            # Súbor, ktorý je len v cloude, by čítanie začalo sťahovať, a to pre celý prezeraný priečinok.
            if not stat.S_ISREG(st.st_mode) or st.st_file_attributes & _CLOUD:
                raise FastError("notfound")
            with open(full, "rb") as file:
                if os.fstat(file.fileno()).st_size > THUMB_FILE:
                    raise FastError("notfound")
                data = make_thumb(file, msg["max"])
        except FastError:
            raise
        except Exception as e:  # noqa: BLE001  (poškodený obrázok vie v Pillow vyvolať hocičo)
            log.debug("Náhľad: %s", type(e).__name__)
            raise FastError("notfound") from None
        finally:
            self.node._thumb_end(self.fp)
        if not self._shared(root) or len(data) > THUMB_BYTES:
            raise FastError("notfound")
        self.wire.put({"size": len(data)})
        self.wire.send_file(io.BytesIO(data), len(data), lambda n: None)
        self.wire.put({"done": True})

    # -- prenosy
    def _show(self, root: Root, name: str, direction: str, size: int, done: int) -> None:
        self.share, self.file, self.direction = root.path, name, direction
        self.size, self.done, self.active, self.at = size, done, True, time.monotonic()

    def _count(self, n: int) -> None:
        self.done += n
        self.moved += n
        self.at = time.monotonic()

    def _rest(self) -> None:
        self.active, self.at = False, time.monotonic()

    def _files(self, msg: dict) -> list:
        files = msg.get("files")
        if not isinstance(files, list) or len(files) > MAX_FILES or not all(isinstance(f, dict) for f in files):
            raise FastError("badrequest")
        return files

    def _get(self, msg: dict) -> None:
        files = self._files(msg)
        for f in files:
            if not isinstance(f.get("path"), str) or not all(type(f.get(k)) is int for k in ("offset", "size", "mtime")):
                raise FastError("badrequest")
        known: dict[str, set] = {}
        sent = []
        try:
            for i, f in enumerate(files):
                try:
                    parts = split_path(f["path"])
                    root = self._root(parts)
                    if len(parts) < 2:
                        raise FastError("notfound")
                    full, st = self._find(root, parts[1:], known.setdefault(root.name, set()))
                    if not stat.S_ISREG(st.st_mode):
                        raise FastError("notfound")
                    file = open(full, "rb", buffering=0)
                except FastError as e:
                    self.wire.put({"f": i, "err": e.code})
                    continue
                except OSError:
                    self.wire.put({"f": i, "err": "notfound"})
                    continue
                with file:
                    st = os.fstat(file.fileno())
                    size, mtime, offset = st.st_size, _mtime(st), f["offset"]
                    if (size, mtime) != (f["size"], f["mtime"]) or not 0 <= offset <= size:
                        offset = 0
                    if offset:
                        file.seek(offset)
                    self._show(root, parts[-1], "down", size, offset)
                    self.wire.put({"f": i, "offset": offset, "size": size, "mtime": mtime})

                    def progress(n, root=root):
                        self._count(n)
                        self._check(root)
                    self.wire.send_file(file, size - offset, progress)
                sent.append(f["path"])
            self.wire.put({"done": True})
            self.wire.flush()
        finally:
            self._rest()
            self._report("down", sent)

    def _report(self, kind: str, paths: list[str]) -> None:
        if paths:
            arrow = "↓" if kind == "down" else "↑"
            text = paths[0] if len(paths) == 1 else f"{paths[0].rpartition('/')[0]}, {files_text(len(paths))}"
            self.node._activity(kind, f"{arrow} {text}")

    def _put(self, msg: dict) -> None:
        files, base = self._files(msg), split_path(msg.get("dir"))
        for f in files:
            if not _is_int(f.get("size")) or not _is_int(f.get("mtime"), -11644473600, 253402300799):
                raise FastError("badrequest")
        root = self._root(base, "upload", "full")
        need, skip, deny, plan, known, targets = [], [], [], [], set(), set()
        free = None
        got, failed = [], []
        try:
            for i, f in enumerate(files):
                try:
                    parts = split_path(f.get("p"))
                    if not parts or len(base) + len(parts) > 64:
                        raise FastError("badpath")
                    full = root.locate(base[1:] + parts, known)
                    key = os.path.normcase(full)
                    if key in targets:          # A.txt a a.txt je vo Windows ten istý súbor
                        raise FastError("exists")
                    targets.add(key)
                    try:
                        st = os.lstat(full)
                    except (FileNotFoundError, NotADirectoryError):
                        st = None
                    if st:
                        if stat.S_ISREG(st.st_mode) and not _is_link(st) \
                                and (st.st_size, _mtime(st)) == (f["size"], f["mtime"]):
                            skip.append(i)
                            continue
                        if root.mode != "full" or stat.S_ISDIR(st.st_mode) \
                                or st.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                            raise FastError("exists")
                    path = "/".join(base + parts)
                    part = f"{ntpath.dirname(full)}\\{part_name(self.fp, path, f['size'], f['mtime'])}"
                    if not self.node._claim(part, self):
                        raise FastError("busy")
                    plan.append((i, part, full, path, f))
                    offset = _part_size(part, f["size"])
                    if free is None:
                        free = _free_space(root.base)
                    free -= f["size"] - offset
                    if free < 0:
                        free += f["size"] - offset
                        plan.pop()
                        self.node._release(part, self)
                        raise FastError("nospace")
                    need.append([i, offset])
                except FastError as e:
                    deny.append([i, e.code])
                except OSError as e:
                    deny.append([i, error_code(e)])
            self.wire.send({"need": need, "skip": skip, "deny": deny})
            made: set[str] = set()
            for (i, part, full, path, f), (_, offset) in zip(plan, need):
                head = self.wire.read()
                if head.get("f") != i or type(head["f"]) is not int:
                    raise Fatal("badrequest")
                self._show(root, path.rpartition("/")[2], "up", f["size"], offset)
                code = self._store(root, part, full, f["size"], f["mtime"], offset, made)
                if code:
                    failed.append([i, code])
                else:
                    got.append(path)
                self.node._release(part, self)
            self.wire.put({"done": True, "failed": failed})
            self.wire.flush()
        finally:
            for _, part, *_ in plan:
                self.node._release(part, self)
            self._rest()
            self._report("up", got)

    def _store(self, root: Root, part: str, full: str, size: int, mtime: int, offset: int, made: set) -> str | None:
        """Prijme jeden súbor. Pri chybe disku dočíta dáta naprázdno a vráti kód."""
        out, code = None, None
        try:
            folder = ntpath.dirname(full)
            if folder not in made:
                os.makedirs(folder, exist_ok=True)
                made.add(folder)
            out = Part(part, offset)
        except OSError as e:
            code = "io" if isinstance(e, (FileNotFoundError, NotADirectoryError)) else error_code(e)

        def write(data):
            nonlocal code
            self._check(root)
            if not code:
                try:
                    out.write(data)
                except OSError as e:
                    code = error_code(e)
                    out.discard()
            self._count(len(data))
        try:
            self.wire.receive(size - offset, write)
            if not code:
                self._check(root)
                try:
                    out.finish(full, mtime, root.mode == "full")
                except OSError as e:
                    code = error_code(e)
                    out.discard()
        finally:
            if out:
                out.leave()
        return code

    # -- zmeny
    def _mkdir(self, msg: dict) -> None:
        parts = split_path(msg.get("path"))
        root = self._root(parts, "upload", "full")
        if len(parts) == 1:
            raise FastError("exists")
        os.mkdir(root.locate(parts[1:], set()))
        self.wire.put({"ok": True})

    def _own(self, parts: list[str]) -> str:
        """Cieľ mazania alebo premenovania. Nesmie to byť zdieľaný priečinok ani priečinok, v ktorom nejaký je."""
        root = self._root(parts, "full")
        if len(parts) < 2:
            raise FastError("denied")
        full = root.locate(parts[1:], set())
        real = ntpath.join(os.path.realpath(ntpath.dirname(full)), ntpath.basename(full))
        if any(_inside(r.base, real) for r in self.node._roots.values()) \
                or _inside(self.node._private, real):
            raise FastError("denied")
        return full

    def _delete(self, msg: dict) -> None:
        full = self._own(split_path(msg.get("path")))
        os.lstat(full)
        _remove(full, self.alive)
        self.node._activity("blocked", tr("{0}: zmazané {1}", self.name, msg["path"]))
        self.wire.put({"ok": True})

    def _rename(self, msg: dict) -> None:
        source, target = self._own(split_path(msg.get("path"))), self._own(split_path(msg.get("to")))
        if _inside(target, source) and os.path.normcase(target) != os.path.normcase(source):
            raise FastError("badpath")
        os.lstat(source)
        os.rename(source, target)               # vo Windows nikdy neprepíše
        self.wire.put({"ok": True})

    def _look(self, msg: dict) -> None:
        if not isinstance(msg.get("look"), dict):
            raise FastError("badrequest")
        if not self.node.share_look:
            raise FastError("denied")
        self.node._adopt(msg["look"], False)
        self.wire.put({"look": self.node._own_look()})


def _free_space(path: str) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return MAX_INT


# --------------------------------------------------------------------------- prenosy
class Item:
    __slots__ = ("remote", "local", "size", "mtime", "got", "best", "state", "code", "tries", "versions")

    def __init__(self, remote: str, local: str, size: int, mtime: int):
        self.remote, self.local, self.size, self.mtime = remote, local, size, mtime
        self.got, self.state, self.code, self.tries = 0, "todo", "", 0
        self.best = self.versions = 0           # najďalej, kam sa táto verzia súboru dostala; koľkokrát sa zmenil


class Stop(Exception):
    """Prenos sa má skončiť, `code` je dôvod."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Transfer:
    _ids = itertools.count(1)

    def __init__(self, fp: str, direction: str, args: tuple):
        self.id = f"{next(self._ids)}-{secrets.token_hex(3)}"
        self.fp, self.direction, self.args = fp, direction, args
        self.lock = threading.Lock()
        self.state = "running"
        self.run = 0                            # číslo spustenia; staré vlákna podľa neho zistia, že končia
        self.thread: threading.Thread | None = None
        self.items: list[Item] | None = None
        self.made: set[str] = set()             # miestne priečinky, ktoré už určite sú
        self.folders: list[str] = []            # prázdne priečinky, ktoré treba založiť
        self.wires: set[Wire] = set()
        self.name = ""
        self.done = self.skipped = self.bytes = self.bytes_done = 0
        self.problems: list[list[str]] = []     # chyby, ktoré sa netýkajú jedného súboru
        self.net = 0
        self.gain = 0                           # pokrok; bajty prijaté znova sa nerátajú
        self.samples: deque = deque(maxlen=64)

    def active(self, run: int) -> bool:
        return self.run == run and self.state == "running"

    def add(self, item: Item, n: int) -> None:
        with self.lock:
            item.got += n
            self.bytes_done += n
            self.net += n
            if item.got > item.best:
                self.gain += item.got - item.best
                item.best = item.got
            now = time.monotonic()
            if not self.samples or now - self.samples[-1][0] > 0.1:
                self.samples.append((now, self.net))

    def at(self, item: Item, offset: int) -> None:
        """Nastaví, koľko zo súboru už je hotové (nadviazanie alebo začiatok odznova)."""
        with self.lock:
            self.bytes_done += offset - item.got
            item.got = offset

    def resize(self, item: Item, size: int, mtime: int) -> None:
        with self.lock:
            self.bytes += size - item.size
            self.bytes_done -= item.got
            item.size, item.mtime, item.got, item.best = size, mtime, 0, 0
            item.versions += 1

    def end(self, item: Item, state: str, code: str = "") -> None:
        with self.lock:
            if item.state != "todo":
                return
            item.state, item.code = state, code
            if state == "error":
                self.bytes_done -= item.got
                item.got = 0
            else:
                self.bytes_done += item.size - item.got
                item.got = item.size
                self.done += 1
                self.gain += 1
                self.skipped += state == "skipped"

    def rate(self) -> int:
        now = time.monotonic()
        recent = [s for s in self.samples if now - s[0] < 3]
        if self.state != "running" or len(recent) < 2:
            return 0
        return int((self.net - recent[0][1]) / max(now - recent[0][0], 0.1))

    def dict(self) -> dict:
        with self.lock:
            errors = self.problems + [[i.remote, i.code] for i in self.items or () if i.state == "error"]
            return {"id": self.id, "fp": self.fp, "direction": self.direction, "state": self.state, "name": self.name,
                    "files": len(self.items or ()), "files_done": self.done, "bytes": self.bytes,
                    "bytes_done": self.bytes_done, "rate": self.rate(), "skipped": self.skipped, "errors": errors}

    def abort(self) -> None:
        for wire in list(self.wires):
            wire.abort()


# --------------------------------------------------------------------------- uzol
class FastNode:
    # Časy v sekundách z protokolu; testy si ich skracujú.
    IDLE, ANON_IDLE, ANON_LIFE, HANDSHAKE = 120.0, 30.0, 90.0, 10.0
    PAIR_TIME, PAIR_PAUSE, PAIR_BLOCK = 60.0, 5.0, 30.0
    MAX_ALL, MAX_ADDRESS, MAX_ANONYMOUS = 32, 8, 4
    STALE = 10.0                                # mlčiace spojenie, ktorému smie to isté zariadenie prevziať súbor
    RECENT = 4.0                                # prenos ešte chvíľu svieti, aby bolo vidno aj malé súbory
    ANSWER = 9.0                                # list, mkdir, delete, rename
    SIDE = 20.0                                 # thumb, find; majú vlastné spojenia
    FIND_TIME = 10.0                            # po tomto čase server pošle, čo našiel
    NOTES, NOTE_SPAN = 20, 60.0                 # správy od jedného zariadenia za čas
    THUMBS = 2                                  # náhľady naraz pre jedno zariadenie
    QR_TIME = 120.0
    SILENCE = 30.0                              # prenos bez jediného bajtu
    KEEP = 60.0                                 # nečinné spojenie na prezeranie
    WORKERS, SLOTS = 3, 5                       # spojenia na prenos a na zariadenie; server ich dovolí 8 a tri
                                                # sú na prezeranie, náhľady a hľadanie
    BIG = 4 << 20
    BATCH, BATCH_BYTES = 200, 32 << 20
    WAITS = (0.3, 1, 2, 4, 8)                   # pauzy medzi pokusmi o nové spojenie

    def __init__(self, home: Path, name: str, on_event=lambda kind, data: None):
        self.home = Path(home)
        self.on_event = on_event
        self.name = clean_name(name) or "Windows"
        self.identity = identity.load(self.home)
        self.fp = self.identity.fp
        self._private = os.path.realpath(_long(str(self.home)))
        self.port: int | None = None
        self.running = False
        self.error: str | None = None
        self.look: dict = {"theme": "royal", "background": "dots", "sounds": True, "at": 0}
        self.share_look = True

        self._life = threading.RLock()          # start a stop
        self._lock = threading.RLock()          # všetko ostatné; nikdy nie počas čakania na sieť alebo disk
        self._epoch = 0
        self._ip: str | None = None
        self._subnet = None
        self._advertise = False
        self._listener: socket.socket | None = None
        self._discovery: mdns.Discovery | None = None
        self._quit = threading.Event()
        self._roots: dict[str, Root] = {}
        self._sessions: set[Session] = set()
        self._dying: set[Session] = set()
        self._last: dict[str, Session] = {}     # posledné skončené spojenie zariadenia
        self._moved: dict[str, int] = {}        # bajty zo skončených spojení zariadenia
        self._writers: dict[str, object] = {}
        self._transfers: dict[str, Transfer] = {}
        self._controls: dict[str, Wire] = {}
        self._control_locks: dict[str, threading.Lock] = {}
        self._slots: dict[str, threading.BoundedSemaphore] = {}
        self._wires: set[Wire] = set()          # odchádzajúce spojenia
        self._contact: dict[str, float] = {}
        self._pair: Pairing | None = None
        self._pair_pause = 0.0
        self._pair_blocked: dict[str, float] = {}
        self._qr: tuple[bytes, float] | None = None     # tajomstvo na obrazovke a dokedy platí
        self._notes: dict[str, deque] = {}      # kedy prišli posledné správy
        self._thumbs: dict[str, int] = {}       # koľko náhľadov sa práve robí
        self._warned: dict[str, float] = {}
        self._swept = 0.0
        self._paired = self._load()
        self._anon_ctx = self._client_context(False)
        self._client_ctx = self._client_context(True)
        self._server_ctx = self._server_context()

    # -- pomocné
    def _emit(self, kind: str, data: dict) -> None:
        try:
            self.on_event(kind, data)
        except Exception:  # noqa: BLE001
            log.exception("Udalosť %s", kind)

    def _activity(self, kind: str, text: str) -> None:
        self._emit("activity", {"kind": kind, "text": text})

    # -- TLS
    def _client_context(self, certificate: bool) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE      # rozhoduje odtlačok, hneď po handshaku
        if certificate:
            ctx.load_cert_chain(self.identity.path)
        return ctx

    def _server_context(self) -> ssl.SSLContext:
        """OpenSSL pustí len certifikáty prepojených zariadení; presný odtlačok potom overí _admit().

        PARTIAL_CHAIN: bez neho by OpenSSL pri dvoch certifikátoch s rovnakým menom (Android dáva všetkým
        rovnaké) porovnal nesprávny. NO_CHECK_TIME: platnosť sa podľa protokolu ignoruje."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.num_tickets = 0
        ctx.load_cert_chain(self.identity.path)
        ctx.verify_mode = ssl.CERT_OPTIONAL
        ctx.verify_flags = ssl.VERIFY_X509_TRUSTED_FIRST | ssl.VERIFY_X509_PARTIAL_CHAIN | 0x200000
        certs = [r["cert"] for r in self._paired.values()]
        if certs:
            ctx.load_verify_locations(cadata=b"".join(certs))
        return ctx

    # -- prepojené zariadenia
    def _load(self) -> dict[str, dict]:
        path, out = self.home / "paired.json", {}
        try:
            devices = json.loads(path.read_text("utf-8"))["devices"]
            for d in devices:
                cert = base64.b64decode(d["cert"], validate=True)
                if identity.fingerprint(cert) != d["fp"] or not identity.is_p256_cert(cert):
                    continue
                out[d["fp"]] = {"fp": d["fp"], "cert": cert, "name": clean_name(d["name"]), "kind": str(d["kind"]),
                                "paired_at": int(d["paired_at"]), "addr": d.get("addr"), "port": d.get("port"),
                                "seen": d.get("seen"), "seen_port": None,
                                "can": _abilities(d.get("can"))} | _seen_port({"port": d.get("seen_port")})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            log.exception("paired.json sa nedá prečítať")
            try:
                os.replace(path, path.with_suffix(".bad"))
            except OSError:
                pass
        return out

    def _save(self) -> None:
        with self._lock:
            devices = [r | {"cert": base64.b64encode(r["cert"]).decode()} for r in self._paired.values()]
            tmp = self.home / "paired.tmp"
            tmp.write_text(json.dumps({"devices": devices}, indent=2, ensure_ascii=False), "utf-8")
            for wait in (0.02, 0.05, 0.1, 0.2, None):
                try:
                    tmp.replace(self.home / "paired.json")
                    return
                except PermissionError:         # súbor práve číta antivírus
                    if wait is None:
                        raise
                    time.sleep(wait)

    def _remember(self, fp: str, cert: bytes, name: str, kind: str, **where) -> None:
        with self._lock:
            old = self._paired.get(fp, {})
            self._paired[fp] = {k: old.get(k) for k in ("addr", "port", "seen", "seen_port")} | {
                "can": [], "fp": fp, "cert": cert, "name": name, "kind": kind, "paired_at": int(time.time())} | where
            self._save()
            self._server_ctx = self._server_context()
            self._contact[fp] = time.monotonic()
        self._emit("paired", {"fp": fp, "name": name, "kind": kind})

    def _met(self, fp: str, name: str, kind: str, **where) -> None:
        with self._lock:
            r = self._paired.get(fp)
            if not r:
                return
            self._contact[fp] = time.monotonic()
            new = {"name": name or r["name"], "kind": kind or r["kind"]} | where
            if any(r[k] != v for k, v in new.items()):
                r.update(new)
                try:
                    self._save()
                except OSError:
                    log.exception("paired.json")

    def _forget(self, fp: str, keep: Session | None = None) -> bool:
        with self._lock:
            r = self._paired.pop(fp, None)
            if not r:
                return False
            self._save()
            self._server_ctx = self._server_context()
            self._contact.pop(fp, None)
            idle = [self._controls.pop(k) for k in list(self._controls) if k.startswith(fp)]
            sessions = [s for s in self._sessions if s.fp == fp and s is not keep]
            wires = [w for w in self._wires if w.fp == fp]
        for x in sessions + wires:
            x.abort()
        for wire in idle:
            self._hang_up(wire)
        self._emit("unpaired", {"fp": fp, "name": r["name"], "kind": r["kind"]})
        return True

    def unpair(self, fp: str) -> None:
        with self._lock:
            r = self._paired.get(fp)
            tell = r and self._online(fp)
            where = self._candidates(fp) if tell else []
        if self._forget(fp) and tell:
            threading.Thread(target=self._say_unpair, args=(fp, where), daemon=True, name="unpair").start()

    def _say_unpair(self, fp: str, where: list) -> None:
        """Povie to aj druhému zariadeniu. Keď sa nedá, nič sa nedeje: už ho nepustíme."""
        for addr, port in where:
            try:
                wire, got = self._dial(addr, port, self._client_ctx, 3)
            except (Closed, FastError):
                continue
            try:
                if got == fp:
                    self._hello(wire)
                    wire.send({"op": "unpair"})
                    _reply(wire, 3)
                    return
            except (Closed, FastError):
                pass
            finally:
                wire.close()

    def paired(self) -> list[dict]:
        with self._lock:
            out = []
            for fp, r in self._paired.items():
                where = self._candidates(fp)
                out.append({"fp": fp, "name": r["name"], "kind": r["kind"], "online": self._online(fp),
                            "addr": where[0][0] if where else None, "paired_at": r["paired_at"],
                            "can": list(r["can"])})
        return sorted(out, key=lambda d: d["name"].lower())

    def _online(self, fp: str) -> bool:
        return self.running and (time.monotonic() - self._contact.get(fp, -1e9) < 30
                                 or any(s.fp == fp for s in self._sessions)
                                 or any(d["fp"] == fp for d in self.nearby()))

    # -- život
    def start(self, ip: str, subnet, port: int, shares: list, advertise: bool = True, discover: bool = True) -> None:
        with self._life:
            self.stop()
            self.set_shares(shares)
            self.error = None
            with self._lock:
                self._epoch += 1
                self._ip, self._subnet, self._advertise = ip, subnet, advertise
                self._quit = threading.Event()
            loopback = ipaddress.ip_address(ip).is_loopback
            if discover and not loopback:
                try:
                    self._discovery = mdns.Discovery(ip, self._noticed)
                    self._discovery.start()
                except Exception:  # noqa: BLE001
                    log.exception("mDNS")
            try:
                self._listener = self._listen(ip, port)
                self.port, self.running = self._listener.getsockname()[1], True
                threading.Thread(target=self._accept, args=(self._listener, self._epoch), daemon=True,
                                 name="fast").start()
            except (OSError, OverflowError) as e:
                self.error = tr("Port {0} sa nedá použiť: {1}", port, getattr(e, 'strerror', None) or e)
            self._announce()
            threading.Thread(target=self._housekeep, args=(self._quit,), daemon=True, name="fast-tick").start()

    @staticmethod
    def _listen(ip: str, port: int) -> socket.socket:
        for wait in (0.1, 0.2, 0.4, None):
            sock = socket.socket()
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)     # port nám nikto neprevezme
                sock.bind((ip, port))
                sock.listen(32)
                return sock
            except OSError:                     # chvíľu po reštarte ho ešte držia dobiehajúce spojenia
                sock.close()
                if wait is None:
                    raise
                time.sleep(wait)

    def _announce(self) -> None:
        d = self._discovery
        if d and self.running and self._advertise:
            try:
                txt = {"v": "1", "id": self.fp[:16], "kind": KIND}
                if not self.name.isascii():
                    txt["n"] = base64.urlsafe_b64encode(self.name.encode()).decode().rstrip("=")
                d.advertise(self.name, self.port, txt)
            except Exception:  # noqa: BLE001
                log.exception("mDNS")

    def set_name(self, name: str) -> None:
        name = clean_name(name) or "Windows"
        with self._life:
            if name != self.name:
                self.name = name
                self._announce()

    def set_shares(self, shares: list) -> None:
        roots: dict[str, Root] = {}
        used: set[str] = set()
        for s in shares:
            if not s.enabled or not os.path.isdir(s.path):
                continue
            base = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]', "_", s.name).strip(" .") or "share"
            base = base.encode("utf-8", "ignore")[:240].decode("utf-8", "ignore").strip(" .")
            if not good_part(base):
                base = f"_{base}"
            name, i = base, 2
            while name.lower() in used:         # rovnaké mená ako vo FTP
                name, i = f"{base} ({i})", i + 1
            used.add(name.lower())
            roots[name] = make_root(name, s.path, s.mode if s.mode in ("read", "upload", "full") else "read",
                                    self._private)
        self._roots = roots

    def stop(self) -> None:
        with self._life:
            end = time.monotonic() + 0.6
            with self._lock:
                self._epoch += 1
                self._quit.set()
                self.running, self.port = False, None
                listener, self._listener = self._listener, None
                discovery, self._discovery = self._discovery, None
                sessions, wires = list(self._sessions), list(self._wires)
                self._dying.update(sessions)
                idle = list(self._controls.values())
                self._controls.clear()
                self._contact.clear()
                pairing, self._pair = self._pair, None
                self._qr = None                 # bola v ňom adresa, ktorá už platiť nemusí
                transfers = list(self._transfers.values())
            if listener:
                listener.close()
            if pairing:
                pairing.drop()
            for t in transfers:
                self._finish(t, t.run, "failed", "offline")
            for x in sessions + wires:
                x.abort()
            for wire in idle:                   # na tieto nikto nečaká, takže ich ani nikto iný nezavrie
                self._hang_up(wire)
            if discovery:
                discovery.stop(0.3)
            for s in sessions:
                if s.thread is not threading.current_thread():
                    s.thread.join(max(0.0, end - time.monotonic()))

    def _housekeep(self, quit_: threading.Event) -> None:
        met: set[str] = set()
        sweep_at = time.monotonic() + 30
        while not quit_.wait(1.5):
            try:
                self._drop_idle()
                here = {d["fp"] for d in self.nearby() if d["fp"]}
                for fp in here - met:
                    if self.share_look:
                        self._push_look([fp])
                met = here
                now = time.monotonic()
                if now > sweep_at and (not self._swept or now - self._swept > 86400):
                    self._swept = now
                    self._sweep(quit_)
            except Exception:  # noqa: BLE001
                log.exception("Údržba")

    def _drop_idle(self) -> None:
        now = time.monotonic()
        with self._lock:
            controls = list(self._controls.items())
        for fp, wire in controls:
            lock = self._control_locks[fp]
            if now - wire.heard > self.KEEP and lock.acquire(blocking=False):
                try:
                    with self._lock:
                        if self._controls.get(fp) is wire:
                            del self._controls[fp]
                    self._hang_up(wire)
                finally:
                    lock.release()

    def _sweep(self, quit_: threading.Event, age: float = 7 * 86400) -> None:
        """Zmaže zabudnuté rozpracované súbory zo zdieľaných priečinkov."""
        for root in list(self._roots.values()):
            stack, seen = [root.base], 0
            while stack:
                folder = stack.pop()
                seen += 1
                if quit_.wait(0.01) if seen % 50 == 0 else quit_.is_set():
                    return
                try:
                    with os.scandir(folder) as it:
                        for e in it:
                            st = e.stat(follow_symlinks=False)
                            if _is_link(st):
                                continue
                            full = folder.rstrip("\\") + "\\" + e.name
                            if stat.S_ISDIR(st.st_mode):
                                stack.append(full)
                            elif re.fullmatch(r"\.wfs-[0-9a-f]{16}\.part", e.name) and time.time() - st.st_mtime > age \
                                    and os.path.normcase(full) not in self._writers:
                                _unlink(full)
                except OSError:
                    continue

    # -- server
    def _allowed(self, ip: str) -> bool:
        address = ipaddress.ip_address(ip)
        if address.is_loopback:
            return ipaddress.ip_address(self._ip).is_loopback
        return address in self._subnet if self._subnet else ip == self._ip

    def _accept(self, listener: socket.socket, epoch: int) -> None:
        while self._epoch == epoch:
            try:
                sock, (ip, _) = listener.accept()
            except OSError:
                if self._epoch != epoch:
                    return
                time.sleep(0.05)
                continue
            try:
                if not self._allowed(ip):
                    sock.close()
                    if time.monotonic() - self._warned.get(ip, -1e9) > 60 and len(self._warned) < 1000:
                        self._warned[ip] = time.monotonic()
                        self._activity("blocked", tr("Odmietnuté {0} (mimo lokálnej siete)", ip))
                    continue
                session = Session(self, sock, ip)
                with self._lock:
                    full = len(self._sessions) >= self.MAX_ALL \
                        or sum(s.ip == ip for s in self._sessions) >= self.MAX_ADDRESS or self._epoch != epoch
                    if not full:
                        self._sessions.add(session)
                if full:
                    sock.close()
                    continue
                session.thread = threading.Thread(target=session.run, daemon=True, name=f"fast-{ip}")
                session.thread.start()
            except Exception:  # noqa: BLE001
                log.exception("Prijatie spojenia")
                sock.close()

    def _admit(self, session: Session, fp: str | None) -> bool:
        first = False
        with self._lock:
            if session in self._dying:
                return False
            if fp is None:
                if sum(s.anonymous for s in self._sessions) >= self.MAX_ANONYMOUS:
                    return False
                session.anonymous = True
            else:
                if fp not in self._paired:
                    return False
                first = not any(s.fp == fp for s in self._sessions)
                session.fp = session.wire.fp = fp
                session.name, session.kind = self._paired[fp]["name"], self._paired[fp]["kind"]
        last = self._last.get(fp)
        if first and (not last or time.monotonic() - last.left > 60):
            self._activity("login", tr("{0} sa pripojil", session.name))
        return True

    def _closing(self, session: Session) -> bool:
        return session in self._dying

    def _ended(self, session: Session) -> None:
        with self._lock:
            self._sessions.discard(session)
            self._dying.discard(session)
            if session.fp:
                self._moved[session.fp] = self._moved.get(session.fp, 0) + session.moved
                session.left = time.monotonic()
                last = self._last.get(session.fp)
                if session.file or not last or not last.file:
                    self._last[session.fp] = session
                else:
                    last.left = session.left

    def clients(self) -> list[dict]:
        with self._lock:
            sessions = [s for s in self._sessions if s.fp]
            moved = dict(self._moved)
            for s in sessions:
                moved[s.fp] = moved.get(s.fp, 0) + s.moved
            # Prenos má vlastné spojenia, ktoré zavrie hneď po sebe. Bez tohto by zariadenie len bliklo.
            sessions += [s for s in self._last.values() if s not in self._sessions and self.running
                         and s.fp in self._paired and time.monotonic() - s.left < self.RECENT]
        out: dict[str, dict] = {}
        for s in sorted(sessions, key=lambda s: (s.active, s.at)):          # najnovší prenos prepíše staršie
            d = out.setdefault(s.fp, {"fp": s.fp, "name": s.name, "kind": s.kind, "ip": s.ip, "file": None,
                                      "share": None, "direction": None, "percent": None, "active": False,
                                      "bytes": moved.get(s.fp, 0)})
            if s.file:
                d.update(file=s.file, share=s.share, direction=s.direction,
                         percent=min(100, s.done * 100 // s.size) if s.size else None,
                         active=s.active or time.monotonic() - s.at < self.RECENT)
        return sorted(out.values(), key=lambda d: d["name"].lower())

    # -- rozpracované súbory: každý má práve jedného pisateľa
    def _claim(self, path: str, owner) -> bool:
        key = os.path.normcase(path)
        with self._lock:
            old = self._writers.get(key)
            if old is None:
                self._writers[key] = owner
                return True
            # Spojenie, ktoré prerušila sieť, tu môže visieť ešte dve minúty. Ak mlčí, súbor uvoľní.
            stale = isinstance(old, Session) and isinstance(owner, Session) and old is not owner \
                and old.fp == owner.fp and time.monotonic() - old.wire.heard > self.STALE
        if not stale:
            return False
        old.abort()
        end = time.monotonic() + 2
        while time.monotonic() < end:
            with self._lock:
                if key not in self._writers:
                    self._writers[key] = owner
                    return True
            time.sleep(0.02)
        return False

    def _release(self, path: str, owner) -> None:
        key = os.path.normcase(path)
        with self._lock:
            if self._writers.get(key) is owner:
                del self._writers[key]

    # -- správy a náhľady
    def _note_allowed(self, fp: str) -> bool:
        with self._lock:
            now, times = time.monotonic(), self._notes.setdefault(fp, deque(maxlen=self.NOTES))
            if len(times) == self.NOTES and now - times[0] < self.NOTE_SPAN:
                return False
            times.append(now)
        return True

    def _thumb_begin(self, fp: str) -> bool:
        with self._lock:
            n = self._thumbs.get(fp, 0)
            if n < self.THUMBS:
                self._thumbs[fp] = n + 1
        return n < self.THUMBS

    def _thumb_end(self, fp: str) -> None:
        with self._lock:
            self._thumbs[fp] -= 1

    # -- párovanie
    def pairing(self) -> dict | None:
        p = self._pair                          # cudzí pokus sa ukáže, až keď má kód; inak by okno otváral ktokoľvek
        return p.dict() if p and (p.shown or not p.incoming) else None

    def _pair_close(self, p: Pairing) -> None:
        """Pod zámkom. Po skončenom porovnaní sa chvíľu neukáže ďalšie: klik mienený pre prvý kód
        by inak potvrdil cudzie zariadenie, ktoré práve čakalo."""
        if p.shown:
            self._pair_pause = max(self._pair_pause, time.monotonic() + self.PAIR_PAUSE)
        if self._pair is p:
            self._pair = None

    def answer(self, ok: bool, code: str | None = None) -> None:
        """`code` je kód, ktorý používateľ videl; na iný než aktuálny sa odpoveď nevzťahuje."""
        with self._lock:
            p = self._pair
            if not p or p.state == "failed" or code is not None and code != p.dict()["code"]:
                return
            if p.state == "compare":
                p.decision = bool(ok)
                p.state = "waiting"
                if not ok:
                    self._pair_close(p)
            elif not ok:
                self._pair_close(p)
                p.drop()

    def dismiss(self) -> None:
        with self._lock:
            p = self._pair
            if not p:
                return
            if p.state == "failed":
                self._pair = None
                return
            self._pair_close(p)
        p.drop()

    def pair(self, addr: str, port: int = PORT) -> None:
        host, _, own = str(addr).strip().partition(":")
        with self._lock:
            old = self._pair
            if old and old.state != "failed":
                if not old.incoming or old.shown or old.ip == host:
                    return
                old.drop()                      # cudzí pokus bez kódu nesmie používateľa zdržať
            known = next((d for d in self.nearby() if host == d["addr"]), None)
            p = self._pair = Pairing(known["name"] if known else host, known["kind"] if known else "", False, host)
        try:
            ipaddress.IPv4Address(host)
            port = int(own) if own else int(port)
            if not 0 < port < 65536:
                raise ValueError
        except ValueError:
            self._pair_failed(p, "offline")
            return
        threading.Thread(target=self._pair_out, args=(p, host, port), daemon=True, name="pair").start()

    def _pair_failed(self, p: Pairing, code: str) -> None:
        with self._lock:
            if self._pair is p:
                self._pair_close(p)
                p.state, p.error, p.code = "failed", code, None
                if p.shown or not p.incoming:
                    self._pair = p

    def _pair_out(self, p: Pairing, addr: str, port: int) -> None:
        wire = None
        try:
            wire, fp = self._dial(addr, port, self._anon_ctx, 6)
            p.wire = wire
            if p.dropped:
                return
            if fp == self.fp:
                raise FastError("rejected")
            cert = wire.sock.getpeercert(True)
            if not identity.is_p256_cert(cert):
                raise FastError("badrequest")
            info = self._hello(wire)
            p.name, p.kind = info["name"] or addr, info["kind"]
            na = secrets.token_bytes(32)
            wire.send({"op": "pair", "cert": base64.b64encode(self.identity.cert).decode(), "commit": pair_commit(na)})
            try:
                nb = _nonce(_reply(wire, 10))
            except FastError as e:
                if e.code == "busy" and self.fp > fp:       # obaja naraz: druhá strana sa ozve sama
                    end = time.monotonic() + 2
                    while time.monotonic() < end and self._pair is p:
                        time.sleep(0.03)
                raise
            wire.send({"nonce": na.hex()})
            self._compare(p, wire, pair_code(self.fp, fp, na, nb))
            _linger(wire.sock, 1.0)             # druhá strana zavrie, až keď si nás zapíše
            self._remember(fp, cert, p.name, p.kind, can=info["can"], addr=addr, port=port)
            with self._lock:
                if self._pair is p:
                    self._pair = None
            self._push_look([fp])
        except FastError as e:
            self._pair_failed(p, e.code)
        except Closed as e:
            code = "timeout" if str(e) == "timeout" else "rejected" if p.code else "offline"
            self._pair_failed(p, code)
        except Exception:  # noqa: BLE001
            log.exception("Párovanie")
            self._pair_failed(p, "io")
        finally:
            if wire:
                self._hang_up(wire)

    def qr_start(self) -> dict:
        """Nový kód na obrazovku. Predošlý tým prestane platiť."""
        secret = secrets.token_bytes(16)
        with self._lock:
            if not self.running:
                raise FastError("offline")
            self._qr = secret, time.monotonic() + self.QR_TIME
            return {"text": f"wfs:1:{self._ip}:{self.port}:{self.fp}:{secret.hex()}", "left": int(self.QR_TIME)}

    def qr_stop(self) -> None:
        with self._lock:
            self._qr = None

    def qr_live(self) -> bool:
        """Či kód na obrazovke ešte platí. Použije sa raz, aj keď niekto pošle zlý dôkaz."""
        with self._lock:
            return bool(self._qr) and time.monotonic() < self._qr[1]

    def _pair_waits(self, ip: str) -> bool:
        return time.monotonic() < max(self._pair_pause, self._pair_blocked.get(ip, 0.0))

    def _pair_fault(self, ip: str) -> None:
        """Pod zámkom. Nevydarený pokus na chvíľu zastaví ďalšie, z tej istej adresy na dlhšie."""
        now = time.monotonic()
        self._pair_pause = now + self.PAIR_PAUSE
        self._pair_blocked = {k: v for k, v in self._pair_blocked.items() if v > now}
        self._pair_blocked[ip] = now + self.PAIR_BLOCK

    def _pair_qr(self, session: Session, fp: str, cert: bytes, proof) -> None:
        """Druhá strana odfotila kód z našej obrazovky. Tým potvrdili obaja, číslice sa neporovnávajú."""
        with self._lock:
            if self._pair_waits(session.ip) or self._pair and self._pair.state != "failed":
                raise FastError("busy")
            (secret, until), self._qr = self._qr or (b"", 0.0), None    # platí raz, aj keď je dôkaz zlý
            if time.monotonic() >= until:
                raise Fatal("rejected")
            if not isinstance(proof, str) \
                    or not hmac.compare_digest(qr_proof(secret, fp, self.fp).encode(), proof.encode(errors="replace")):
                self._pair_fault(session.ip)
                raise Fatal("rejected")
        self._remember(fp, cert, session.name, session.kind, can=session.can, **session.where)
        session.wire.put({"ok": True})
        session.wire.close(True)

    def _pair_in(self, session: Session, msg: dict) -> None:
        wire = session.wire
        try:
            cert = base64.b64decode(msg.get("cert") or "", validate=True)
        except (ValueError, TypeError, binascii.Error):
            raise Fatal("badrequest") from None
        commit = msg.get("commit")
        if "proof" not in msg and (not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{64}", commit)) \
                or not identity.is_p256_cert(cert):
            raise Fatal("badrequest")
        fp = identity.fingerprint(cert)
        if fp == self.fp:
            raise Fatal("rejected")
        if "proof" in msg:
            return self._pair_qr(session, fp, cert, msg["proof"])
        p = Pairing(session.name, session.kind, True, session.ip)
        p.wire = wire
        with self._lock:
            old = self._pair
            if self._pair_waits(session.ip):
                raise FastError("busy")
            if old and old.state != "failed":
                # Obaja stlačili Prepojiť naraz: klientom ostane ten s nižším odtlačkom.
                if old.incoming or old.state != "connecting" or old.ip != session.ip or self.fp < fp:
                    raise FastError("busy")
                old.drop()
            self._pair = p
        good = False
        try:
            nb = secrets.token_bytes(32)
            wire.send({"nonce": nb.hex()})
            na = _nonce(wire.read(10))
            if pair_commit(na) != commit:
                raise Fatal("rejected")
            self._compare(p, wire, pair_code(fp, self.fp, na, nb))
            good = True
            self._remember(fp, cert, p.name, p.kind, can=session.can, **session.where)
        except FastError as e:
            self._pair_failed(p, e.code)
            raise Fatal(e.code) from None
        except Closed as e:
            self._pair_failed(p, "timeout" if str(e) == "timeout" else "rejected")
            raise
        finally:
            with self._lock:
                if not good:
                    self._pair_fault(session.ip)
                if self._pair is p and p.state != "failed":
                    self._pair = None
        wire.close(True)

    def _compare(self, p: Pairing, wire: Wire, code: str) -> None:
        """Ukáže kód a vymení rozhodnutia. Vráti sa, len ak obaja potvrdili."""
        with self._lock:
            if p.dropped or self._pair is not p:
                raise Closed("zrušené")
            p.code, p.state, p.shown = code, "compare", True
        if p.incoming:
            self._emit("pair_request", {"name": p.name, "kind": p.kind})
        end, sent, got = time.monotonic() + self.PAIR_TIME, False, False
        while not (sent and got):
            if p.dropped:
                raise Closed("zrušené")
            if time.monotonic() >= end:
                raise FastError("timeout")
            if p.decision is not None and not sent:
                wire.send({"ok": p.decision})
                sent = True
                if not p.decision:
                    _linger(wire.sock, 0.5)
                    raise Closed("odmietnuté")
                continue
            try:
                msg = wire.poll(min(0.1, max(0.01, end - time.monotonic())))
            except Closed:
                # Odmietnutie príde ako správa. Kto zavrel tesne pred koncom, tomu čas vypršal o chvíľu skôr.
                if not p.dropped and time.monotonic() > end - self.PAIR_TIME / 10:
                    raise FastError("timeout") from None
                raise
            if msg is None:
                continue
            if got or "err" in msg:
                raise FastError(msg["err"] if msg.get("err") in CODES else "rejected")
            if msg.get("ok") is not True:
                raise FastError("rejected")
            got = True

    # -- klient
    def nearby(self) -> list[dict]:
        d = self._discovery
        out: dict[str, dict] = {}
        for x in d.devices() if d else ():
            ident = x["txt"].get("id", "")
            if not re.fullmatch("[0-9a-f]{16}", ident) or self.fp.startswith(ident) or x["txt"].get("v") != "1":
                continue
            addr = next((a for a in x["addrs"] if not self._subnet or ipaddress.ip_address(a) in self._subnet), None)
            if not addr or not x["port"]:
                continue
            fp = next((f for f in list(self._paired) if f.startswith(ident)), None)
            kind = x["txt"].get("kind")
            out[ident] = {"id": ident, "name": shown_name(x["name"], x["txt"]) or addr, "kind": kind if kind in KINDS else "",
                          "addr": addr, "port": x["port"], "fp": fp}
        return sorted(out.values(), key=lambda d: d["name"].lower())

    def _noticed(self) -> None:
        self._emit("nearby", {})

    def _candidates(self, fp: str) -> list[tuple[str, int]]:
        r = self._paired.get(fp)
        if not r:
            return []
        out = [(d["addr"], d["port"]) for d in self.nearby() if d["fp"] == fp]
        if r["addr"]:
            out.append((r["addr"], r["port"] or PORT))
        if r["seen"]:
            out.append((r["seen"], r["seen_port"] or r["port"] or PORT))
        return list(dict.fromkeys(out))

    def _dial(self, addr: str, port: int, ctx: ssl.SSLContext, timeout: float) -> tuple[Wire, str]:
        source = None
        if self._ip and not ipaddress.ip_address(self._ip).is_loopback and not ipaddress.ip_address(addr).is_loopback:
            source = (self._ip, 0)              # len cez povolenú sieť
        try:
            sock = socket.create_connection((addr, port), min(timeout, 4), source)
        except OSError:
            raise FastError("offline") from None
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock = ctx.wrap_socket(sock, do_handshake_on_connect=False)
            epoch = self._epoch
            _greet(sock, timeout, lambda: self._epoch == epoch)
            fp = identity.fingerprint(sock.getpeercert(True) or b"")
        except (OSError, ValueError):
            sock.close()
            raise FastError("offline") from None
        wire = Wire(sock, self.SILENCE)
        with self._lock:
            self._wires.add(wire)
        return wire, fp

    def _hang_up(self, wire: Wire) -> None:
        with self._lock:
            self._wires.discard(wire)
        wire.close()

    def _about(self) -> dict:
        port = self.port
        can = [c for c in CAN if c != "thumb" or _pillow()]
        return {"v": 1, "name": self.name, "kind": KIND, "can": can} | ({"port": port} if port else {})

    def _hello(self, wire: Wire) -> dict:
        wire.send({"op": "hello"} | self._about())
        msg = _reply(wire, 6)
        if msg.get("v") != 1:
            raise FastError("badrequest")
        wire.can = _abilities(msg.get("can"))
        return {"name": clean_name(msg.get("name")), "kind": msg["kind"] if msg.get("kind") in KINDS else "",
                "paired": msg.get("paired") is True, "look": msg.get("look"), "can": wire.can}

    def _open(self, fp: str, timeout: float = 9.0) -> Wire:
        """Overené spojenie s prepojeným zariadením."""
        if not self.running:                # vypnuté zdieľanie alebo nepovolená sieť platí aj smerom von
            raise FastError("offline")
        end, epoch = time.monotonic() + timeout, self._epoch
        with self._lock:
            if fp not in self._paired:
                raise FastError("unpaired")
            where = self._candidates(fp)
        code = "offline"
        for addr, port in where:
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                wire, got = self._dial(addr, port, self._client_ctx, left)
            except FastError as e:
                code = e.code if code == "offline" else code
                continue
            try:
                if got != fp:
                    code = "mismatch"
                    self._activity("blocked", tr("Na adrese {0} je iné zariadenie, nie {1}", addr, self._paired[fp]['name'])
                                   if fp in self._paired else tr("Na adrese {0} je iné zariadenie", addr))
                    raise Closed("iný odtlačok")
                wire.fp = fp
                info = self._hello(wire)
                if not info["paired"]:
                    raise FastError("unpaired")
                with self._lock:
                    if fp not in self._paired or self._epoch != epoch:
                        raise Closed("koniec")
                self._met(fp, info["name"], info["kind"], can=info["can"], addr=addr, port=port)
                self._trade_look(wire, info["look"])
                return wire
            except FastError as e:
                self._hang_up(wire)
                code = e.code
                if e.code == "unpaired":
                    break
            except Closed as e:
                self._hang_up(wire)
                if e.refused:
                    code = "unpaired"
                    break
        with self._lock:
            self._contact.pop(fp, None)
        raise FastError(code)

    def _request(self, fp: str, msg: dict, repeat: bool = False, read=None, lane: str = ""):
        """Požiadavka po spoločnom spojení na prezeranie. `repeat`: smie sa pri výpadku zopakovať.
        `read` prečíta zložitejšiu odpoveď. `lane` je meno vedľajšieho spojenia pre to, čo trvá dlho:
        hľadanie beží na serveri aj 10 s a bežný zoznam by sa zaň na spoločnom spojení nedočkal."""
        limit = self.SIDE if lane else self.ANSWER
        key, end = fp + lane, time.monotonic() + limit
        with self._lock:
            lock = self._control_locks.setdefault(key, threading.Lock())
        if not lock.acquire(timeout=limit):
            raise FastError("timeout")
        if lane:                                # čakalo sa na predošlé hľadanie, nie na druhú stranu
            end = time.monotonic() + limit
        try:
            while True:
                with self._lock:
                    if fp not in self._paired:
                        raise FastError("unpaired")
                    wire = self._controls.pop(key, None)
                if wire and not wire.quiet():
                    self._hang_up(wire)
                    wire = None
                fresh = wire is None
                if fresh:
                    wire = self._open(fp, max(0.5, end - time.monotonic()))
                keep = False
                try:
                    if msg["op"] in CAN and msg["op"] not in wire.can:
                        raise FastError("unsupported")
                    wire.send(msg)
                    out = read(wire, end) if read else _reply(wire, max(0.1, end - time.monotonic()))
                    keep = True
                    return out
                except FastError as e:
                    keep = e.code != "badrequest"
                    raise
                except Closed as e:
                    if str(e) == "timeout" or time.monotonic() > end:
                        raise FastError("timeout") from None
                    if fresh or not repeat:
                        raise FastError("unpaired" if e.refused else "offline") from None
                finally:
                    with self._lock:
                        keep = keep and wire in self._wires and fp in self._paired
                        if keep:
                            self._controls[key] = wire
                            self._contact[fp] = time.monotonic()
                    if not keep:
                        self._hang_up(wire)
        finally:
            lock.release()

    @staticmethod
    def _read_items(wire: Wire, end: float | None = None, tree: bool = False, alive=lambda: True,
                    bad: list | None = None, last: dict | None = None) -> list[dict]:
        """Zoznam zo servera. Neverí mu: mená prejdú rovnakou kontrolou ako cesty od klienta.
        Do `last` dá posledný rámec."""
        out, bad = [], [] if bad is None else bad
        while True:
            msg = _reply(wire, max(0.1, end - time.monotonic()) if end else 120)
            items, more = msg.get("items"), msg.get("more")
            if not isinstance(items, list) or type(more) is not bool or more and not items or not alive():
                raise Closed("neplatný zoznam")
            for i in items:
                name = i.get("name") if isinstance(i, dict) else None
                parts = name.split("/") if tree and isinstance(name, str) else [name]
                if not all(isinstance(p, str) and good_part(p) for p in parts) or type(i.get("dir")) is not bool \
                        or not i["dir"] and not (_is_int(i.get("size")) and type(i.get("mtime")) is int):
                    bad.append(name)
                    continue
                item = {"name": name, "dir": i["dir"]}
                if i["dir"]:
                    if i.get("mode") in ("read", "upload", "full"):
                        item["mode"] = i["mode"]
                else:
                    item |= {"size": i["size"], "mtime": i["mtime"]}
                out.append(item)
            if len(out) + len(bad) > MAX_TOTAL:
                raise Closed("priveľa položiek")
            if not more:
                if bad:
                    log.warning("Vynechané neplatné mená: %d", len(bad))
                if last is not None:
                    last.update(msg)
                return out

    def list(self, fp: str, path: str) -> list[dict]:
        split_path(path)
        return self._request(fp, {"op": "list", "path": path}, repeat=True, read=self._read_items)

    def mkdir(self, fp: str, path: str) -> None:
        split_path(path)
        self._request(fp, {"op": "mkdir", "path": path})

    def delete(self, fp: str, path: str) -> None:
        split_path(path)
        self._request(fp, {"op": "delete", "path": path})

    def rename(self, fp: str, path: str, to: str) -> None:
        split_path(path), split_path(to)
        self._request(fp, {"op": "rename", "path": path, "to": to})

    def note(self, fp: str, text: str) -> None:
        self._request(fp, {"op": "note", "text": note_text(text)})

    def find(self, fp: str, path: str, text: str) -> dict:
        split_path(path)
        try:
            if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT or not text.encode():
                raise ValueError
        except ValueError:                      # aj osamelá polovica znaku, tá sa poslať nedá
            raise FastError("badrequest") from None

        def read(wire: Wire, end: float) -> dict:
            last: dict = {}
            items = self._read_items(wire, end, tree=True, last=last)
            return {"items": items[:MAX_FOUND], "cut": last.get("cut") is True or len(items) > MAX_FOUND}
        return self._request(fp, {"op": "find", "path": path, "text": text}, repeat=True, read=read, lane=":find")

    def thumb(self, fp: str, path: str, max: int = 256) -> bytes:
        split_path(path)
        if not _is_int(max, 64, 512):
            raise FastError("badrequest")
        return self._request(fp, {"op": "thumb", "path": path, "max": max}, repeat=True, read=self._read_thumb,
                             lane=":thumb")

    @staticmethod
    def _read_thumb(wire: Wire, end: float) -> bytes:
        out = bytearray()
        size = _reply(wire, max(0.1, end - time.monotonic())).get("size")
        if not _is_int(size, 1, THUMB_BYTES):
            raise Closed("neplatný náhľad")
        wire.limit = end                        # aby ho server nemohol posielať po bajtoch donekonečna
        try:
            wire.receive(size, out.extend)
            if _reply(wire).get("done") is not True:
                raise Closed("chýba koniec")
        finally:
            wire.limit = float("inf")
        if not out.startswith(b"\xff\xd8\xff"):
            raise FastError("io")
        return bytes(out)

    # -- vzhľad
    def _own_look(self) -> dict:
        look = self.look if isinstance(self.look, dict) else {}
        at = look.get("at")
        return {"theme": look.get("theme") if look.get("theme") in THEMES else THEMES[0],
                "background": look.get("background") if look.get("background") in BACKGROUNDS else BACKGROUNDS[1],
                "sounds": look.get("sounds") is not False, "at": at if _is_int(at) else 0}

    def _adopt(self, look, equal: bool) -> None:
        """Prevezme novší vzhľad; pri rovnakom čase (`equal`) platí vzhľad servera."""
        if not self.share_look or not isinstance(look, dict) or not _is_int(look.get("at"), 0, int(time.time()) + 86400):
            return
        with self._lock:
            mine = self._own_look()
            if look["at"] < mine["at"] or look["at"] == mine["at"] and not equal:
                return
            new = mine | {"at": look["at"]}
            if look.get("theme") in THEMES:
                new["theme"] = look["theme"]
            if look.get("background") in BACKGROUNDS:
                new["background"] = look["background"]
            if type(look.get("sounds")) is bool:
                new["sounds"] = look["sounds"]
            if new == mine:
                return
            self.look = new
        self._emit("look", dict(new))

    def _trade_look(self, wire: Wire, theirs) -> None:
        if not self.share_look or not isinstance(theirs, dict):
            return
        self._adopt(theirs, True)
        mine = self._own_look()
        if mine["at"] > (theirs["at"] if _is_int(theirs.get("at")) else 0):
            wire.send({"op": "look", "look": mine})
            try:
                self._adopt(_reply(wire, 6).get("look"), True)
            except FastError:
                pass

    def set_look(self, look: dict) -> None:
        self.look = {"at": int(time.time())} | look
        if self.share_look:
            with self._lock:
                online = [fp for fp in self._paired if self._online(fp)]
            self._push_look(online)

    def _push_look(self, fps: list[str]) -> None:
        def push(fp):
            if not self.share_look:
                return
            try:
                got = self._request(fp, {"op": "look", "look": self._own_look()}, repeat=True)
                self._adopt(got.get("look"), True)
            except FastError as e:
                log.debug("Vzhľad: %s", e.code)
        for fp in fps:
            threading.Thread(target=push, args=(fp,), daemon=True, name="look").start()

    # -- prenosy
    def download(self, fp: str, paths: list[str], dest: str) -> str:
        return self._begin(Transfer(fp, "down", ([str(p) for p in paths], str(dest))))

    def upload(self, fp: str, sources: list[str], dir: str) -> str:
        return self._begin(Transfer(fp, "up", ([str(s) for s in sources], str(dir))))

    def _begin(self, t: Transfer) -> str:
        with self._lock:
            self._transfers[t.id] = t
        self._launch(t)
        return t.id

    def _launch(self, t: Transfer) -> None:
        before = t.thread
        t.thread = threading.Thread(target=self._transfer, args=(t, t.run, before), daemon=True, name=f"transfer-{t.id}")
        t.thread.start()

    def transfers(self) -> list[dict]:
        with self._lock:
            transfers = list(self._transfers.values())
        return [t.dict() for t in transfers]

    def cancel(self, id: str) -> None:
        t = self._transfers.get(id)
        if t:
            self._finish(t, t.run, "cancelled")
            t.abort()

    def retry(self, id: str) -> None:
        t = self._transfers.get(id)
        if not t:
            return
        with t.lock:
            if t.state not in ("failed", "cancelled"):
                return
            t.run += 1
            t.state, t.problems = "running", []
            t.samples.clear()
            for i in t.items or ():
                if i.state == "error":
                    i.state, i.code, i.tries = "todo", "", 0
        self._launch(t)

    def clear(self, id: str) -> None:
        with self._lock:
            t = self._transfers.pop(id, None)
        if not t:
            return
        unfinished = t.state != "done"
        self._finish(t, t.run, "cancelled")
        t.abort()
        if unfinished and t.direction == "down" and t.items:
            def clean():                        # bez položky v zozname by už nikto nenadviazal
                t.thread.join(15)
                for i in t.items:
                    if i.state != "done":
                        part = self._local_part(t, i)
                        if self._claim(part, t):
                            _unlink(part)
                            self._release(part, t)
            threading.Thread(target=clean, daemon=True, name="clear").start()

    def _finish(self, t: Transfer, run: int, state: str, code: str | None = None) -> bool:
        with t.lock:
            if not t.active(run):
                return False
            t.state = state
            if code:
                t.problems.append(["", code])
        return True

    def _transfer(self, t: Transfer, run: int, before: threading.Thread | None) -> None:
        code = None
        try:
            if before:
                before.join()
            if t.items is None:
                self._plan(t, run)
            elif t.direction == "up":
                self._make_folders(t, run)
            jobs = self._jobs(t)
            slots = self._slot(t.fp)
            workers = [threading.Thread(target=self._work, args=(t, run, jobs, slots, n), daemon=True,
                                        name=f"transfer-{t.id}-{n}") for n in range(1, min(self.WORKERS, len(jobs)))]
            for w in workers:
                w.start()
            self._work(t, run, jobs, slots, 0)
            for w in workers:
                w.join()
        except Stop as e:
            code = e.code
        except Exception:  # noqa: BLE001
            log.exception("Prenos")
            code = "io"
        failed = code or t.problems or any(i.state != "done" and i.state != "skipped" for i in t.items or ())
        if self._finish(t, run, "failed" if failed else "done", code):
            self._emit("transfer_done", t.dict())

    def _slot(self, fp: str) -> threading.BoundedSemaphore:
        with self._lock:
            return self._slots.setdefault(fp, threading.BoundedSemaphore(self.SLOTS))

    def _jobs(self, t: Transfer) -> deque:
        """Veľké súbory po jednom od najväčšieho, malé v dávkach."""
        todo = sorted((i for i in t.items if i.state == "todo"), key=lambda i: -i.size)
        jobs: deque[list[Item]] = deque()
        count = min(self.BATCH, max(20, sum(i.size < self.BIG for i in todo) // (2 * self.WORKERS) + 1))
        batch, size = [], 0
        for i in todo:
            if i.size >= self.BIG:
                jobs.append([i])
                continue
            if len(batch) == count or size + i.size > self.BATCH_BYTES:
                jobs.append(batch)
                batch, size = [], 0
            batch.append(i)
            size += i.size
        if batch:
            jobs.append(batch)
        return jobs

    def _connect(self, t: Transfer, run: int, attempts: list[int]) -> Wire:
        """Spojenie pre prenos. Pri výpadku skúša znova, `attempts` nuluje každý pokrok."""
        while True:
            if not t.active(run):
                raise Stop("cancelled")
            try:
                wire = self._open(t.fp)
            except FastError as e:
                if e.code in ("unpaired", "mismatch") or attempts[0] >= len(self.WAITS):
                    raise Stop(e.code) from None
                wait = time.monotonic() + self.WAITS[attempts[0]]
                attempts[0] += 1
                while time.monotonic() < wait and t.active(run):
                    time.sleep(0.05)
                continue
            t.wires.add(wire)
            if not t.active(run):
                self._leave(t, wire)
                raise Stop("cancelled")
            return wire

    def _leave(self, t: Transfer, wire: Wire | None) -> None:
        if wire:
            t.wires.discard(wire)
            self._hang_up(wire)

    def _work(self, t: Transfer, run: int, jobs: deque, slots: threading.BoundedSemaphore, number: int) -> None:
        while not slots.acquire(timeout=0.1):
            if number or not t.active(run):     # stačí jedno spojenie, ostatné len zrýchľujú
                return
        wire, attempts = None, [0]
        try:
            while t.active(run):
                try:
                    job = jobs.popleft()
                except IndexError:
                    return
                gain = t.gain
                try:
                    if not wire:
                        wire = self._connect(t, run, attempts)
                    (self._get if t.direction == "down" else self._put)(t, run, wire, job)
                except Closed as e:
                    log.debug("Prenos prerušený: %s", e)
                    self._leave(t, wire)
                    wire = None
                    if t.gain != gain:
                        attempts[0] = 0
                    elif attempts[0] >= len(self.WAITS):
                        raise Stop("offline") from None
                    else:
                        time.sleep(0.05)
                        attempts[0] += 1
                job = [i for i in job if i.state == "todo"]
                if job:
                    jobs.appendleft(job)
        except Stop as e:
            if number == 0 or e.code != "cancelled":
                with t.lock:
                    first = not t.problems and e.code != "cancelled" and t.active(run)
                    if first:
                        t.problems.append(["", e.code])
                jobs.clear()
        except Exception:  # noqa: BLE001
            log.exception("Prenos")
            with t.lock:
                t.problems.append(["", "io"])
        finally:
            self._leave(t, wire)
            slots.release()

    # -- plán
    def _plan(self, t: Transfer, run: int) -> None:
        items, folders, problems = (self._plan_down if t.direction == "down" else self._plan_up)(t, run)
        with t.lock:
            t.items, t.folders = items, folders
            t.bytes = sum(i.size for i in items)
            t.problems += problems
        if t.direction == "up":
            self._make_folders(t, run)
        else:
            for i in items:
                if i.state == "skipped":
                    i.state = "todo"
                    t.end(i, "skipped")

    def _plan_down(self, t: Transfer, run: int) -> tuple[list[Item], list[str], list]:
        paths, dest = t.args
        if not os.path.isdir(dest):
            raise Stop("notfound")
        root = make_root("", dest)
        items, problems, known, targets, attempts = [], [], set(), set(), [0]
        wire = None
        try:
            for path in paths:
                try:
                    if len(split_path(path)) < 1:
                        raise FastError("badpath")
                except FastError as e:
                    problems.append([path, e.code])
                    continue
                while True:
                    if not wire:
                        wire = self._connect(t, run, attempts)
                    try:
                        bad: list = []
                        wire.send({"op": "tree", "path": path})
                        found = self._read_items(wire, tree=True, alive=lambda: t.active(run), bad=bad)
                        name = path.rpartition("/")[2]
                        single = len(found) == 1 and not found[0]["dir"] and found[0]["name"] == name
                        if single:              # súbor x, alebo priečinok x s jediným súborom x? povie to list
                            wire.send({"op": "list", "path": path})
                            try:
                                self._read_items(wire)
                                single = False
                            except FastError:
                                pass
                        break
                    except FastError as e:
                        problems.append([path, e.code])
                        found = None
                        break
                    except Closed:
                        self._leave(t, wire)
                        wire = None
                        if attempts[0] >= len(self.WAITS):
                            raise Stop("offline") from None
                        attempts[0] += 1
                if found is None:
                    continue
                if bad:
                    problems.append([path, "badpath"])
                if not single:
                    found.insert(0, {"name": "", "dir": True})
                for f in found:
                    rel = [name] + (f["name"].split("/") if f["name"] and not single else [])
                    remote = path if single else f"{path}/{f['name']}".rstrip("/")
                    try:
                        if remote.count("/") >= 64:
                            raise FastError("badpath")
                        full = root.locate(rel, known)
                        if f["dir"]:
                            os.makedirs(full, exist_ok=True)
                            continue
                        item = Item(remote, full, f["size"], f["mtime"])
                        if os.path.normcase(full) in targets:       # A.txt a a.txt sú tu jeden súbor
                            item.state, item.code = "error", "exists"
                        targets.add(os.path.normcase(full))
                        if item.state == "todo" and self._place(item):
                            item.state = "skipped"
                        items.append(item)
                        if len(items) > MAX_TOTAL:
                            raise Stop("io")
                    except FastError as e:
                        problems.append([remote, e.code])
                    except OSError as e:
                        problems.append([remote, error_code(e)])
        finally:
            self._leave(t, wire)
        return items, [], problems

    @staticmethod
    def _place(item: Item) -> bool:
        """Nájde voľné meno („a (2).txt“). Vráti True, ak tam ten istý súbor už je."""
        folder, name = ntpath.split(item.local)
        stem, ext = ntpath.splitext(name)
        match = re.fullmatch(r"(.*) \(\d+\)", stem, re.S) if name != item.remote.rpartition("/")[2] else None
        stem = match[1] if match else stem
        for n in itertools.count(1):
            full = f"{folder}\\{stem}{f' ({n})' if n > 1 else ''}{ext}"
            try:
                st = os.lstat(full)
            except FileNotFoundError:
                item.local = full
                return False
            if stat.S_ISREG(st.st_mode) and (st.st_size, _mtime(st)) == (item.size, item.mtime):
                item.local = full
                return True

    def _plan_up(self, t: Transfer, run: int) -> tuple[list[Item], list[str], list]:
        sources, base = t.args
        split_path(base)
        items, folders, problems, targets = [], [], [], set()

        def add(remote: str, full: str, st: os.stat_result):
            item = Item(remote, full, st.st_size, _mtime(st))
            try:
                split_path(remote)
                if remote.lower() in targets:
                    raise FastError("exists")
                targets.add(remote.lower())
            except FastError as e:
                item.state, item.code = "error", e.code
            items.append(item)
            if len(items) > MAX_TOTAL:
                raise Stop("io")
        for source in sources:
            full = _long(source)
            name = ntpath.basename(full.rstrip("\\")).rstrip(":")
            try:
                st = os.stat(full)
                if not stat.S_ISDIR(st.st_mode):
                    add(f"{base}/{name}", full, st)
                    continue
                stack = [(full, f"{base}/{name}")]
                while stack:
                    if not t.active(run):
                        raise Stop("cancelled")
                    folder, remote = stack.pop()
                    empty = True
                    try:
                        with os.scandir(folder) as it:
                            entries = list(it)
                    except OSError as e:
                        problems.append([remote, error_code(e)])
                        continue
                    for e in entries:
                        st = e.stat(follow_symlinks=False)
                        if _is_link(st) or _PARTIAL.fullmatch(e.name):
                            continue
                        empty = False
                        path = folder.rstrip("\\") + "\\" + e.name
                        if stat.S_ISDIR(st.st_mode):
                            stack.append((path, f"{remote}/{e.name}"))
                        else:
                            add(f"{remote}/{e.name}", path, st)
                    if empty:
                        folders.append(remote)
            except OSError as e:
                problems.append([name or source, error_code(e)])
        return items, folders, problems

    def _make_folders(self, t: Transfer, run: int) -> None:
        """Založí prázdne priečinky; ostatné vzniknú pri súboroch."""
        wire, attempts, base = None, [0], t.args[1].count("/") + 1
        try:
            while t.folders:
                parts = t.folders[-1].split("/")
                try:
                    if not wire:
                        wire = self._connect(t, run, attempts)
                    for n in range(base + 1, len(parts) + 1):
                        wire.send({"op": "mkdir", "path": "/".join(parts[:n])})
                        try:
                            _reply(wire)
                        except FastError as e:
                            if e.code != "exists":
                                raise
                    t.folders.pop()
                except FastError as e:
                    t.problems.append([t.folders.pop(), e.code])
                except Closed:
                    self._leave(t, wire)
                    wire = None
                    if attempts[0] >= len(self.WAITS):
                        raise Stop("offline") from None
                    attempts[0] += 1
        finally:
            self._leave(t, wire)

    # -- sťahovanie
    @staticmethod
    def _local_part(t: Transfer, i: Item) -> str:
        return f"{ntpath.dirname(i.local)}\\{part_name(t.fp, i.remote, i.size, i.mtime)}"

    def _get(self, t: Transfer, run: int, wire: Wire, job: list[Item]) -> None:
        owner, claimed, ask, req, size = object(), [], [], [], 0
        try:
            for i in job:
                part = self._local_part(t, i)
                raw = len(i.remote.encode()) + 100
                if size + raw > MAX_FRAME - 100:
                    break
                size += raw
                if not self._claim(part, owner):
                    t.end(i, "error", "busy")
                    continue
                claimed.append(part)
                offset = _part_size(part, i.size)
                ask.append((i, part, offset))
                req.append({"path": i.remote, "offset": offset, "size": i.size, "mtime": i.mtime})
            if not ask:
                return
            wire.send({"op": "get", "files": req})
            for n, (i, part, offset) in enumerate(ask):
                t.name = i.remote.rpartition("/")[2]
                gain = t.gain
                try:
                    self._get_one(t, wire, n, i, part, offset, owner, claimed)
                except Closed:
                    if t.active(run) and t.gain == gain:      # stále to padá na tom istom mieste
                        i.tries += 1
                        if i.tries >= 4:
                            t.end(i, "error", "io")
                    raise
            if _reply(wire).get("done") is not True:
                raise Closed("chýba koniec")
        finally:
            for part in claimed:
                self._release(part, owner)

    def _get_one(self, t: Transfer, wire: Wire, n: int, i: Item, part: str, offset: int, owner, claimed: list) -> None:
        head = wire.read()
        if head.get("f") != n or type(head["f"]) is not int:
            raise Closed("nečakaný súbor")
        if "err" in head:
            t.end(i, "error", head["err"] if head["err"] in CODES else "io")
            return
        start, size, mtime = head.get("offset"), head.get("size"), head.get("mtime")
        if not _is_int(size) or not _is_int(start, 0, size) or not _is_int(mtime, -11644473600, 253402300799):
            raise Closed("neplatná hlavička")
        if (size, mtime) != (i.size, i.mtime):              # medzitým sa zmenil, server ide od začiatku
            _unlink(part)
            t.resize(i, size, mtime)
            if i.versions > 20:                             # mení sa rýchlejšie, než sa stíha prenášať
                t.end(i, "error", "changed")
                raise Closed("súbor sa stále mení")
            part, offset = self._local_part(t, i), 0
            if not self._claim(part, owner):
                t.end(i, "error", "busy")
                raise Closed("obsadené")
            claimed.append(part)
        if start > offset:
            raise Closed("server preskočil dáta")
        t.at(i, start)
        out, code = None, None
        try:
            if size - start > 1 << 20 and size - start > _free_space(ntpath.dirname(part)):
                raise OSError(errno.ENOSPC, "")
            folder = ntpath.dirname(part)
            if folder not in t.made:
                os.makedirs(folder, exist_ok=True)
                t.made.add(folder)
            out = Part(part, start)
        except OSError as e:
            code = error_code(e)

        def write(data):
            nonlocal code
            if not code:
                try:
                    out.write(data)
                except OSError as e:
                    code = error_code(e)
            if code and size - start > 8 << 20:             # zvyšok sa neoplatí sťahovať naprázdno
                t.end(i, "error", code)
                raise Stop(code) if code == "nospace" else Closed("disk")
            t.add(i, len(data))
        try:
            wire.receive(size - start, write)
            while not code:
                try:
                    out.finish(i.local, mtime, False)
                    t.end(i, "done")
                    return
                except FileExistsError:
                    if self._place(i):
                        out.discard()
                        t.end(i, "skipped")
                        return
                except OSError as e:
                    code = error_code(e)
            t.end(i, "error", code)
            if code == "nospace":
                raise Stop(code)
        finally:
            if out:
                out.leave()

    # -- posielanie
    def _put(self, t: Transfer, run: int, wire: Wire, job: list[Item]) -> None:
        base = t.args[1]
        ask: list[tuple[Item, object]] = []
        req, size = [], 0
        try:
            # Protokol nevie súbor vynechať, keď už server povedal, že ho chce. Preto sa všetky otvoria vopred.
            for i in job:
                raw = len(i.remote.encode()) + 100
                if size + raw > MAX_FRAME - 100 - len(base.encode()):
                    break
                size += raw
                try:
                    file = open(i.local, "rb", buffering=0)
                except OSError as e:
                    t.end(i, "error", error_code(e))
                    continue
                ask.append((i, file))
                st = os.fstat(file.fileno())
                if (st.st_size, _mtime(st)) != (i.size, i.mtime):
                    t.resize(i, st.st_size, _mtime(st))
                req.append({"p": i.remote[len(base) + 1:], "size": i.size, "mtime": i.mtime})
            if not ask:
                return
            wire.send({"op": "put", "dir": base, "files": req})
            try:
                plan = _reply(wire)
            except FastError as e:
                raise Stop(e.code) from None
            need, skip, deny = plan.get("need"), plan.get("skip"), plan.get("deny")
            try:
                order = [n for n, _ in need] + list(skip) + [n for n, _ in deny]
                if sorted(order) != list(range(len(ask))) or any(type(n) is not int for n in order) \
                        or not all(_is_int(o, 0, ask[n][0].size) for n, o in need):
                    raise ValueError
            except (TypeError, ValueError):
                raise Closed("neplatná odpoveď") from None
            for n in skip:
                t.end(ask[n][0], "skipped")
            busy = False
            for n, code in deny:
                i = ask[n][0]
                i.tries += 1
                if code == "busy" and i.tries < 15:         # ešte ho drží naše prerušené spojenie
                    busy = True
                else:
                    t.end(i, "error", code if code in CODES else "io")
            for n, offset in need:
                i, file = ask[n]
                t.name = i.remote.rpartition("/")[2]
                t.at(i, offset)
                wire.put({"f": n})
                if offset:
                    file.seek(offset)
                gain = t.gain
                try:
                    wire.send_file(file, i.size - offset, lambda k, i=i: t.add(i, k))
                except Closed:
                    if t.active(run) and t.gain == gain:
                        i.tries += 1
                        if i.tries >= 4:
                            t.end(i, "error", "io")
                    raise
            wire.flush()
            last = _reply(wire)
            failed = last.get("failed", [])
            if last.get("done") is not True or not isinstance(failed, list):
                raise Closed("chýba koniec")
            codes = {f[0]: f[1] for f in failed if isinstance(f, list) and len(f) == 2 and type(f[0]) is int}
            for n, _ in need:
                code = codes.get(n)
                if code is None:
                    t.end(ask[n][0], "done")
                else:
                    t.end(ask[n][0], "error", code if code in CODES else "io")
        finally:
            for _, file in ask:
                file.close()
        if busy:
            end = time.monotonic() + 1
            while time.monotonic() < end and t.active(run):
                time.sleep(0.05)


def _nonce(msg: dict) -> bytes:
    if "err" in msg:
        raise FastError(msg["err"] if msg["err"] in CODES else "io")
    n = msg.get("nonce")
    if not isinstance(n, str) or not re.fullmatch("[0-9a-f]{64}", n):
        raise FastError("badrequest")
    return bytes.fromhex(n)
