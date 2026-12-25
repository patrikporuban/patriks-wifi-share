"""WiFi Share – jadro: konfigurácia, detekcia siete, FTP server, rýchly režim, autoštart, firewall."""
from __future__ import annotations

import ctypes
import io
import ipaddress
import json
import logging
import os
import queue
import re
import secrets
import socket
import string
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.filesystems import AbstractedFS
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import ThreadedFTPServer

import update
import lang
from lang import tr
from networks import Network, current_networks

try:
    from OpenSSL import SSL
    from pyftpdlib.handlers import TLS_FTPHandler
except ImportError:
    SSL = TLS_FTPHandler = None

try:
    import fast
    import sync
    FAST_MISSING = None
except Exception as e:  # noqa: BLE001 – bez rýchleho režimu appka ďalej zdieľa cez FTP
    fast, sync, FAST_MISSING = None, None, repr(e)

APP_NAME = "WiFiShare"
try:      # číslo verzie dopĺňa build.ps1, zo zdrojových súborov beží vývojová verzia
    VERSION = (Path(__file__).resolve().parent / "version.txt").read_text("utf-8").strip()
except OSError:
    VERSION = ""
APP_TITLE = "Patrik's WiFi Share"
HOME = Path(os.environ.get("WIFISHARE_HOME") or Path(os.environ["APPDATA"]) / APP_NAME)
CONFIG_PATH = HOME / "config.json"
ROOT_DIR = HOME / "root"          # virtuálny koreň: obsahuje junctiony na zdieľané priečinky
LOG_PATH = HOME / "wifishare.log"
FIREWALL_RULE = "WiFi Share (FTP)"
THEME_IDS = ("royal", "midnight", "lagoon", "forest", "dusk", "graphite")
BACKGROUNDS = ("none", "dots", "waves", "veil")
PACKAGED = bool(getattr(sys, "frozen", False))
NOTE_MAX = 65536                  # bajty textu, viac protokol nedovolí
NOTES_KEPT = 50                   # prijaté texty sú len v pamäti, najstaršie nad tento počet sa zahodia
PATHS_MAX = 20000                 # súbory naraz pustené do okna alebo poslané z Prieskumníka
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000

# Práva pyftpdlib podľa režimu priečinka
PERMS = {
    "read": "elr",              # len stiahnuť
    "upload": "elrwmMT",         # stiahnuť + nahrať nové; prepis existujúceho blokuje ftp_STOR
    "full": "elradfmwMT",       # všetko vrátane mazania a premenovania
}

log = logging.getLogger("wifishare")


# --------------------------------------------------------------------------- config
@dataclass
class Share:
    path: str
    name: str
    mode: str = "read"
    enabled: bool = True


@dataclass
class Config:
    enabled: bool = False                 # hlavný vypínač
    autostart: bool = False
    language: str = field(default_factory=lambda: lang.DEFAULT)   # en, sk, cs. Číta ho aj plugin, preto je hneď na začiatku.
    port: int = 2121
    passive_from: int = 60000
    passive_to: int = 60050
    username: str = "share"
    password: str = field(default_factory=lambda: gen_password())
    # názov siete → {"allow": bool, "folders": {cesta: "read" | "upload" | "full" | "off"}}
    # Čo v "folders" nie je, platí ako všade. Sieť, ktorá tu chýba, je nová a nezdieľa sa v nej.
    networks: dict[str, dict] = field(default_factory=dict)
    theme: str = "royal"
    background: str = "dots"
    sounds: bool = True
    view3d: bool = False                  # 3D pohľad, platí len pre toto okno
    device_names: dict[str, str] = field(default_factory=dict)   # IP → vlastný názov
    device_name: str = field(default_factory=lambda: clean_name(socket.gethostname()) or tr("Počítač"))
    fast_port: int = 2122
    discover: bool = True                 # mDNS: hľadať zariadenia v sieti a byť nájditeľný
    ftp: bool = True                      # pre zariadenia bez appky
    ftp_plain: bool = False               # pustiť aj bez šifrovania (Prieskumník vo Windows FTPS nevie)
    share_look: bool = True               # rovnaký vzhľad na prepojených zariadeniach
    look_at: int = 0                      # kedy používateľ naposledy zmenil vzhľad
    send_to: bool | None = None           # položka v ponuke Poslať do; None = zapnuté len v zabalenom programe
    last_folder: dict[str, str] = field(default_factory=dict)    # zariadenie → priečinok, kam sa naposledy posielalo
    update_notice: bool = True
    update_at: int = 0                    # kedy sa appka naposledy pýtala GitHubu
    update_latest: str = ""
    shares: list[Share] = field(default_factory=list)

    @classmethod
    def load(cls) -> "Config":
        try:
            raw = json.loads(CONFIG_PATH.read_text("utf-8"))
        except (OSError, ValueError):
            cfg = cls()
            cfg.save()
            return cfg
        shares = [Share(**s) for s in raw.pop("shares", [])]
        for name in raw.pop("trusted_networks", []):         # konfigurácia z prvej verzie
            raw.setdefault("networks", {})[name] = {"allow": True, "folders": {}}
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        cfg = cls(**known, shares=shares)
        if not isinstance(cfg.last_folder, dict):
            cfg.last_folder = {}
        if cfg.fast_port == cfg.port:                        # vlastný FTP port z čias pred rýchlym režimom
            cfg.fast_port += 1
        return cfg

    @property
    def send_to_on(self) -> bool:
        return PACKAGED if self.send_to is None else self.send_to is True

    @property
    def look(self) -> dict:
        return {"theme": self.theme, "background": self.background, "sounds": self.sounds, "at": self.look_at}

    def save(self) -> None:
        HOME.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), "utf-8")
        tmp.replace(CONFIG_PATH)


def gen_password(n: int = 10) -> str:
    alphabet = string.ascii_letters + string.digits
    alphabet = "".join(c for c in alphabet if c not in "0O1lI")
    return "".join(secrets.choice(alphabet) for _ in range(n))


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "share"


def clean_name(name) -> str:
    """Názov zariadenia bez riadiacich a smer textu meniacich znakov, najviac 40 znakov."""
    text = "".join(c for c in str(name or "") if c.isprintable())
    return " ".join(text.split())[:40].strip()


# --------------------------------------------------------------------------- text a odkazy
def clean_text(text) -> str:
    """Text bez riadiacich znakov (okrem nového riadka a tabulátora) a bez znakov, ktoré menia smer písma:
    čo okno ukáže, to sa aj skopíruje a otvorí."""
    text = text.replace("\r\n", "\n").replace("\r", "\n") if isinstance(text, str) else ""
    text = re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", "", text)
    return text if text.strip() else ""


