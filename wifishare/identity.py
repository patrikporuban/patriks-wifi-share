"""Totožnosť zariadenia: kľúč P-256 a certifikát, ktorý si podpísalo samo.

Kľúč vytvorí a certifikát podpíše Windows (CNG, bcrypt.dll). Nič sa neukladá do úložiska
certifikátov, všetko je v jednom súbore PEM v priečinku appky.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import os
import re
import secrets
import ssl
from ctypes import byref, c_ulong, c_void_p, c_wchar_p
from dataclasses import dataclass
from pathlib import Path

FILE = "identity.pem"
MAX_CERT = 16 * 1024

OID_EC = bytes.fromhex("06072a8648ce3d0201")
OID_P256 = bytes.fromhex("06082a8648ce3d030107")
OID_ECDSA_SHA256 = bytes.fromhex("06082a8648ce3d040302")
OID_CN = bytes.fromhex("0603550403")
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B


@dataclass(frozen=True)
class Identity:
    path: Path          # PEM s kľúčom aj certifikátom, priamo pre SSLContext.load_cert_chain
    cert: bytes         # DER
    fp: str


def fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


# --------------------------------------------------------------------------- DER
def _tlv(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    n = len(body)
    if n < 128:
        return bytes([tag, n]) + body
    size = n.to_bytes((n.bit_length() + 7) // 8)
    return bytes([tag, 0x80 | len(size)]) + size + body


def _int(n: int) -> bytes:
    return _tlv(0x02, n.to_bytes(n.bit_length() // 8 + 1))


def _read(data: bytes, pos: int, end: int, tag: int | None = None) -> tuple[int, int, int]:
    """(značka, začiatok obsahu, koniec obsahu); pri neplatnom DER vyhodí ValueError."""
    if pos + 2 > end or (tag is not None and data[pos] != tag):
        raise ValueError("DER")
    size, start = data[pos + 1], pos + 2
    if size >= 0x80:
        n = size & 0x7F
        if not 1 <= n <= 3 or start + n > end:
            raise ValueError("DER")
        size = int.from_bytes(data[start:start + n])
        start += n
        if size < 0x80 or size >> (8 * (n - 1)) == 0:       # DER pozná len najkratší zápis dĺžky
            raise ValueError("DER")
    if start + size > end:
        raise ValueError("DER")
    return data[pos], start, start + size


def is_p256_cert(der: bytes) -> bool:
    """Je to práve jeden certifikát X.509 s platným verejným kľúčom P-256?"""
    if not isinstance(der, bytes) or not 64 <= len(der) <= MAX_CERT:
        return False
    try:
        _, pos, end = _read(der, 0, len(der), 0x30)
        if end != len(der):
            return False
        _, tbs, tbs_end = _read(der, pos, end, 0x30)
        alg = _read(der, tbs_end, end, 0x30)[2]
        if _read(der, alg, end, 0x03)[2] != end:
            return False
        pos = tbs
        if der[pos] == 0xA0:                                # verzia, v najstarších certifikátoch chýba
            pos = _read(der, pos, tbs_end)[2]
        for tag in (0x02, 0x30, 0x30, 0x30, 0x30):          # číslo, algoritmus, vydavateľ, platnosť, predmet
            pos = _read(der, pos, tbs_end, tag)[2]
        _, pos, end = _read(der, pos, tbs_end, 0x30)
        _, a, b = _read(der, pos, end, 0x30)
        if der[a:b] != OID_EC + OID_P256:
            return False
        _, a, b = _read(der, b, end, 0x03)
        point = der[a:b]
        if b != end or len(point) != 66 or point[:2] != b"\0\x04":
            return False
        x, y = int.from_bytes(point[2:34]), int.from_bytes(point[34:])
        if x >= P or y >= P or (y * y - (x * x * x - 3 * x + B)) % P:
            return False
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_verify_locations(cadata=der)      # prečíta ho aj OpenSSL
        return True
    except (ValueError, IndexError, ssl.SSLError):
        return False


# --------------------------------------------------------------------------- CNG
def _check(status: int) -> None:
    if status:
        raise OSError(f"CNG 0x{status & 0xFFFFFFFF:08x}")


class _Key:
    """Jednorazový kľúč v pamäti."""

    def __init__(self):
        self.dll = ctypes.WinDLL("bcrypt")
        self.alg, self.key = c_void_p(), c_void_p()
        _check(self.dll.BCryptOpenAlgorithmProvider(byref(self.alg), c_wchar_p("ECDSA_P256"), None, 0))
        _check(self.dll.BCryptGenerateKeyPair(self.alg, byref(self.key), 256, 0))
        _check(self.dll.BCryptFinalizeKeyPair(self.key, 0))
        blob, got = ctypes.create_string_buffer(8 + 96), c_ulong()
        _check(self.dll.BCryptExportKey(self.key, None, c_wchar_p("ECCPRIVATEBLOB"), blob, len(blob), byref(got), 0))
        if got.value != 104 or blob.raw[:8] != b"ECS2\x20\0\0\0":
            raise OSError("CNG: neznámy tvar kľúča")
        self.point, self.d = b"\x04" + blob.raw[8:72], blob.raw[72:104]

    def sign(self, data: bytes) -> bytes:
        digest = hashlib.sha256(data).digest()
        out, got = ctypes.create_string_buffer(64), c_ulong()
        _check(self.dll.BCryptSignHash(self.key, None, digest, 32, out, 64, byref(got), 0))
        return _tlv(0x30, _int(int.from_bytes(out.raw[:32])), _int(int.from_bytes(out.raw[32:])))

    def private_der(self) -> bytes:                          # SEC1
        return _tlv(0x30, _int(1), _tlv(0x04, self.d), _tlv(0xA0, OID_P256), _tlv(0xA1, _tlv(0x03, b"\0", self.point)))

    def close(self) -> None:
        self.dll.BCryptDestroyKey(self.key)
        self.dll.BCryptCloseAlgorithmProvider(self.alg, 0)


def make_cert(key: _Key, subject: str = "WiFi Share", not_before: str = "20200101000000Z",
              not_after: str = "99991231235959Z", serial: int | None = None, extensions: bytes = b"") -> bytes:
    """Dátumy, meno ani rozšírenia protokol neberie do úvahy; parametre sú pre testy."""
    name = _tlv(0x30, _tlv(0x31, _tlv(0x30, OID_CN, _tlv(0x0C, subject.encode()))))

    def when(t: str) -> bytes:                               # do roku 2049 predpisuje X.509 krátky zápis
        return _tlv(0x17, t[2:].encode()) if t < "2050" else _tlv(0x18, t.encode())
    alg = _tlv(0x30, OID_ECDSA_SHA256)
    tbs = _tlv(0x30, _tlv(0xA0, _int(2)), _int(serial or secrets.randbits(127) | 1), alg, name,
               _tlv(0x30, when(not_before), when(not_after)), name,
               _tlv(0x30, _tlv(0x30, OID_EC, OID_P256), _tlv(0x03, b"\0", key.point)),
               _tlv(0xA3, _tlv(0x30, extensions)) if extensions else b"")
    return _tlv(0x30, tbs, alg, _tlv(0x03, b"\0", key.sign(tbs)))


def _pem(label: str, der: bytes) -> str:
    text = base64.b64encode(der).decode()
    return "\n".join([f"-----BEGIN {label}-----", *re.findall(".{1,64}", text), f"-----END {label}-----", ""])


def create(path: Path, **options) -> Identity:
    key = _Key()
    try:
        cert = make_cert(key, **options)
        pem = _pem("EC PRIVATE KEY", key.private_der()) + _pem("CERTIFICATE", cert)
    finally:
        key.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(pem, "ascii")
    tmp.replace(path)
    return Identity(path, cert, fingerprint(cert))


def load(home: Path) -> Identity:
    """Načíta totožnosť, pri prvom spustení ju vytvorí. Poškodený súbor odloží bokom."""
    path = Path(home) / FILE
    try:
        text = path.read_text("ascii")
    except FileNotFoundError:
        return create(path)
    except UnicodeDecodeError:
        text = ""
    try:
        cert = ssl.PEM_cert_to_DER_cert(text[text.index("-----BEGIN CERTIFICATE-----"):])
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)       # overí aj to, že kľúč patrí k certifikátu
        if is_p256_cert(cert):
            return Identity(path, cert, fingerprint(cert))
    except (ValueError, ssl.SSLError):
        pass
    os.replace(path, path.with_suffix(".bad"))
    return create(path)
