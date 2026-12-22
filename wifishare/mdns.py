"""Hľadanie zariadení v sieti cez mDNS, ktoré má Windows v sebe (dnsapi.dll, od Windows 10).

Pakety posiela a prijíma služba Windows, tá má pravidlá firewallu hotové. Appka sa preto na nič
nepýta a sama nič neskenuje: oznámi sa a počúva, kto sa oznámil.
https://learn.microsoft.com/windows/win32/api/windns/

Windows volá naše funkcie zo svojich vlákien, aj dlho po zrušení. Preto:
- funkcie pre Windows sú len tri, vzniknú raz a nikdy nezaniknú,
- štruktúry každej operácie drží `_live`, kým Windows neohlási jej koniec,
- do Windows ide len číslo operácie, nikdy nie ukazovateľ na objekt Pythonu.
"""
from __future__ import annotations

import atexit
import ctypes
import ipaddress
import itertools
import logging
import socket
import threading
import time
from ctypes import POINTER, Structure, byref, c_int, c_uint64, c_ulong, c_ushort, c_void_p, c_wchar_p

log = logging.getLogger("wifishare")

SERVICE = "_wifishare._tcp"
VERSION1, PENDING, CANCELLED = 1, 9506, 1223        # DNS_QUERY_REQUEST_VERSION1, DNS_REQUEST_PENDING, ERROR_CANCELLED
TYPE_A, TYPE_PTR, TYPE_TXT, TYPE_SRV = 1, 12, 16, 33
FREE_RECORD_LIST = 1                                # DnsFreeRecordList

dns = ctypes.WinDLL("dnsapi")


# --------------------------------------------------------------------------- windns.h
class _Instance(Structure):
    _fields_ = [("name", c_wchar_p), ("host", c_wchar_p), ("ip4", POINTER(c_ulong)), ("ip6", c_void_p),
                ("port", c_ushort), ("priority", c_ushort), ("weight", c_ushort), ("count", c_ulong),
                ("keys", POINTER(c_wchar_p)), ("values", POINTER(c_wchar_p)), ("index", c_ulong)]


class _Record(Structure):
    pass


_Record._fields_ = [("next", POINTER(_Record)), ("name", c_wchar_p), ("type", c_ushort), ("size", c_ushort),
                    ("flags", c_ulong), ("ttl", c_ulong), ("reserved", c_ulong), ("ptr", c_wchar_p)]
_Done = ctypes.WINFUNCTYPE(None, c_ulong, c_void_p, POINTER(_Instance))
_Browsed = ctypes.WINFUNCTYPE(None, c_ulong, c_void_p, POINTER(_Record))


class _RegisterRequest(Structure):
    _fields_ = [("version", c_ulong), ("index", c_ulong), ("instance", POINTER(_Instance)), ("callback", _Done),
                ("context", c_void_p), ("credentials", c_void_p), ("unicast", c_int)]


class _BrowseRequest(Structure):
    _fields_ = [("version", c_ulong), ("index", c_ulong), ("query", c_wchar_p), ("callback", _Browsed),
                ("context", c_void_p)]


class _ResolveRequest(Structure):
    _fields_ = [("version", c_ulong), ("index", c_ulong), ("query", c_wchar_p), ("callback", _Done),
                ("context", c_void_p)]


class _Cancel(Structure):
    _fields_ = [("reserved", c_void_p)]


dns.DnsServiceRegister.argtypes = dns.DnsServiceDeRegister.argtypes = [POINTER(_RegisterRequest), POINTER(_Cancel)]
dns.DnsServiceRegister.restype = dns.DnsServiceDeRegister.restype = c_ulong
dns.DnsServiceBrowse.argtypes, dns.DnsServiceBrowse.restype = [POINTER(_BrowseRequest), POINTER(_Cancel)], c_ulong
dns.DnsServiceBrowseCancel.argtypes, dns.DnsServiceBrowseCancel.restype = [POINTER(_Cancel)], c_ulong
dns.DnsServiceResolve.argtypes, dns.DnsServiceResolve.restype = [POINTER(_ResolveRequest), POINTER(_Cancel)], c_ulong
dns.DnsServiceResolveCancel.argtypes, dns.DnsServiceResolveCancel.restype = [POINTER(_Cancel)], c_ulong
dns.DnsServiceFreeInstance.argtypes, dns.DnsServiceFreeInstance.restype = [c_void_p], None
dns.DnsFree.argtypes, dns.DnsFree.restype = [c_void_p, c_int], None