def links_in(text: str) -> list[dict]:
    """Odkazy http a https v texte, najviac päť. host je počítač, na ktorý adresa naozaj vedie."""
    out: list[dict] = []
    for url in re.findall(r"(?i)\bhttps?://[^\s<>\"'`{}|\\^]+", text):
        url = url.rstrip(".,;:!?")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1].rstrip(".,;:!?")
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").encode("idna").decode("ascii")
            parts.port                          # neplatný port vyhodí ValueError
        except (ValueError, UnicodeError):
            continue
        if parts.scheme in ("http", "https") and host and len(url) <= 2000 and url not in [x["url"] for x in out]:
            out.append({"url": url, "host": host})
        if len(out) == 5:
            break
    return out


class Notes:
    """Texty prijaté z prepojených zariadení. Len v pamäti: nejdú do nastavení, do denníka ani do aktivity."""

    def __init__(self):
        self.items: list[dict] = []
        self.lock = threading.Lock()

    def add(self, name: str, text: str) -> None:
        with self.lock:
            self.items.append({"id": secrets.token_hex(8), "name": name, "text": text, "links": links_in(text)})
            del self.items[:-NOTES_KEPT]

    def brief(self) -> list[dict]:
        with self.lock:
            return [{"id": n["id"], "name": n["name"]} for n in self.items]

    def get(self, id: str) -> dict | None:
        with self.lock:
            return next((n for n in self.items if n["id"] == id), None)

    def drop(self, id: str) -> None:
        with self.lock:
            self.items = [n for n in self.items if n["id"] != id]


# --------------------------------------------------------------------------- súbory na poslanie
def usable_paths(paths) -> list[str]:
    """Existujúce súbory a priečinky s úplnou cestou (C:\\... alebo \\\\server\\priečinok\\...), každý raz."""
    out: dict[str, str] = {}
    for p in paths:
        if not isinstance(p, str) or len(p) > 32767 or "\0" in p \
                or not re.match(r"[A-Za-z]:[\\/]|\\\\[^\\/?.][^\\/]*\\[^\\/]", p):
            continue
        try:
            p = os.path.normpath(p)
            if os.path.isfile(p) or os.path.isdir(p):
                out.setdefault(os.path.normcase(p), p)
        except (OSError, ValueError):
            continue
    return list(out.values())


class Parcels:
    """Cesty, ktoré čakajú na výber zariadenia. Okno pozná len číslo zásielky, počet a pár názvov."""

    def __init__(self):
        self.items: dict[str, list[str]] = {}
        self.offered: str | None = None         # zásielka z Prieskumníka, na ktorú sa má okno opýtať
        self.lock = threading.Lock()

    def add(self, paths: list[str], offer: bool = False) -> dict | None:
        paths = usable_paths(paths)
        if not paths:
            return None
        with self.lock:
            id = secrets.token_hex(8)
            if offer:
                self.items.pop(self.offered, None)
                self.offered = id
            self.items[id] = paths
            for old in [k for k in self.items if k != self.offered][:-4]:
                del self.items[old]
        return self.brief(id)

    def brief(self, id: str | None) -> dict | None:
        with self.lock:
            paths = self.items.get(id)
        return {"id": id, "count": len(paths), "names": [os.path.basename(p) or p for p in paths[:3]]} if paths else None

    def get(self, id: str) -> list[str] | None:
        with self.lock:
            return self.items.get(id)

    def drop(self, id: str) -> None:
        with self.lock:
            self.items.pop(id, None)
            if self.offered == id:
                self.offered = None


# --------------------------------------------------------------------------- QR kód
def qr_svg(text: str) -> str:
    """Tmavý kód na bielom s okrajom štyroch bodov, v každej téme rovnaký, aby ho fotoaparát prečítal."""
    import segno
    out = io.BytesIO()
    segno.make(text, error="m", micro=False).save(out, kind="svg", border=4, dark="#000000", light="#ffffff",
                                                  xmldecl=False, svgns=True, omitsize=True, nl=False)
    return out.getvalue().decode("utf-8")


# --------------------------------------------------------------------------- virtual root
def _is_junction(p: Path) -> bool:
    try:
        return os.path.isjunction(p) or p.is_symlink()
    except OSError:
        return False


def build_root(shares: list[Share]) -> dict[str, Share]:
    """Vytvorí ROOT_DIR s junctionmi na zapnuté priečinky. Vráti {cesta_junctionu: Share}."""
    ROOT_DIR.mkdir(parents=True, exist_ok=True)
    # FTP knižnica si koreň rozbalí na skutočnú cestu a podľa nej hľadá práva. Skrátený (MENO~1)
    # alebo presmerovaný profil by sa inak nezhodoval a všetko by bolo iba na čítanie.
    root = Path(os.path.realpath(ROOT_DIR))
    for entry in root.iterdir():
        if _is_junction(entry):
            os.rmdir(entry)           # odstráni len odkaz, nie obsah cieľa
        elif entry.is_dir() and not any(entry.iterdir()):
            entry.rmdir()
    mapping: dict[str, Share] = {}
    used: set[str] = set()
    for s in shares:
        if not s.enabled or not Path(s.path).is_dir():
            continue
        base = safe_name(s.name)
        name, i = base, 2
        while name.lower() in used:
            name, i = f"{base} ({i})", i + 1
        used.add(name.lower())
        link = root / name
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), s.path],
                           capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0:
            log.warning("Junction pre %s zlyhal: %s", s.path, r.stderr.strip())
            continue
        mapping[str(link)] = s
    return mapping


class MultiRootFS(AbstractedFS):
    """Povolí cesty, ktoré sa po rozbalení junctionov nachádzajú v zdieľaných priečinkoch."""
    allowed_roots: list[str] = []

    def validpath(self, path):
        if super().validpath(path):
            return True
        real = os.path.normcase(os.path.realpath(path))
        for root in self.allowed_roots:
            r = os.path.normcase(os.path.realpath(root))
            if real == r or real.startswith(r.rstrip("\\/") + os.sep):
                return True
        return False

    def listdir(self, path):
        """Bez pomocných súborov rýchleho režimu a synchronizácie."""
        return [n for n in super().listdir(path) if not n.lower().startswith(".wfs-")]


# --------------------------------------------------------------------------- server
class Activity:
    def __init__(self, maxlen: int = 60):
        self.items: deque[dict] = deque(maxlen=maxlen)
        self.lock = threading.Lock()

    def add(self, kind: str, text: str) -> None:
        with self.lock:
            self.items.appendleft({"t": time.strftime("%H:%M:%S"), "kind": kind, "text": text})
        log.info("%s %s", kind, text)

    def list(self) -> list[dict]:
        with self.lock:
            return list(self.items)


activity = Activity()


class Meter:
    """Rýchlosť z rastúceho počtu prenesených bajtov, priemer za posledné tri sekundy."""

    WINDOW = 3.0

    def __init__(self):
        self.points: dict[str, deque] = {}
        self.lock = threading.Lock()

    def rate(self, key: str, total: int | None) -> int | None:
        if total is None:
            return None
        now = time.monotonic()
        with self.lock:
            points = self.points.setdefault(key, deque(maxlen=64))
            if points and (total < points[-1][1] or now - points[-1][0] > 10):      # nové počítanie
                points.clear()
            if not points or now - points[-1][0] >= 0.1:
                points.append((now, total))
            while len(points) > 2 and now - points[1][0] >= self.WINDOW:
                points.popleft()
            span = now - points[0][0]
            return int((total - points[0][1]) / span) if span >= 0.8 else None


