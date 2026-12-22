"""Pripojené siete priamo z Windows (Network List Manager + IP Helper), v milisekundách.

Názov siete je názov profilu vo Windows, pri Wi-Fi teda SSID, prípadne s číslom („Doma 2“),
keď ide o inú sieť s rovnakým menom. Netreba povolenie polohy ako pri `netsh wlan`.
"""
from __future__ import annotations

import ctypes
import ipaddress
import uuid
from ctypes import POINTER, byref, c_char, c_int, c_long, c_ubyte, c_uint, c_ulong, c_void_p, c_wchar_p, wintypes
from dataclasses import dataclass

ole32, oleaut32, iphlpapi = ctypes.OleDLL("ole32"), ctypes.WinDLL("oleaut32"), ctypes.WinDLL("iphlpapi")
oleaut32.SysFreeString.argtypes = [c_void_p]
Guid = c_ubyte * 16


@dataclass
class Network:
    name: str
    alias: str
    category: str
    ip: str | None
    prefix: int | None

    @property
    def subnet(self) -> ipaddress.IPv4Network | None:
        if not self.ip or self.prefix is None:
            return None
        return ipaddress.ip_network(f"{self.ip}/{self.prefix}", strict=False)


# --------------------------------------------------------------------------- COM
def _guid(text: str) -> Guid:
    return Guid(*uuid.UUID(text).bytes_le)


def _call(obj: c_void_p, slot: int, *args) -> int:
    """Zavolá metódu COM objektu podľa poradia v rozhraní; pri chybe vyhodí OSError."""
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *(type(a) if isinstance(a, ctypes._SimpleCData) else c_void_p
                                                         for a in args))(vtable[slot])
    return fn(obj, *args)


def _release(obj: c_void_p) -> None:
    if obj:
        vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(c_ulong, c_void_p)(vtable[2])(obj)


def _profiles() -> dict[str, tuple[str, int]]:
    """{GUID adaptéra: (názov siete, kategória)}"""
    out: dict[str, tuple[str, int]] = {}
    ctypes.windll.ole32.CoInitializeEx(None, 0)          # opakované volanie v tom istom vlákne nevadí
    manager, connections = c_void_p(), c_void_p()
    try:
        ole32.CoCreateInstance(byref(_guid("DCB00C01-570F-4A9B-8D69-199FDBA5723B")), None, 23,
                               byref(_guid("DCB00000-570F-4A9B-8D69-199FDBA5723B")), byref(manager))
        _call(manager, 9, byref(connections))            # INetworkListManager::GetNetworkConnections
        while True:
            conn, got, network, bstr = c_void_p(), c_ulong(), c_void_p(), c_void_p()
            _call(connections, 8, c_ulong(1), byref(conn), byref(got))         # Next
            if not got.value:
                return out
            try:
                adapter, category = Guid(), c_int()
                _call(conn, 12, byref(adapter))          # INetworkConnection::GetAdapterId
                _call(conn, 7, byref(network))           # INetworkConnection::GetNetwork
                _call(network, 7, byref(bstr))           # INetwork::GetName
                _call(network, 18, byref(category))      # INetwork::GetCategory
                name = ctypes.cast(bstr, c_wchar_p).value or ""
                out[str(uuid.UUID(bytes_le=bytes(adapter))).lower()] = (name, category.value)
            finally:
                oleaut32.SysFreeString(bstr)
                _release(network)
                _release(conn)
    finally:
        _release(connections)
        _release(manager)


# --------------------------------------------------------------------------- IP Helper
class _Addr(ctypes.Structure):
    pass


_Addr._fields_ = [("next", POINTER(_Addr)), ("ip", c_char * 16), ("mask", c_char * 16), ("context", wintypes.DWORD)]


class _Adapter(ctypes.Structure):
    pass


_Adapter._fields_ = [
    ("next", POINTER(_Adapter)), ("combo", wintypes.DWORD), ("name", c_char * 260), ("description", c_char * 132),
    ("mac_len", c_uint), ("mac", c_ubyte * 8), ("index", wintypes.DWORD), ("type", c_uint), ("dhcp", c_uint),
    ("current", c_void_p), ("addresses", _Addr), ("gateways", _Addr), ("dhcp_server", _Addr), ("wins", wintypes.BOOL),
    ("wins1", _Addr), ("wins2", _Addr), ("lease", ctypes.c_int64), ("expires", ctypes.c_int64),
]
ETHERNET, WIFI = 6, 71
VIRTUAL = ("virtual", "tap-", "wintun", "vpn", "hyper-v")


def _addresses(first: _Addr):
    node = first
    while True:
        ip = node.ip.decode()
        if ip and ip != "0.0.0.0":
            yield ip, node.mask.decode()
        if not node.next:
            return
        node = node.next.contents


def current_networks() -> list[Network]:
    """Len skutočné adaptéry s bránou. Bez brány Windows sieť nerozpozná a rôzne siete majú rovnaký
    názov „Neidentifikovaná sieť“, takže by sa im nedalo dôverovať podľa názvu."""
    profiles = _profiles()
    if not profiles:
        return []
    size = c_ulong(0)
    iphlpapi.GetAdaptersInfo(None, byref(size))
    buffer = ctypes.create_string_buffer(size.value + 4096)
    size.value += 4096
    if iphlpapi.GetAdaptersInfo(buffer, byref(size)) != 0:
        return []
    out, node = [], ctypes.cast(buffer, POINTER(_Adapter))
    while node:
        a, node = node.contents, node.contents.next
        description = a.description.decode("mbcs", "replace")
        name, category = profiles.get(a.name.decode().strip("{}").lower(), ("", 0))
        address = next(_addresses(a.addresses), None)
        if (a.type not in (ETHERNET, WIFI) or any(v in description.lower() for v in VIRTUAL)
                or not address or address[0].startswith("169.254.") or not any(_addresses(a.gateways))
                or not name or name.rstrip().endswith(("...", "…"))):       # „Identifikuje sa…“
            continue
        out.append(Network(name, "Wi-Fi" if a.type == WIFI else "Ethernet", ("Public", "Private", "Domain")[category],
                           address[0], ipaddress.ip_network(f"0.0.0.0/{address[1]}").prefixlen))
    return out


if __name__ == "__main__":
    print(current_networks())