# --------------------------------------------------------------------------- operácie
class _Op:
    """Jedno volanie Windows a všetko, čo pri ňom musí ostať v pamäti."""

    def __init__(self, handler, request):
        self.id = next(_ids)
        self.handler, self.request, self.cancel = handler, request, _Cancel()
        self.keep: tuple = ()
        self.canceled = False
        request.version, request.context = VERSION1, self.id
        _live[self.id] = self

    def end(self) -> None:
        _live.pop(self.id, None)


_ids = itertools.count(1)
_live: dict[int, _Op] = {}


@_Done
def _on_done(status, context, instance):
    data = None
    if instance:
        try:
            i = instance.contents
            data = {"name": i.name or "", "port": i.port, "host": i.host or "",
                    "addrs": [_ip(i.ip4.contents.value)] if i.ip4 else [],
                    "txt": {i.keys[k]: i.values[k] or "" for k in range(i.count) if i.keys[k]}}
        finally:
            dns.DnsServiceFreeInstance(instance)
    op = _live.get(context)
    if op:
        op.handler(op, status, data)


@_Browsed
def _on_browsed(status, context, record):
    found = []
    try:
        node = record
        while node:
            r = node.contents
            data = ctypes.addressof(r) + _Record.ptr.offset
            if r.type == TYPE_PTR:
                value = r.ptr
            elif r.type == TYPE_SRV:                # DNS_SRV_DATAW: cieľ, priorita, váha, port
                value = (r.ptr, c_ushort.from_address(data + ctypes.sizeof(c_void_p) + 4).value)
            elif r.type == TYPE_TXT:                # DNS_TXT_DATAW: počet, pole reťazcov
                count = min(c_ulong.from_address(data).value, 64)
                value = list((c_wchar_p * count).from_address(data + ctypes.sizeof(c_void_p)))
            elif r.type == TYPE_A:
                value = _ip(c_ulong.from_address(data).value)
            else:
                value = None
            if value is not None:
                found.append((r.type, (r.name or "").lower(), r.ttl, value))
            node = r.next
    finally:
        if record:
            dns.DnsFree(record, FREE_RECORD_LIST)
    op = _live.get(context)
    if op:
        op.handler(op, status, found)


def _ip(value: int) -> str:
    return socket.inet_ntoa(value.to_bytes(4, "little"))


class _Row(Structure):                              # MIB_IPADDRROW
    _fields_ = [("addr", c_ulong), ("index", c_ulong), ("mask", c_ulong), ("broadcast", c_ulong),
                ("reassembly", c_ulong), ("unused", c_ushort), ("type", c_ushort)]


def interface_index(ip: str) -> int | None:
    iphlpapi, size = ctypes.WinDLL("iphlpapi"), c_ulong(0)
    iphlpapi.GetIpAddrTable(None, byref(size), 0)
    size.value += 1024
    buffer = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetIpAddrTable(buffer, byref(size), 0) != 0:
        return None
    rows = (_Row * c_ulong.from_buffer(buffer).value).from_buffer(buffer, 4)
    return next((r.index for r in rows if _ip(r.addr) == ip), None)


def label(name: str) -> str:
    """Meno do jednej časti DNS: najviac 63 bajtov aj s príponou, ktorú pri zhode pridá Windows."""
    name = "".join(c for c in name if c.isprintable()).strip()[:40]
    return name.encode("utf-8", "ignore")[:58].decode("utf-8", "ignore").strip() or "WiFi Share"