class Clients:
    """Prihlásené spojenia zoskupené podľa zariadenia (Prieskumník ich otvára aj viac naraz)."""

    RECENT = 4.0        # prenos ešte chvíľu svieti, aby bolo vidno aj malé súbory

    def __init__(self, links: dict[str, Share]):
        self.links = {os.path.normcase(k): v.path for k, v in links.items()}
        self.handlers: set = set()
        self.last: dict[str, dict] = {}
        self.uploaded: dict[str, str] = {}      # súbor → IP, ktorá ho odvtedy, čo server beží, nahrala
        self.hosts: dict[str, str] = {}
        self.moved: dict[str, int] = {}         # IP → bajty dokončených súborov
        self.lock = threading.Lock()

    def add(self, handler) -> None:
        ip = handler.remote_ip
        with self.lock:
            self.handlers.add(handler)
            lookup = ip not in self.hosts
            if lookup:
                self.hosts[ip] = ""
        if lookup:
            threading.Thread(target=self._resolve, args=(ip,), daemon=True).start()

    def remove(self, handler) -> None:
        with self.lock:
            self.handlers.discard(handler)

    def _resolve(self, ip: str) -> None:
        try:
            self.hosts[ip] = socket.gethostbyaddr(ip)[0].split(".")[0]
        except OSError:
            pass

    def share_of(self, path: str) -> str | None:
        path = os.path.normcase(path)
        for link, target in self.links.items():
            if path == link or path.startswith(link + os.sep):
                return target
        return None

    def touch(self, ip: str, file: str, direction: str) -> None:
        self.last[ip] = {"share": self.share_of(file), "file": os.path.basename(file),
                         "direction": direction, "at": time.time()}

    def count(self, ip: str, file: str) -> None:
        try:
            size = os.path.getsize(file)
        except OSError:
            return
        with self.lock:
            self.moved[ip] = self.moved.get(ip, 0) + size

    def list(self, names: dict[str, str]) -> list[dict]:
        with self.lock:
            handlers = list(self.handlers)
        out: dict[str, dict] = {}
        for h in handlers:
            ip = h.remote_ip
            dev = out.setdefault(ip, {"ip": ip, "name": names.get(ip) or self.hosts.get(ip) or ip,
                                      "share": None, "file": None, "direction": None,
                                      "active": False, "percent": None, "bytes": self.moved.get(ip, 0),
                                      "secure": True})
            dev["secure"] = dev["secure"] and bool(getattr(h, "_ssl_established", False))
            dc = h.data_channel
            f = getattr(dc, "file_obj", None)
            path = getattr(f, "name", None)
            if not isinstance(path, str):
                continue
            direction = "up" if dc.receive else "down"
            dev["bytes"] += dc.get_transmitted_bytes()
            self.touch(ip, path, direction)
            dev.update(share=self.share_of(path), file=os.path.basename(path),
                       direction=direction, active=True)
            if direction == "down":
                try:
                    size = os.path.getsize(path)
                    dev["percent"] = min(100, int(f.tell() * 100 / size)) if size else None
                except (OSError, ValueError):       # súbor sa medzitým zavrel
                    pass
        for ip, dev in out.items():
            last = self.last.get(ip)
            if last and not dev["active"]:
                dev.update(share=last["share"], file=last["file"], direction=last["direction"],
                           active=time.time() - last["at"] < self.RECENT)
        return sorted(out.values(), key=lambda d: d["name"].lower())


def ftps_context():
    """Certifikát pre šifrované FTP. Má vlastný kľúč, nie ten, ktorým sa preukazujú prepojené zariadenia."""
    import identity
    path = HOME / "ftps.pem"
    for fresh in (False, True):
        if fresh or not path.exists():
            identity.create(path)
        ctx = SSL.Context(SSL.TLS_SERVER_METHOD)
        ctx.set_min_proto_version(SSL.TLS1_2_VERSION)
        ctx.set_options(TLS_FTPHandler.ssl_options)
        try:
            ctx.use_certificate_chain_file(str(path))
            ctx.use_privatekey_file(str(path))
            ctx.check_privatekey()
            return ctx
        except SSL.Error:           # poškodený súbor, vytvoríme nový
            if fresh:
                raise


def make_handler(subnet: ipaddress.IPv4Network | None, clients: Clients, tls=None, plain: bool = True):
    class Handler(TLS_FTPHandler if tls else FTPHandler):
        abstracted_fs = MultiRootFS
        ssl_context = tls
        tls_control_required = tls_data_required = not plain

        def on_connect(self):
            try:
                ok = subnet is None or ipaddress.ip_address(self.remote_ip) in subnet \
                    or ipaddress.ip_address(self.remote_ip).is_loopback
            except ValueError:
                ok = False
            if not ok:
                activity.add("blocked", tr("Odmietnuté {0} (mimo lokálnej siete)", self.remote_ip))
                self.close()

        def on_login(self, username):
            clients.add(self)
            activity.add("login", tr("{0} sa pripojil", self.remote_ip))

        def on_login_failed(self, username, password):
            activity.add("blocked", tr("{0} – nesprávne heslo", self.remote_ip))

        def on_disconnect(self):
            clients.remove(self)
            if self.authenticated:
                activity.add("logout", tr("{0} sa odpojil", self.remote_ip))

        def _rel(self, path):
            try:
                return os.path.relpath(path, os.path.realpath(ROOT_DIR))
            except ValueError:
                return path

        def _may_overwrite(self, file):
            return self.authorizer.has_perm(self.username, "d", file) \
                or clients.uploaded.get(os.path.normcase(file)) == self.remote_ip

        def ftp_STOR(self, file, mode="w"):
            # Bez práva mazať sa nesmie ani prepísať existujúci súbor. Výnimka je súbor, ktorý
            # teraz nahralo to isté zariadenie: po výpadku sa musí dať poslať znova.
            if os.path.lexists(file) and not self._may_overwrite(file):
                self._restart_position = 0
                self.respond("550 File already exists.")
                activity.add("blocked", tr("Neprepísané, súbor už existuje: {0}", self._rel(file)))
                return None
            done = super().ftp_STOR(file, mode)
            if done:
                clients.uploaded[os.path.normcase(file)] = self.remote_ip
            return done

        def ftp_RMD(self, path):
            if os.path.normcase(path) in clients.links:      # samotný zdieľaný priečinok
                self.respond("550 Not enough privileges.")
                return None
            return super().ftp_RMD(path)

        def ftp_RNFR(self, path):
            if os.path.normcase(path) in clients.links:
                self.respond("550 Not enough privileges.")
                return None
            return super().ftp_RNFR(path)

        def on_file_sent(self, file):
            clients.touch(self.remote_ip, file, "down")
            clients.count(self.remote_ip, file)
            activity.add("down", f"↓ {self._rel(file)}")

        def on_file_received(self, file):
            clients.touch(self.remote_ip, file, "up")
            clients.count(self.remote_ip, file)
            activity.add("up", f"↑ {self._rel(file)}")

        def on_incomplete_file_received(self, file):
            activity.add("blocked", tr("Prerušené nahrávanie {0}", self._rel(file)))

    return Handler


class ShareServer:
    """Spúšťa/zastavuje FTP server vo vlákne."""

    def __init__(self):
        self.server: ThreadedFTPServer | None = None
        self.thread: threading.Thread | None = None
        self.bound: tuple[str, int] | None = None
        self.url: str | None = None
        self.network: str | None = None
        self.error: str | None = None
        self.clients: Clients | None = None
        self.lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.server is not None

    def start(self, cfg: Config, net: Network, shares: list[Share]) -> None:
        with self.lock:
            self._stop_locked()
            self.error = None
            mapping = build_root(shares)
            if not mapping:
                self.error = tr("Nie je vybraný žiadny priečinok")
                return
            auth = DummyAuthorizer()
            auth.add_user(cfg.username, cfg.password, str(ROOT_DIR), perm="elr")
            # override_perm() by junction rozbalil na cieľ mimo koreňa a odmietol ho,
            # has_perm() však porovnáva nerozbalené cesty – zapíšeme ich priamo.
            operms = auth.user_table[cfg.username]["operms"]
            for link, s in mapping.items():
                operms[os.path.normcase(link)] = (PERMS.get(s.mode, "elr"), True)
            MultiRootFS.allowed_roots = [s.path for s in mapping.values()]
            clients = Clients(mapping)
            tls = None
            if TLS_FTPHandler:
                try:
                    tls = ftps_context()
                except Exception:  # noqa: BLE001
                    log.exception("Certifikát pre FTP")
            if not tls and not cfg.ftp_plain:       # radšej nič ako potichu nešifrovane
                self.error = tr("Šifrované FTP sa nepodarilo pripraviť")
                return
            handler = make_handler(net.subnet, clients, tls, cfg.ftp_plain)
            handler.authorizer = auth
            handler.passive_ports = range(cfg.passive_from, cfg.passive_to + 1)
            handler.timeout = 1800
            handler.banner = "WiFi Share"      # ide do siete, preto bez mena
            handler.encoding = "utf-8"
            try:
                srv = ThreadedFTPServer((net.ip, cfg.port), handler)
            except OSError as e:
                self.error = tr("Port {0} sa nedá použiť: {1}", cfg.port, e.strerror or e)
                return
            srv.max_cons, srv.max_cons_per_ip = 40, 20
            self.server, self.bound, self.network = srv, (net.ip, cfg.port), net.name
            self.url = f"{'ftp' if cfg.ftp_plain else 'ftpes'}://{net.ip}:{cfg.port}"
            self.clients = clients
            self.thread = threading.Thread(target=srv.serve_forever, kwargs={"handle_exit": False},
                                           daemon=True, name="ftp")
            self.thread.start()
            activity.add("start", tr("Server beží na {0} ({1})", self.url, net.name))

    def stop(self, reason: str | None = None) -> None:
        with self.lock:
            if self._stop_locked():
                activity.add("stop", reason or tr("Server zastavený"))

    def _stop_locked(self) -> bool:
        if not self.server:
            return False
        try:
            self.server.close_all()
        except Exception:  # noqa: BLE001
            pass
        self.server = self.thread = self.bound = self.url = self.network = self.clients = None
        return True


# --------------------------------------------------------------------------- synchronizácia
def sync_hidden(path: str) -> bool:
    """Je to priečinok, do ktorého si synchronizácia na druhom zariadení odkladá staršie verzie, alebo niečo v ňom?"""
    return bool(sync) and sync.META in str(path).lower().split("/")


def sync_engine(node, home: Path, allowed, on_change):
    """Synchronizácia, ktorá ide do siete, len kým `allowed()` platí. Zastavený FastNode by sa totiž na poslednú
    známu adresu pripojil aj pri vypnutom zdieľaní alebo v cudzej sieti."""
    class Link(sync.Link):
        def device(self, fp):
            d = super().device(fp)
            return d and d | {"name": clean_name(d.get("name")), "online": bool(d.get("online")) and allowed()}

        @staticmethod
        def _ask(fn, *args):
            if not allowed():
                raise sync.Abort("offline")
            return sync.Link._ask(fn, *args)

        def tree(self, fp, path, alive):
            return super().tree(fp, path, lambda: alive() and allowed())

        def _move(self, t, files):
            alive, t.alive = t.alive, lambda: alive() and allowed()
            try:
                return super()._move(t, files)
            except sync.Abort as e:
                if e.code == "stopped" and alive():
                    raise sync.Abort("offline") from None
                raise

    class Engine(sync.SyncEngine):
        LINK = Link

    return Engine(node, home, on_change)