# --------------------------------------------------------------------------- hľadanie
class Discovery:
    """Oznamovanie a hľadanie na jednom rozhraní. Pri volaní Windows sa nikdy nedrží zámok:
    Windows môže našu funkciu zavolať ešte skôr, než sa volanie vráti."""

    ASK_AFTER = 45          # s bez správy, potom sa na zariadenie opýta
    ANSWER = 6              # s na odpoveď
    LOST = 2                # toľko otázok bez odpovede a zariadenie zmizne zo zoznamu
    FORGET = 3600           # s, dokedy sa ešte pýta na zmiznuté

    def __init__(self, ip: str, changed=lambda: None, service: str = SERVICE):
        self.ip, self.changed, self.domain = ip, changed, f"{service}.local"
        self.index = interface_index(ip)
        self.lock = threading.Lock()
        self.found: dict[str, dict] = {}
        self.browser: _Op | None = None
        self.advert: _Op | None = None
        self.want: tuple | None = None              # (meno, port, txt), čo má byť oznámené
        self.stopping = threading.Event()

    # -- oznámenie
    def advertise(self, name: str, port: int, txt: dict[str, str]) -> None:
        self.withdraw()
        self.want = (name, port, txt)
        if self.index is not None:
            self._register()

    def _register(self) -> None:
        name, port, txt = self.want
        inst = _Instance(name=f"{label(name)}.{self.domain}", host=f"{socket.gethostname()}.local", port=port,
                         count=len(txt), index=self.index)
        ip = c_ulong(int.from_bytes(socket.inet_aton(self.ip), "little"))
        inst.ip4 = ctypes.pointer(ip)
        inst.keys, inst.values = (c_wchar_p * len(txt))(*txt), (c_wchar_p * len(txt))(*txt.values())
        op = _Op(self._registered, _RegisterRequest(index=self.index, callback=_on_done))
        op.request.instance = ctypes.pointer(inst)
        op.keep, op.state, op.gone = (inst, ip), "pending", threading.Event()
        with self.lock:
            self.advert = op
        status = dns.DnsServiceRegister(byref(op.request), byref(op.cancel))
        if status != PENDING:
            log.warning("mDNS: oznámenie zlyhalo (%s)", status)
            self._drop_advert(op)

    def _registered(self, op: _Op, status: int, data: dict | None) -> None:
        with self.lock:
            leaving = op.state == "leaving"
            if op.state == "pending" and status == 0:
                op.state = "on"
                if data and data["name"]:           # pri zhode mien Windows meno zmení a zrušiť sa dá len to nové
                    op.keep[0].name = data["name"]
            unwanted = op.canceled and op.state == "on"
        if leaving or status != 0:
            if status not in (0, CANCELLED):
                log.warning("mDNS: Windows hlási stav %s", status)
            self._drop_advert(op)
        elif unwanted:
            self._deregister(op)

    def _drop_advert(self, op: _Op) -> None:
        op.end()
        op.gone.set()
        with self.lock:
            if self.advert is op:
                self.advert = None

    def _deregister(self, op: _Op) -> None:
        with self.lock:
            if op.state != "on":
                return
            op.state = "leaving"
        if dns.DnsServiceDeRegister(byref(op.request), None) != PENDING:
            self._drop_advert(op)

    def withdraw(self) -> threading.Event | None:
        """Stiahne oznámenie. Vráti udalosť, ktorá nastane, keď je naozaj preč."""
        with self.lock:
            op, self.advert, self.want = self.advert, None, None
            if not op:
                return None
            op.canceled = True
        self._deregister(op)                        # ešte nedokončené oznámenie zruší _registered
        return op.gone

    # -- hľadanie
    def start(self) -> None:
        if self.index is None:
            log.warning("mDNS: rozhranie sa nenašlo")
            return
        self._browse()
        threading.Thread(target=self._keep, daemon=True, name="mdns").start()

    def _browse(self) -> None:
        op = _Op(self._browsed, _BrowseRequest(index=self.index, query=self.domain, callback=_on_browsed))
        self.browser = op
        status = dns.DnsServiceBrowse(byref(op.request), byref(op.cancel))
        if status != PENDING:
            log.warning("mDNS: hľadanie zlyhalo (%s)", status)
            self.browser = None
            op.end()

    def _browsed(self, op: _Op, status: int, records: list) -> None:
        if status == CANCELLED:
            op.end()
            return
        if op.canceled or status != 0:
            return
        hosts: dict[str, list[str]] = {}
        for kind, name, ttl, value in records:
            if kind == TYPE_A and ttl and value not in hosts.setdefault(name, []):
                hosts[name].append(value)
        ask, changed = [], False
        for kind, name, ttl, full in records:
            if kind != TYPE_PTR or name.rstrip(".") != self.domain.lower() or not full:
                continue
            key = full.lower()
            if not ttl:
                with self.lock:
                    changed |= self.found.pop(key, None) is not None
                continue
            srv = next((v for k, n, t, v in records if k == TYPE_SRV and n == key and t), None)
            txt = next((v for k, n, t, v in records if k == TYPE_TXT and n == key and t), None)
            addrs = hosts.get((srv[0] or "").lower(), []) if srv else []
            if srv and txt is not None and addrs:
                pairs = (t.partition("=") for t in txt if t)
                changed |= self._seen(full, srv[1], addrs, {k: v for k, _, v in pairs})
            else:
                ask.append(full)
        for full in ask:
            self._ask(full)
        if changed:
            self.changed()

    def _seen(self, full: str, port: int, addrs: list[str], txt: dict) -> bool:
        name = full[:-len(self.domain) - 1] if full.lower().endswith("." + self.domain.lower()) else full
        with self.lock:
            if len(self.found) >= 200 and full.lower() not in self.found:
                return False
            old = self.found.get(full.lower())
            new = {"full": full, "name": name, "port": port, "addrs": addrs, "txt": txt}
            same = old and not old["lost"] and all(old[k] == new[k] for k in new)
            self.found[full.lower()] = new | {"seen": time.monotonic(), "asked": 0.0, "missed": 0, "lost": False}
        return not same

    def devices(self) -> list[dict]:
        with self.lock:
            return [{k: d[k] for k in ("name", "port", "addrs", "txt")} for d in self.found.values() if not d["lost"]]

    # -- otázka na jedno zariadenie
    def _ask(self, full: str) -> None:
        op = _Op(self._answered, _ResolveRequest(index=self.index, query=full, callback=_on_done))
        op.full, op.done, op.lock = full, False, threading.Lock()
        status = dns.DnsServiceResolve(byref(op.request), byref(op.cancel))
        if status != PENDING:
            op.end()
            self._missed(full)
            return
        timer = threading.Timer(self.ANSWER, self._give_up, (op,))
        timer.daemon = True
        timer.start()

    def _answered(self, op: _Op, status: int, data: dict | None) -> None:
        with op.lock:
            first, op.done = not op.done, True
        if first and not self.stopping.is_set():
            if status == 0 and data and data["addrs"]:
                if self._seen(op.full, data["port"], data["addrs"], data["txt"]):
                    self.changed()
            else:
                self._missed(op.full)
        op.end()                                    # Windows sa ozve práve raz: odpoveďou alebo zrušením

    def _give_up(self, op: _Op) -> None:
        with op.lock:
            if op.done:
                return
            op.canceled = True
        dns.DnsServiceResolveCancel(byref(op.cancel))       # pamäť uvoľní až záverečné volanie s ERROR_CANCELLED

    def _missed(self, full: str) -> None:
        with self.lock:
            d = self.found.get(full.lower())
            if not d:
                return
            d["missed"] += 1
            changed = d["missed"] >= self.LOST and not d["lost"]
            d["lost"] |= changed
        if changed:
            self.changed()

    def _keep(self) -> None:
        while not self.stopping.wait(5):
            now, ask = time.monotonic(), []
            with self.lock:
                for key, d in list(self.found.items()):
                    if d["lost"] and now - d["seen"] > self.FORGET:
                        del self.found[key]
                    elif now - max(d["seen"], d["asked"]) > (self.ASK_AFTER if not d["missed"] or d["lost"] else 2):
                        d["asked"] = now + self.ANSWER
                        ask.append(d["full"])
                missing = self.want and not self.advert
            for full in ask:
                self._ask(full)
            if missing and not self.stopping.is_set():
                self._register()

    def stop(self, wait: float = 0.4) -> None:
        self.stopping.set()
        gone = self.withdraw()
        op, self.browser = self.browser, None
        if op:
            op.canceled = True
            dns.DnsServiceBrowseCancel(byref(op.cancel))
        if gone:
            gone.wait(wait)
        with self.lock:
            self.found.clear()


@atexit.register
def _bye() -> None:
    """Windows nesmie volať do Pythonu, ktorý končí."""
    ops = list(_live.values())
    for op in ops:
        if isinstance(op.request, _BrowseRequest) and not op.canceled:
            op.canceled = True
            dns.DnsServiceBrowseCancel(byref(op.cancel))
    end = time.monotonic() + 0.5
    while any(op.canceled and op.id in _live for op in ops) and time.monotonic() < end:
        time.sleep(0.02)