# --------------------------------------------------------------------------- controller
class Controller:
    """Drží konfiguráciu a pri zmene siete zosúladí stav servera."""

    POLL = 5             # poistka; zmenu siete ohlási Windows hneď
    POLL_FAST = 2        # chvíľu po zmene, kým sa pripojenie ustáli
    QR_GRACE = 1.2       # čakanie na ohlásené prepojenie po použití QR kódu
    SYNC_AGAIN = 3600    # plán, ktorý sa počas čakania mení, sa pri hodinách neohlási častejšie

    def __init__(self):
        HOME.mkdir(parents=True, exist_ok=True)
        self.cfg = Config.load()
        self.srv = ShareServer()
        self._meter = Meter()
        self.networks: list[Network] = []
        self.on_change = lambda: None
        self.on_new_network = lambda name: None
        self.on_pair_request = lambda name: None
        self.on_transfer_done = lambda: None
        self.on_note = lambda name: None
        self.on_sync_waiting = lambda: None
        self.notes = Notes()
        self.parcels = Parcels()
        self._qr: dict | None = None
        self._announced: set[str] = set()
        self._candidate: str | None = None
        self._fast_until = 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._sig = None
        self._fast_sig = None           # (názov siete, adresa, podsieť, port), na ktorých beží rýchly režim
        self._fast_shares = None
        self._fast_retry = 0.0
        self._fast_error: str | None = None
        self._events: queue.Queue = queue.Queue()
        self._sync_queued = False
        self._sync_told: dict[str, tuple[str, float]] = {}      # pár → plán, na ktorý už upozornenie bolo, a kedy
        self.node = self._make_node()
        self.sync = self._make_sync()

    # -- lifecycle
    def _make_node(self):
        if fast:
            try:
                node = fast.FastNode(HOME, self.cfg.device_name, lambda kind, data: self._events.put((kind, data)))
                node.share_look = self.cfg.share_look
                node.look = self.cfg.look
                # Udalosti chodia z vlákien, na ktoré čaká node.stop(); vybavuje ich preto vlastné vlákno.
                threading.Thread(target=self._event_loop, daemon=True, name="fast-events").start()
                return node
            except Exception:  # noqa: BLE001
                log.exception("Rýchly režim sa nespustil")
        else:
            log.error("Rýchly režim sa nenačítal: %s", FAST_MISSING)
        self._fast_error = tr("Rýchly režim nie je k dispozícii")
        return None

    def _make_sync(self):
        if self.node and sync:
            try:
                return sync_engine(self.node, HOME, lambda: self.fast_running, self._sync_changed)
            except Exception:  # noqa: BLE001
                log.exception("Synchronizácia sa nespustila")
        return None

    def _sync_changed(self):
        """Volá sa z vlákien synchronizácie, na ktoré čaká jej stop(). Viac zmien naraz stačí ohlásiť raz."""
        if not self._sync_queued:
            self._sync_queued = True
            self._events.put(("sync", None))

    def sync_list(self) -> list[dict]:
        try:
            return self.sync.list() if self.sync else []
        except Exception:  # noqa: BLE001
            log.exception("Stav synchronizácie")
            return []

    def _sync_state(self) -> list[dict]:
        """Do okna chodí každú chvíľu, preto bez zoznamov súborov; tie si okno vypýta, keď ich ukazuje."""
        keep = ("id", "fp", "name", "remote", "local", "state", "code", "last", "done", "total", "recent")
        return [{k: p[k] for k in keep} | {"name": p["name"] or tr("Neznáme zariadenie"), "files": p["counts"].get("files", 0),
                                           "problems": p["counts"].get("problems", 0), "conflicts": len(p["conflicts"]),
                                           "token": p["plan"]["token"] if p["plan"] else None} for p in self.sync_list()]

    def _announce_sync(self) -> None:
        """Na každý plán, ktorý čaká na potvrdenie, upozorní raz."""
        now, tell = time.monotonic(), False
        waiting = {p["id"]: p["plan"]["token"] for p in self.sync_list() if p["state"] == "waiting" and p["plan"]}
        self._sync_told = {i: t for i, t in self._sync_told.items() if i in waiting}
        for i, token in waiting.items():
            told = self._sync_told.get(i)
            if not told or told[0] != token and now - told[1] > self.SYNC_AGAIN:
                self._sync_told[i], tell = (token, now), True
        if tell:
            self.on_sync_waiting()

    def _event_loop(self):
        while True:
            kind, data = self._events.get()
            try:
                self._on_fast_event(kind, data if isinstance(data, dict) else {})
            except Exception:  # noqa: BLE001
                log.exception("Udalosť %s", kind)

    def _on_fast_event(self, kind: str, data: dict):
        if kind == "activity":              # pri malých súboroch ich sú stovky, okno si ich načíta samo
            activity.add(str(data.get("kind")), str(data.get("text")))
            return
        if kind == "sync":
            self._sync_queued = False
            self._announce_sync()
        elif kind == "look":
            self._adopt_look(data)
        elif kind == "pair_request":
            self.on_pair_request(clean_name(data.get("name")) or tr("Neznáme zariadenie"))
        elif kind == "transfer_done" and data.get("state") == "done":
            self.on_transfer_done()
        elif kind == "note":
            text, name = clean_text(data.get("text")), clean_name(data.get("name")) or tr("Neznáme zariadenie")
            if not text:
                return
            self.notes.add(name, text)
            self.on_note(name)
        elif kind == "paired" and self._qr and self._qr["state"] == "shown":
            self.qr_stop()
            self._qr = {"state": "paired", "name": clean_name(data.get("name")) or tr("Zariadenie")}
        elif kind == "unpaired" and str(data.get("fp")) in self.cfg.last_folder:
            self.remember(str(data.get("fp")), None)
        self.on_change()

    def _adopt_look(self, look: dict):
        """Prevezme vzhľad z prepojeného zariadenia. Neznáme hodnoty vynechá. Pri rovnakom čase už
        rozhodol rýchly režim (platí vzhľad servera), starší prišiel neskoro."""
        at = look.get("at")
        with self._lock:
            c = self.cfg
            if not c.share_look or type(at) is not int or not c.look_at <= at <= time.time() + 86400:
                return
            if look.get("theme") in THEME_IDS:
                c.theme = look["theme"]
            if look.get("background") in BACKGROUNDS:
                c.background = look["background"]
            if isinstance(look.get("sounds"), bool):
                c.sounds = look["sounds"]
            c.look_at = at
            c.save()

    def run_background(self):
        threading.Thread(target=self._loop, daemon=True, name="monitor").start()
        threading.Thread(target=self._watch_addresses, daemon=True, name="netwatch").start()
        if self.sync:
            self.sync.start()

    def _watch_addresses(self):
        while not self._stop.is_set():
            if ctypes.windll.iphlpapi.NotifyAddrChange(None, None) != 0:    # čaká na zmenu IP adresy
                return
            self._fast_until = time.time() + 25
            self._wake.set()

    def shutdown(self):
        self._stop.set()
        self._wake.set()
        if self.sync:
            try:
                self.sync.stop()
            except Exception:  # noqa: BLE001
                log.exception("Zastavenie synchronizácie")
        with self._lock:
            self._stop_fast()
        self.srv.stop(tr("Aplikácia ukončená"))

    def poke(self):
        self._wake.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                try:
                    self.networks = current_networks()
                except OSError:                 # radšej nezdieľať, než zdieľať v neznámej sieti
                    log.exception("Zistenie siete zlyhalo")
                    self.networks = []
                self.reconcile()
                self._announce_new()
            except Exception:  # noqa: BLE001
                log.exception("monitor")
            self._wake.wait(self.POLL_FAST if time.time() < self._fast_until or self._candidate else self.POLL)
            self._wake.clear()

    def _announce_new(self):
        """Na novú sieť upozorní raz, a až keď ju vidí v dvoch kontrolách po sebe."""
        net = self.current()
        name = net.name if net and self.rule(net.name) is None else None
        if name and name not in self._announced and self.cfg.enabled and self.cfg.shares:
            if self._candidate == name:
                self._announced.add(name)
                self._candidate = None
                self.on_new_network(name)
            else:
                self._candidate = name
        else:
            self._candidate = None

    def rule(self, name: str) -> dict | None:
        """Nastavenie siete, alebo None pre novú sieť."""
        nets = self.cfg.networks
        if name in nets:
            return nets[name]
        # Tú istú verejnú sieť Windows časom prečísluje („Wifi 3“, „Wifi 4“). Zákaz preto platí
        # pre všetky čísla, povolenie nikdy: to musí sedieť presne.
        base = re.sub(r" \d+$", "", name)
        for other, r in nets.items():
            if not r["allow"] and re.sub(r" \d+$", "", other) == base:
                return r
        return None

    def current(self) -> Network | None:
        """Sieť, o ktorej appka hovorí: povolená má prednosť, potom nová, potom zakázaná."""
        def rank(n):
            r = self.rule(n.name)
            return 1 if r is None else 0 if r["allow"] else 2
        return min((n for n in self.networks if n.ip), key=rank, default=None)

    def trusted_network(self) -> Network | None:
        net = self.current()
        return net if net and (self.rule(net.name) or {}).get("allow") else None

    def shares_in(self, name: str | None) -> list[Share]:
        """Priečinky tak, ako platia v danej sieti."""
        own = self.cfg.networks.get(name, {}).get("folders", {}) if name else {}
        out = []
        for s in self.cfg.shares:
            v = own.get(s.path)
            if v == "off":
                s = replace(s, enabled=False)
            elif v:
                s = replace(s, enabled=True, mode=v)
            out.append(s)
        return out

    def reconcile(self, force: bool = False):
        with self._lock:
            net = self.trusted_network() if self.cfg.enabled and not self._stop.is_set() else None
            sig = None
            shares = self.shares_in(net.name if net else None)
            self._reconcile_fast(net, shares, force)
            if net and self.cfg.ftp:
                sig = (net.name, net.ip, self.cfg.port, self.cfg.username, self.cfg.password,
                       self.cfg.passive_from, self.cfg.passive_to, self.cfg.ftp_plain,
                       tuple((s.path, s.name, s.mode, s.enabled) for s in shares))
            if sig is None:
                if self.srv.running:
                    self.srv.stop(tr("Zdieľanie vypnuté") if not self.cfg.enabled else tr("FTP vypnuté") if net
                                  else tr("Odpojené od dôveryhodnej siete – server zastavený"))
                self.srv.error = None
            elif force or sig != self._sig or not self.srv.running:
                if sig != self._sig or force or not self.srv.error:
                    self.srv.start(self.cfg, net, shares)
            self._sig = sig
        self.on_change()

    def _reconcile_fast(self, net: Network | None, shares: list[Share], force: bool):
        if not self.node:
            return
        if not net:
            self._stop_fast()
            return
        sig = (net.name, net.ip, net.subnet, self.cfg.fast_port, self.cfg.discover)
        key = [(s.path, s.name, s.mode, s.enabled) for s in shares]
        started = False
        try:
            if force or sig != self._fast_sig or not self.node.running and time.time() > self._fast_retry:
                before, self._fast_error = self._fast_error, None
                self._fast_retry = time.time() + 15          # obsadený port sa môže uvoľniť
                self.node.start(net.ip, net.subnet, self.cfg.fast_port, shares, discover=self.cfg.discover)
                self._fast_error = self.node.error
                if self._fast_error and self._fast_error != before:
                    activity.add("blocked", tr("Rýchly režim: {0}", self._fast_error))
                started = self.node.running
            elif key != self._fast_shares:
                self.node.set_shares(shares)
        except Exception as e:  # noqa: BLE001 – FTP musí fungovať, aj keď rýchly režim zlyhá
            log.exception("Rýchly režim")
            self._fast_error = tr("Rýchly režim sa nedá spustiť: {0}", e)
        self._fast_sig, self._fast_shares = sig, key
        if started and self.sync:               # sieť je späť, nečaká sa na ďalší pokus
            for p in self.sync_list():
                self.sync.sync_now(p["id"])

    def _stop_fast(self):
        if self.node and self._fast_sig:
            try:
                self.node.stop()
            except Exception:  # noqa: BLE001
                log.exception("Zastavenie rýchleho režimu")
        if self.node:
            self._fast_error = None
        self._fast_sig = self._fast_shares = None
        self._fast_retry = 0.0
        self._qr = None

    # -- fast mode
    @property
    def fast_running(self) -> bool:
        return bool(self.node and self._fast_sig and self.node.running)

    def _fast_state(self) -> dict:
        """Zariadenia, prenosy a prepájanie; pri chybe prázdne, aby okno ostalo použiteľné."""
        out = {"paired": [], "nearby": [], "pairing": None, "transfers": [], "clients": []}
        if self.node:
            try:
                out["paired"] = self.node.paired()
                out["transfers"] = self.node.transfers()
                if self.fast_running:
                    out["nearby"] = [d for d in self.node.nearby() if not d.get("fp")]
                    out["pairing"] = self.node.pairing()
                    out["clients"] = self.node.clients()
            except Exception:  # noqa: BLE001
                log.exception("Stav rýchleho režimu")
        def named(d):
            return d | {"name": clean_name(d.get("name")) or d.get("addr") or tr("Neznáme zariadenie")}
        for key in ("paired", "nearby", "clients"):
            out[key] = [named(d) for d in out[key]]
        out["pairing"] = named(out["pairing"]) if out["pairing"] else None
        if not self.fast_running:
            out["paired"] = [d | {"online": False} for d in out["paired"]]
        return out

    def devices(self) -> list[dict]:
        """Práve pripojené zariadenia, cez FTP aj rýchlym režimom. Jedno zariadenie je tu raz."""
        return self._merge_devices(self._fast_state()["clients"])

    def _merge_devices(self, connected: list[dict]) -> list[dict]:
        clients = self.srv.clients
        def rated(d, via, key):         # via = čím sa práve prenáša, fast = či je zariadenie prepojené
            return d | {"via": via, "rate": self._meter.rate(f"{via} {key}", d.pop("bytes", None))}
        ftp = {d["ip"]: rated(d | {"fast": False, "fp": None}, "ftps" if d.get("secure") else "ftp", d["ip"])
               for d in (clients.list(self.cfg.device_names) if clients else [])}
        out = []
        for c in connected:
            d = {k: c.get(k) for k in ("fp", "name", "ip", "share", "file", "direction", "percent", "bytes")} \
                | {"active": bool(c.get("active")), "fast": True}
            d = rated(d, "fast", c.get("fp"))
            other = ftp.pop(d["ip"], None)
            if other and other["active"] and not d["active"]:
                d |= {k: other[k] for k in ("share", "file", "direction", "percent", "active", "via", "rate")}
            out.append(d)
        return sorted([*out, *ftp.values()], key=lambda d: str(d["name"]).lower())

    def pair_with(self, device_id: str) -> str | None:
        """Prepojí s nájdeným zariadením. Vráti None alebo kód chyby."""
        if not self.fast_running:
            return "off"
        d = next((d for d in self.node.nearby() if d["id"] == device_id), None)
        if not d:
            return "gone"
        self.node.pair(d["addr"], d["port"])
        return None

    def pair_address(self, text: str) -> str | None:
        """Prepojí s adresou, ktorú používateľ napísal: 192.168.0.12 alebo 192.168.0.12:2122."""
        if not self.fast_running:
            return "off"
        m = re.fullmatch(r"\s*(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?\s*", text)
        try:
            addr, port = ipaddress.IPv4Address(m[1]), int(m[2] or 2122)
        except (TypeError, ValueError):
            return "badaddress"
        if not 1 <= port <= 65535:
            return "badaddress"
        _, own, subnet, own_port = self._fast_sig[:4]
        if str(addr) == own and port == own_port:
            return "self"
        if subnet and addr not in subnet:
            return "outside"
        self.node.pair(str(addr), port)
        return None

    def qr_start(self) -> dict:
        """Ukáže kód na prepojenie. Tajomstvo z neho ide do okna len ako obrázok, nikam sa nezapisuje."""
        r = self.node.qr_start()
        left = max(1, min(120, int(r["left"])))
        try:
            svg = qr_svg(r["text"])
        except Exception:
            self.node.qr_stop()
            raise
        self._qr = {"state": "shown", "until": time.monotonic() + left}
        return {"svg": svg, "left": left}

    def qr_stop(self) -> None:
        shown, self._qr = self._qr, None
        if shown and shown["state"] == "shown" and self.node:
            self.node.qr_stop()

    def _qr_state(self) -> dict | None:
        q = self._qr
        if not q or q["state"] == "paired":
            return q
        now = time.monotonic()
        if not self.fast_running or now >= q["until"]:
            return None
        live = getattr(self.node, "qr_live", None)
        if live and not live():
            # Kód sa použil. Prepojenie sa ohlási chvíľu potom; ak nie, dôkaz bol zlý a kód je mŕtvy.
            if now - q.setdefault("used", now) > self.QR_GRACE:
                return {"state": "dead"}
        return {"state": "shown"}

    def remember(self, fp: str, folder: str | None) -> None:
        with self._lock:
            if folder:
                self.cfg.last_folder[fp] = folder
            else:
                self.cfg.last_folder.pop(fp, None)
            self.cfg.save()

    def set_look(self, key: str, value) -> None:
        def upd(c):
            setattr(c, key, value)
            c.look_at = max(int(time.time()), c.look_at + 1)
        self.update(upd)
        if self.node:
            self.node.set_look(self.cfg.look)

    def set_share_look(self, on: bool) -> None:
        self.update(lambda c: setattr(c, "share_look", on))
        if self.node:
            self.node.share_look = on
            if on:
                self.node.set_look(self.cfg.look)

    def set_device_name(self, name: str) -> None:
        self.update(lambda c: setattr(c, "device_name", clean_name(name) or clean_name(socket.gethostname()) or tr("Počítač")))
        if self.node:
            self.node.set_name(self.cfg.device_name)

    # -- state for UI
    def state(self) -> dict:
        cfg = self.cfg
        cur, tnet = self.current(), self.trusted_network()
        here = tnet.name if tnet else None
        own = cfg.networks.get(here, {}).get("folders", {}) if here else {}
        network = self.srv.network or (tnet.name if tnet and self.fast_running else None)
        if not cfg.enabled:
            status, msg = "off", tr("Zdieľanie je vypnuté")
        elif network:
            status, msg = "on", tr("Zdieľam na sieti {0}", network)
        elif self.srv.error or tnet and not cfg.ftp and self._fast_error:
            status, msg = "error", self.srv.error or self._fast_error
        elif not cur:
            status, msg = "offline", tr("Nie si pripojený k žiadnej sieti")
        elif not tnet:
            status, msg = "paused", tr("Pozastavené – aktuálna sieť nie je dôveryhodná")
        else:
            status, msg = "waiting", tr("Spúšťam…")
        quick = self._fast_state()
        return {
            "status": status, "message": msg, "url": self.srv.url, "network": network,
            "enabled": cfg.enabled, "autostart": cfg.autostart,
            "theme": cfg.theme, "background": cfg.background, "sounds": cfg.sounds, "view3d": cfg.view3d,
            "username": cfg.username, "password": cfg.password, "port": cfg.port,
            "shares": [asdict(s) | {"exists": Path(s.path).is_dir(), "own": s.path in own}
                       for s in self.shares_in(here)],
            "here": here,
            "current": {"name": cur.name, "new": self.rule(cur.name) is None} if cur else None,
            "networks": [{"name": n, "allow": r["allow"], "folders": r["folders"],
                          "connected": any(x.name == n for x in self.networks)}
                         for n, r in cfg.networks.items()],
            "devices": self._merge_devices(quick["clients"]),
            "paired": quick["paired"], "nearby": quick["nearby"], "pairing": quick["pairing"],
            "transfers": quick["transfers"],
            "fast": {"running": self.fast_running, "error": self._fast_error,
                     "address": f"{tnet.ip}:{cfg.fast_port}" if tnet and self.fast_running else None,
                     "qr": self.fast_running and hasattr(self.node, "qr_start")},
            "qr": self._qr_state(), "notes": self.notes.brief(), "parcel": self.parcels.brief(self.parcels.offered),
            "sync": self._sync_state(), "can_sync": bool(self.sync),
            "last_folder": cfg.last_folder, "send_to": cfg.send_to_on, "update_notice": cfg.update_notice,
            "update": cfg.update_latest if cfg.update_notice and update.newer(cfg.update_latest, VERSION) else None,
            "discover": cfg.discover, "ftp": cfg.ftp, "ftp_plain": cfg.ftp_plain, "ftp_error": self.srv.error if cfg.ftp else None,
            "version": VERSION, "device_name": cfg.device_name, "share_look": cfg.share_look,
            "activity": activity.list(),
            "firewall": firewall_rule_exists(cfg),
        }

    # -- mutations
    def update(self, fn):
        with self._lock:
            fn(self.cfg)
            self.cfg.save()
        self.reconcile()


# --------------------------------------------------------------------------- autostart
def launch_command() -> str:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    if getattr(sys, "frozen", False):
        return f'"{exe}" --tray'
    script = Path(__file__).with_name("app.py").resolve()
    return f'"{pyw if pyw.exists() else exe}" "{script}" --tray'


def set_autostart(on: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass


# --------------------------------------------------------------------------- Prieskumník: Poslať do
def send_to_dir() -> Path:
    """Priečinok s ponukou Poslať do. Appka s vlastným WIFISHARE_HOME (testy) sa skutočného nedotkne."""
    own = os.environ.get("WIFISHARE_SENDTO")
    if own or os.environ.get("WIFISHARE_HOME"):
        return Path(own) if own else HOME / "SendTo"
    path, sendto = ctypes.c_wchar_p(), uuid.UUID("8983036c-27c0-404b-8f08-102d10dcfd74").bytes_le
    if ctypes.windll.shell32.SHGetKnownFolderPath(sendto, 0, None, ctypes.byref(path)) == 0 and path.value:
        found = path.value
        ctypes.windll.ole32.CoTaskMemFree(path)
        return Path(found)
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "SendTo"


def _shortcut(link: Path, target: str, args: str, icon_path: str) -> None:
    """Odkaz .lnk cez IShellLinkW; čísla sú poradie funkcií v rozhraní."""
    ole32 = ctypes.WinDLL("ole32")
    guid = lambda s: uuid.UUID(s).bytes_le
    def call(obj, index, types, *values):
        hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(
            ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))[index])(obj, *values)
        if index != 2 and hr < 0:
            raise OSError(f"Odkaz sa nedá vytvoriť: 0x{hr & 0xffffffff:08x}")
    text, ready = ctypes.c_wchar_p, ole32.CoInitialize(None) in (0, 1)
    shell, file = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(guid("00021401-0000-0000-c000-000000000046"), None, 1,
                                    guid("000214f9-0000-0000-c000-000000000046"), ctypes.byref(shell))
        if hr:
            raise OSError(f"Odkaz sa nedá vytvoriť: 0x{hr & 0xffffffff:08x}")
        call(shell, 20, [text], target)
        call(shell, 11, [text], args)
        call(shell, 17, [text, ctypes.c_int], icon_path, 0)
        call(shell, 0, [ctypes.c_char_p, ctypes.c_void_p], guid("0000010b-0000-0000-c000-000000000046"), ctypes.byref(file))
        call(file, 6, [text, ctypes.c_int], str(link), 1)
    finally:
        for obj in (file, shell):
            if obj:
                call(obj, 2, [])
        if ready:
            ole32.CoUninitialize()


def set_send_to(on: bool, folder: Path | None = None) -> None:
    link = (Path(folder) if folder else send_to_dir()) / f"{APP_TITLE}.lnk"
    if not on:
        link.unlink(missing_ok=True)
        return
    icon_path = str(Path(__file__).resolve().parent / "ui" / "icon.ico")
    link.parent.mkdir(parents=True, exist_ok=True)
    if PACKAGED:
        _shortcut(link, sys.executable, "--send", sys.executable)
    else:
        pyw = Path(sys.executable).with_name("pythonw.exe")
        _shortcut(link, str(pyw if pyw.exists() else sys.executable), f'"{Path(__file__).with_name("app.py").resolve()}" --send', icon_path)


# --------------------------------------------------------------------------- schránka
def _clipboard():
    """Funkcie schránky so správnymi typmi a neviditeľné okno, bez ktorého Windows zápis nedovolí."""
    u, k, p, n = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32"), ctypes.c_void_p, ctypes.c_uint
    for lib, name, res, args in (
            (u, "CreateWindowExW", p, [n, ctypes.c_wchar_p, ctypes.c_wchar_p, n, *[ctypes.c_int] * 4, p, p, p, p]),
            (u, "DestroyWindow", n, [p]), (u, "OpenClipboard", n, [p]), (u, "GetClipboardData", p, [n]), (u, "SetClipboardData", p, [n, p]),
            (k, "GlobalAlloc", p, [n, ctypes.c_size_t]), (k, "GlobalLock", p, [p]), (k, "GlobalUnlock", n, [p]),
            (k, "GlobalSize", ctypes.c_size_t, [p]), (k, "GlobalFree", p, [p])):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = res, args
    hwnd = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    for _ in range(20):                         # schránku môže práve držať iný program
        if u.OpenClipboard(hwnd):
            return u, k, hwnd
        time.sleep(.02)
    u.DestroyWindow(hwnd)
    raise OSError("schránka je obsadená")


def clipboard_get(limit: int = NOTE_MAX) -> str:
    """Text zo schránky, najviac limit + 1 znakov, aby sa dalo spoznať, že je dlhší."""
    u, k, hwnd = _clipboard()
    try:
        handle = u.GetClipboardData(13)         # CF_UNICODETEXT
        data = k.GlobalLock(handle) if handle else None
        if not data:
            return ""
        try:
            raw = ctypes.string_at(data, min(k.GlobalSize(handle), 2 * limit + 2))
        finally:
            k.GlobalUnlock(handle)
        return raw.decode("utf-16-le", "ignore").split("\0")[0]
    finally:
        u.CloseClipboard()
        u.DestroyWindow(hwnd)


def clipboard_set(text: str) -> None:
    raw = (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le", "replace")
    u, k, hwnd = _clipboard()
    try:
        u.EmptyClipboard()
        handle = k.GlobalAlloc(2, len(raw))     # GMEM_MOVEABLE
        ctypes.memmove(k.GlobalLock(handle), raw, len(raw))
        k.GlobalUnlock(handle)
        if not u.SetClipboardData(13, handle):  # po úspechu pamäť patrí Windows
            k.GlobalFree(handle)
            raise OSError("schránka sa nedá zapísať")
    finally:
        u.CloseClipboard()
        u.DestroyWindow(hwnd)


# --------------------------------------------------------------------------- firewall
_fw_cache: tuple[float, str] = (0.0, "")
_fw_asked = 0.0          # po žiadosti o pravidlo chvíľu kontrolujeme častejšie


def firewall_allows(cfg: Config, rule: str) -> bool:
    """Či výpis pravidla z netsh pokrýva porty, ktoré teraz treba. Popisky sú preložené, čísla nie."""
    ranges = []
    for line in rule.splitlines():
        value = line.rpartition(":")[2].strip()
        if re.fullmatch(r"\d+(-\d+)?(\s*,\s*\d+(-\d+)?)*", value):
            ranges += [[int(n) for n in part.split("-")] for part in value.split(",")]
    need = [cfg.fast_port] + ([cfg.port, cfg.passive_from, cfg.passive_to] if cfg.ftp else [])
    return all(any(r[0] <= port <= r[-1] for r in ranges) for port in need)


def firewall_rule_exists(cfg: Config) -> bool:
    global _fw_cache
    if time.time() - _fw_cache[0] >= (3 if time.time() < _fw_asked + 60 else 300):
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={FIREWALL_RULE}"],
                           capture_output=True, text=True, errors="replace", creationflags=CREATE_NO_WINDOW)
        _fw_cache = (time.time(), r.stdout if r.returncode == 0 else "")
    return firewall_allows(cfg, _fw_cache[1])


def firewall_command(cfg: Config) -> str:
    ports = f"{cfg.port},{cfg.fast_port},{cfg.passive_from}-{cfg.passive_to}"
    return (f'netsh advfirewall firewall delete rule name="{FIREWALL_RULE}" & '
            f'netsh advfirewall firewall add rule name="{FIREWALL_RULE}" dir=in action=allow '
            f'protocol=TCP localport={ports} remoteip=localsubnet profile=any')


def add_firewall_rule(cfg: Config) -> None:
    """Pravidlo len pre porty servera a len z lokálnej podsiete. Spýta sa cez UAC."""
    global _fw_cache, _fw_asked
    ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", f"/c {firewall_command(cfg)}", None, 0)
    _fw_cache, _fw_asked = (0.0, ""), time.time()


def setup_logging() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8")],
    )
    logging.getLogger("pyftpdlib").setLevel(logging.WARNING)
