"""WiFi Share – okno (pywebview) + ikona v tray (pystray).

Spustenie:  pythonw app.py          → otvorí okno
            pythonw app.py --tray   → štart len do tray (takto ho spúšťa autoštart)
            pythonw app.py --send cesta ...  → spýta sa, kam súbory poslať (Prieskumník, Poslať do)
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import pystray
import webview

import commander
import core
import icon
import lang
import sounds
import update
from lang import tr

HERE = Path(__file__).resolve().parent
IPC_ADDR = ("127.0.0.1", 47821)       # druhá inštancia povie prvej „ukáž okno“, prípadne „spýtaj sa, kam poslať toto“
IPC_SEND = b"wfs-send-1\n"            # za tým zoznam ciest ako JSON a koniec spojenia
IPC_MAX, IPC_TIME = 1 << 20, 3.0      # príkazový riadok má najviac 32767 znakov, takže sa sem vždy zmestí


# Témy sú na jednom mieste, v ui/index.html; okno, titulok aj ikona berú farby odtiaľ.
THEMES = json.loads(re.search(r'<script id="themes"[^>]*>(.*?)</script>',
                              (HERE / "ui" / "index.html").read_text("utf-8"), re.S).group(1))


def theme_of(cfg: core.Config) -> dict:
    return THEMES.get(cfg.theme) or THEMES["royal"]


def tint_title_bar(color: str) -> None:
    """Titulok okna v rovnakej sivej ako appka (Windows 11, inde sa nič nestane)."""
    hwnd = ctypes.windll.user32.FindWindowW(None, core.APP_TITLE)
    if not hwnd:
        return
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    for attr, value in ((20, 1), (35, b << 16 | g << 8 | r), (36, 0x00EEECEC)):   # tmavý režim, pozadie, text
        v = ctypes.c_int(value)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(v), 4)


class Tray(pystray.Icon):
    """pystray nevie, že používateľ klikol na upozornenie; Windows to hlási ako NIN_BALLOONUSERCLICK."""

    on_balloon_click = staticmethod(lambda: None)
    _icon_lock = threading.RLock()              # stav sa mení z viacerých vlákien, ikona sa smie uvoľniť len raz

    def _update_icon(self):
        with self._icon_lock:
            super()._update_icon()

    def _show(self):
        with self._icon_lock:
            super()._show()

    def _on_notify(self, wparam, lparam):
        if lparam == 0x0405:
            self.on_balloon_click()
        else:
            super()._on_notify(wparam, lparam)


def free_port() -> int:
    """Port pre vlastnú stránku. S pevným portom pywebview (42001) by okno ukázalo stránku programu, ktorý ho obsadil skôr."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------------- druhá inštancia
def ask_running(paths: list[str], addr=IPC_ADDR) -> None:
    """Bežiacej appke povie, nech ukáže okno, a odovzdá jej cesty z Prieskumníka."""
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)       # inak by okno bežiacej appky ostalo vzadu
        with socket.create_connection(addr, timeout=2) as s:
            if paths:
                s.settimeout(10)
                s.sendall(IPC_SEND + json.dumps(paths[:core.PATHS_MAX]).encode("ascii"))
            s.shutdown(socket.SHUT_WR)
            s.settimeout(IPC_TIME)
            s.recv(1)
    except OSError:
        pass


def read_request(conn: socket.socket) -> list[str] | None:
    """[] = len ukázať okno, zoznam ciest = spýtať sa kam. None = niečo iné: port je dostupný každému programu
    v počítači (aj stránke v prehliadači), preto sa neúplná, pridlhá alebo inak zapísaná správa zahodí."""
    end, raw = time.monotonic() + IPC_TIME, b""
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None
            conn.settimeout(left)
            chunk = conn.recv(65536)
            if not chunk:
                break
            raw += chunk
            if len(raw) > IPC_MAX or not raw.startswith(IPC_SEND[:len(raw)]):
                return None
    except OSError:
        return None
    if not raw:
        return []
    if not raw.startswith(IPC_SEND):
        return None
    try:
        paths = json.loads(raw[len(IPC_SEND):].decode("ascii"))
    except (ValueError, RecursionError):
        return None
    ok = isinstance(paths, list) and 0 < len(paths) <= core.PATHS_MAX and all(isinstance(p, str) for p in paths)
    return paths if ok else None


# --------------------------------------------------------------------------- JS API
class Api:
    def __init__(self, ctl: core.Controller):
        self._ctl = ctl
        self._window: webview.Window | None = None
        self._dest = str(Path.home() / "Downloads")     # naposledy zvolený cieľ sťahovania
        self._dests: dict[str, str] = {}                # prenos → kam sa sťahuje
        self._picked: tuple[str, str] | None = None     # priečinok vybraný na synchronizáciu, stránka pozná len jeho číslo

    def get_state(self):
        return self._ctl.state()

    def set_enabled(self, on):
        self._ctl.update(lambda c: setattr(c, "enabled", bool(on)))
        return self.get_state()

    def set_language(self, code):
        """Okno sa po zmene načíta znova, zvyšok programu píše novým jazykom hneď."""
        if code not in lang.LANGS:
            return False
        lang.use(code)
        self._ctl.update(lambda c: setattr(c, "language", code))
        return True

    def set_autostart(self, on):
        core.set_autostart(bool(on))
        self._ctl.update(lambda c: setattr(c, "autostart", bool(on)))
        return self.get_state()

    def add_share(self):
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if res:
            path = str(Path(res[0] if isinstance(res, (list, tuple)) else res))
            def add(c):
                if not any(os.path.normcase(s.path) == os.path.normcase(path) for s in c.shares):
                    c.shares.append(core.Share(path=path, name=Path(path).name or path[:1]))
            self._ctl.update(add)
        return self.get_state()

    def update_share(self, index, changes):
        here = self._ctl.trusted_network()

        def upd(c):
            s = c.shares[int(index)]
            if "name" in changes:
                s.name = core.safe_name(str(changes["name"]))[:60]
            own = c.networks.get(here.name, {}).get("folders", {}) if here else {}
            mode = changes.get("mode") if changes.get("mode") in core.PERMS else None
            if s.path in own:                       # v tejto sieti má vlastné nastavenie, mení sa to
                if mode:
                    own[s.path] = mode
                if "enabled" in changes:
                    own[s.path] = s.mode if changes["enabled"] else "off"
                return
            if mode:
                s.mode = mode
            if "enabled" in changes:
                s.enabled = bool(changes["enabled"])
        self._ctl.update(upd)
        return self.get_state()

    def remove_share(self, index):
        def upd(c):
            path = c.shares.pop(int(index)).path
            for r in c.networks.values():
                r["folders"].pop(path, None)
        self._ctl.update(upd)
        return self.get_state()

    def open_folder(self, index):
        os.startfile(self._ctl.cfg.shares[int(index)].path)

    def set_network(self, name, allow):
        self._ctl.update(lambda c: c.networks.setdefault(str(name), {"folders": {}}).update(allow=bool(allow)))
        return self.get_state()

    def set_network_folder(self, name, path, value):
        """value: read | upload | full | off, čokoľvek iné = ako všade"""
        def upd(c):
            folders = c.networks[str(name)]["folders"]
            if value in core.PERMS or value == "off":
                folders[str(path)] = value
            else:
                folders.pop(str(path), None)
        self._ctl.update(upd)
        return self.get_state()

    def forget_network(self, name):
        self._ctl.update(lambda c: c.networks.pop(str(name), None))
        return self.get_state()

    def set_look(self, key, value):
        ok = {"theme": value in THEMES, "background": value in core.BACKGROUNDS, "sounds": isinstance(value, bool)}
        if ok.get(key):
            self._ctl.set_look(key, value)
            if key == "sounds" and value:
                sounds.play("connect")
        return self.get_state()

    def set_credentials(self, username, password, port):
        def upd(c):
            c.username = (str(username).strip() or "share")[:32]
            c.password = str(password) or core.gen_password()
            p = int(port)
            if 1024 <= p <= 65535 and p != c.fast_port and not (c.passive_from <= p <= c.passive_to):
                c.port = p
        self._ctl.update(upd)
        return self.get_state()

    def rename_device(self, ip, name):
        def upd(c):
            name_ = str(name).strip()[:40]
            if name_:
                c.device_names[str(ip)] = name_
            else:
                c.device_names.pop(str(ip), None)       # prázdne = späť na pôvodný názov
        self._ctl.update(upd)
        return self.get_state()

    def new_password(self):
        self._ctl.update(lambda c: setattr(c, "password", core.gen_password()))
        return self.get_state()

    def set_device_name(self, name):
        self._ctl.set_device_name(str(name))
        return self.get_state()

    def set_share_look(self, on):
        self._ctl.set_share_look(bool(on))
        return self.get_state()

    def set_view3d(self, on):
        self._ctl.update(lambda c: setattr(c, "view3d", bool(on)))
        return self.get_state()

    def set_discover(self, on):
        self._ctl.update(lambda c: setattr(c, "discover", bool(on)))
        return self.get_state()

    def set_ftp(self, on):
        self._ctl.update(lambda c: setattr(c, "ftp", bool(on)))
        return self.get_state()

    def set_ftp_plain(self, on):
        self._ctl.update(lambda c: setattr(c, "ftp_plain", bool(on)))
        return self.get_state()

    # -- prepojené zariadenia; chyby sa vracajú ako kód, text k nim má okno
    def _fast(self, fn) -> dict:
        if not self._ctl.fast_running:
            return {"error": "off"}
        try:
            return fn(self._ctl.node) or {}
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", None)
            if not code:
                core.log.exception("Rýchly režim")
            return {"error": str(code or "io")}

    def pair_device(self, device_id):
        return {"error": self._ctl.pair_with(str(device_id))}

    def pair_address(self, text):
        return {"error": self._ctl.pair_address(str(text))}

    def pair_answer(self, ok, code=None):
        # Áno platí len pre kód, ktorý bol na obrazovke; medzitým sa mohlo začať iné párovanie
        seen = code if isinstance(code, str) else "" if ok is True else None
        return self._fast(lambda n: n.answer(ok is True, seen))

    def pair_dismiss(self):
        return self._fast(lambda n: n.dismiss())

    def unpair(self, fp):
        if self._ctl.node:                      # zabudnúť sa dá aj zariadenie, ktoré tu nie je
            self._ctl.node.unpair(str(fp))
        return self.get_state()

    def browse(self, fp, path):
        return self._fast(lambda n: {"items": [x for x in n.list(str(fp), str(path)) if not core.sync_hidden(x["name"])]})

    def _pick(self, kind, **options) -> list[str]:
        res = self._window.create_file_dialog(kind, **options)
        return [str(Path(p)) for p in ([res] if isinstance(res, str) else res or [])]

    def download(self, fp, paths):
        start = self._dest if os.path.isdir(self._dest) else ""
        dest = self._pick(webview.FileDialog.FOLDER, directory=start)
        if not dest:
            return {}

        def go(node):
            self._dest = dest[0]
            tid = node.download(str(fp), [str(p) for p in paths], dest[0])
            self._dests[tid] = dest[0]
            return {"id": tid}
        return self._fast(go)

    def upload(self, fp, to, folder):
        kind = webview.FileDialog.FOLDER if folder else webview.FileDialog.OPEN
        sources = self._pick(kind) if folder else self._pick(kind, allow_multiple=True)
        return self._fast(lambda n: {"id": n.upload(str(fp), sources, str(to))}) if sources else {}

    def transfer(self, action, tid):
        node, tid = self._ctl.node, str(tid)
        if action == "retry":
            return self._fast(lambda n: n.retry(tid))
        if node and action == "cancel":
            node.cancel(tid)
        elif node and action == "clear":
            node.clear(tid)
            self._dests.pop(tid, None)
        return {}

    # -- súbory pustené do okna alebo poslané z Prieskumníka
    def drop_files(self, names):
        """Úplné cesty pustených súborov dá WebView2 len sem, nie stránke. Stránka ich poslala tesne pred
        týmto volaním; berieme ich priamo, lebo pywebview by v názve s %20 cestu zmenil."""
        got = webview.dom._dnd_state["paths"]
        dropped = [got.pop(0) for _ in range(len(got))]
        wanted = {str(n) for n in names} if isinstance(names, list) else set()
        paths = [full for name, full in dropped if name in wanted]
        if len(paths) > core.PATHS_MAX:
            return {"error": "toomany"}
        return self._ctl.parcels.add(paths) or {"error": "nofiles"}

    def drop_parcel(self, id):
        self._ctl.parcels.drop(str(id))
        return True

    def send_parcel(self, id, fp, to):
        id, fp, to = str(id), str(fp), str(to)
        paths = self._ctl.parcels.get(id)
        if not paths:
            return {"error": "nofiles"}

        def go(node):
            tid = node.upload(fp, paths, to)
            self._ctl.parcels.drop(id)
            if to and "/" not in to:
                self._ctl.remember(fp, to)
            return {"id": tid}
        return self._fast(go)

    # -- texty
    def send_note(self, fp, text):
        text = core.clean_text(text)
        if not text:
            return {"error": "empty"}
        if len(text.encode("utf-8")) > core.NOTE_MAX:
            return {"error": "toolong"}
        return self._fast(lambda n: (n.note(str(fp), text), {})[1])

    def read_clipboard(self):
        """Len po kliknutí na Vložiť zo schránky."""
        try:
            text = core.clean_text(core.clipboard_get())
        except OSError:
            return {"error": "clipboard"}
        if not text:
            return {"error": "noclip"}
        return {"error": "toolong"} if len(text.encode("utf-8")) > core.NOTE_MAX else {"text": text}

    def read_note(self, id):
        n = self._ctl.notes.get(str(id))
        return {"text": n["text"], "links": n["links"]} if n else {"error": "gone"}

    def copy_note(self, id):
        n = self._ctl.notes.get(str(id))
        try:
            core.clipboard_set(n["text"] if n else "")
        except OSError:
            return {"error": "clipboard"}
        return {}

    def open_note_link(self, id, index):
        n = self._ctl.notes.get(str(id))
        if n and type(index) is int and 0 <= index < len(n["links"]):
            webbrowser.open(n["links"][index]["url"])
        return {}

    def close_note(self, id):
        self._ctl.notes.drop(str(id))
        return self.get_state()

    # -- náhľady a hľadanie
    def thumb(self, fp, path):
        def go(node):
            raw = bytes(node.thumb(str(fp), str(path), 128))
            if not raw.startswith(b"\xff\xd8\xff") or len(raw) > 262144:
                return {"error": "notfound"}
            return {"src": "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")}
        return self._fast(go)

    def find(self, fp, path, text):
        text = str(text).strip()[:100]
        if not text:
            return {"items": [], "cut": False}

        def go(node):
            r = node.find(str(fp), str(path), text)
            return {"items": [x for x in r["items"] if not core.sync_hidden(x["name"])], "cut": bool(r["cut"])}
        return self._fast(go)

    # -- synchronizácia; cestu v tomto počítači určí len okno Windows, stránka ju vidí, ale zadať ju nemôže
    def _pair(self, id) -> dict | None:
        return next((p for p in self._ctl.sync_list() if p["id"] == id), None) if isinstance(id, str) else None

    def _sync(self, fn) -> dict:
        try:
            return fn(self._ctl.sync) or {}
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", None)
            if not code:
                core.log.error("Synchronizácia: %s", type(e).__name__)      # v texte chyby môže byť názov súboru
            return {"error": str(code or "io")}

    def sync_pick(self):
        picked = self._pick(webview.FileDialog.FOLDER)
        if not picked:
            return {}
        self._picked = secrets.token_hex(8), picked[0]
        return {"id": self._picked[0], "path": picked[0]}

    def sync_add(self, fp, remote, picked):
        if not self._ctl.sync:
            return {"error": "off"}
        device = next((d for d in self._ctl.node.paired() if d["fp"] == fp), None)
        if not device:
            return {"error": "unpaired"}
        if device["kind"] != "windows":
            return {"error": "notpc"}
        if not self._picked or picked != self._picked[0]:
            return {"error": "nolocal"}
        if not isinstance(remote, str) or not 0 < len(remote) <= 4096:
            return {"error": "badpath"}

        def go(engine):
            try:
                id = engine.add(fp, remote, self._picked[1])
            except core.fast.FastError as e:
                return {"error": {"notfound": "nolocal", "exists": "overlap", "denied": "ownfolder"}.get(e.code, e.code)}
            self._picked = None
            return {"id": id}
        return self._sync(go)

    def sync_act(self, action, id):
        p = self._pair(id)
        if not p:
            return {"error": "nopair"}
        if action in ("open", "versions"):
            path = p["local"] if action == "open" else p["versions_local"]
            if not os.path.isdir(path):
                return {"error": "nolocal" if action == "open" else "noversions"}
            return self._sync(lambda _: os.startfile(path))
        do = {"pause": lambda e: e.pause(id, True), "resume": lambda e: e.pause(id, False), "now": lambda e: e.sync_now(id),
              "remove": lambda e: e.remove(id)}.get(action) if isinstance(action, str) else None
        return self._sync(do) if do else {"error": "io"}

    def sync_detail(self, id):
        p = self._pair(id)
        return {k: p[k] for k in ("plan", "conflicts", "problems")} if p else {"error": "nopair"}

    def sync_confirm(self, id, token):
        """Potvrdí len plán, ktorý bol na obrazovke. Ak už platí iný, vráti ten a nič sa nespustí."""
        if not self._pair(id):
            return {"error": "nopair"}
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{16}", token):
            return {"error": "io"}
        r = self._sync(lambda e: {"ok": e.confirm(id, token) is True})
        return r if r.get("ok") or "error" in r else r | {"plan": (self._pair(id) or {}).get("plan")}

    # -- QR kód
    def qr_start(self):
        return self._fast(lambda n: self._ctl.qr_start())

    def qr_stop(self):
        try:
            self._ctl.qr_stop()
        except Exception:  # noqa: BLE001
            core.log.exception("QR kód")
        return {}

    # -- Prieskumník a nová verzia
    def set_send_to(self, on):
        try:
            core.set_send_to(bool(on))
        except OSError:
            core.log.exception("Poslať do")
            return self.get_state() | {"failed": "sendto"}
        self._ctl.update(lambda c: setattr(c, "send_to", bool(on)))
        return self.get_state()

    def set_update_notice(self, on):
        self._ctl.update(lambda c: setattr(c, "update_notice", bool(on)))
        return self.get_state()

    def open_release(self):
        webbrowser.open(update.PAGE)
        return True

    def open_download(self, tid):
        dest = self._dests.get(str(tid))
        if dest and os.path.isdir(dest):
            os.startfile(dest)

    def add_firewall_rule(self):
        core.add_firewall_rule(self._ctl.cfg)
        return True

    def refresh(self):
        self._ctl.poke()
        return True

    def copy(self, text):
        # clip.exe je vo Windows vždy; vyhneme sa ďalšej knižnici
        import subprocess
        subprocess.run(["clip"], input=str(text).encode("utf-16-le"),
                       creationflags=core.CREATE_NO_WINDOW)
        return True

    def hide(self):
        self._window.hide()


# --------------------------------------------------------------------------- app
class App:
    def __init__(self, start_hidden: bool, send: list[str] = ()):
        self.ctl = core.Controller()
        lang.use(self.ctl.cfg.language)
        if send:
            self.ctl.parcels.add(list(send), offer=True)
        self.api = Api(self.ctl)
        self.quitting = False
        self.shown = not start_hidden
        self.window = webview.create_window(
            core.APP_TITLE, url=f"{HERE / 'ui' / 'index.html'}?lang={lang.code}", js_api=self.api,
            width=1020, height=690, min_size=(900, 560), background_color=theme_of(self.ctl.cfg)["bg"],
            hidden=start_hidden,
        )
        self.api._window = self.window
        if self.ctl.cfg.autostart:        # ak sa priečinok s appkou presunul, opravíme cestu
            try:
                core.set_autostart(True)
            except OSError:
                pass
        if self.ctl.cfg.send_to_on:
            try:
                core.set_send_to(True)
            except OSError:
                core.log.exception("Poslať do")
        webview.dom._dnd_state["num_listeners"] = 1      # inak pywebview cesty pustených súborov zahodí
        self.commander = commander.Server(lambda: self.ctl.node if self.ctl.fast_running else None)
        self.updates = update.Checker(self.ctl, core.VERSION, core.PACKAGED)
        self.window.events.minimized += self.api.qr_stop
        self.window.events.shown += lambda: tint_title_bar(theme_of(self.ctl.cfg)["bg"])
        self.window.events.closing += self._on_closing
        self.tray = Tray(core.APP_NAME, icon.draw("off"), core.APP_TITLE, menu=self._menu())
        self.tray.on_balloon_click = self._balloon_clicked
        self._balloon_sync = False                  # posledné upozornenie pri hodinách bolo o synchronizácii
        self._last_look = None
        self._was_on = False
        self._joined: dict[str, float] = {}         # zariadenie → kedy sme ho naposledy videli
        self._moving: set[str] = set()
        self.ctl.on_new_network = self._on_new_network
        self.ctl.on_pair_request = self._on_pair_request
        self.ctl.on_transfer_done = lambda: self._sound("done")
        self.ctl.on_note = self._on_note
        self.ctl.on_sync_waiting = self._on_sync_waiting
        self.ctl.on_change = self._on_change

    def _menu(self):
        return pystray.Menu(
            pystray.MenuItem(lambda _: tr("Otvoriť {0}", core.APP_TITLE), lambda *_: self.show(), default=True),
            pystray.MenuItem(lambda _: tr("Zdieľanie zapnuté"), lambda *_: self._toggle(),
                             checked=lambda _: self.ctl.cfg.enabled),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _: tr("Ukončiť"), lambda *_: self.quit()),
        )

    def _toggle(self):
        self.api.set_enabled(not self.ctl.cfg.enabled)

    def _on_change(self):
        st = self.ctl.state()
        look = (st["status"], st["theme"], lang.code)
        if look != self._last_look:
            theme = theme_of(self.ctl.cfg)
            self.tray.icon = icon.draw(st["status"], colors=(theme["read"], theme["write"]))
            if self._last_look and self._last_look[1] != st["theme"]:
                tint_title_bar(theme["bg"])
            if self._last_look and self._last_look[2] != lang.code:
                self.tray.update_menu()
            self._last_look = look
        on = st["status"] == "on"
        if on != self._was_on:
            self._was_on = on
            self._sound("connect" if on else "disconnect")
        self.tray.title = f"{core.APP_TITLE} – {st['message']}" + (f"\n{st['url']}" if st["url"] else "")
        self._run_js("window.onBackendChange && window.onBackendChange()")

    def _sound(self, name: str):
        if self.ctl.cfg.sounds:
            sounds.play(name)

    def _on_new_network(self, name: str):
        self._sound("network")
        self._tell(tr("Zatiaľ tu nezdieľam. Klikni a vyber, čo platí v sieti {0}.", name), tr("Nová sieť"))

    def _on_pair_request(self, name: str):
        self._sound("pair")
        self._tell(tr("Klikni a porovnaj kód na oboch zariadeniach."), tr("{0} sa chce prepojiť", name))

    def _on_note(self, name: str):
        self._sound("join")
        self._tell(tr("Poslalo ho zariadenie {0}. Klikni a prečítaj si ho v okne.", name), tr("Nový text"))   # obsah sem nepatrí

    def _on_sync_waiting(self):
        self._sound("pair")
        self._tell(tr("Klikni a pozri si, čo sa má zmeniť. Dovtedy sa nič nezmaže ani neprepíše."),
                   tr("Synchronizácia čaká na teba"), True)

    def _tell(self, text: str, title: str, about_sync: bool = False):
        self._balloon_sync = about_sync
        self.tray.notify(text, title)

    def _balloon_clicked(self):
        self.show()
        if self._balloon_sync:
            self._run_js("window.onSyncBalloon && window.onSyncBalloon()")

    def _watch_devices(self):
        """Zvuk, keď príde zariadenie a keď dobehne celý prenos (nie po každom súbore)."""
        while not self.quitting:
            time.sleep(1)
            running = self.ctl.srv.running or self.ctl.fast_running
            now, devices = time.time(), self.ctl.devices() if running else []
            for d in devices:
                # Prieskumník sa odpája a pripája často, za príchod to berieme až po 10 minútach
                key = d["fp"] or d["ip"]
                if now - self._joined.get(key, 0) > 600:
                    self._sound("join")
                self._joined[key] = now
            moving = {d["fp"] or d["ip"] for d in devices if d["active"]}
            if running and self._moving - moving:
                self._sound("done")
            self._moving = moving

    def _on_closing(self):
        if self.quitting:
            return True
        self.window.hide()            # krížik = schovať do tray, server beží ďalej
        # z vlákna: evaluate_js čaká na okno, ktoré práve spracúva zatvorenie
        threading.Thread(target=self._tell_shown, args=(False,), daemon=True).start()
        return False

    def show(self):
        self.window.show()
        self.window.restore()
        self._tell_shown(True)

    def _tell_shown(self, shown: bool):
        self.shown = shown
        if not shown:
            self.api.qr_stop()
        self._run_js(f"window.onShown && window.onShown({str(shown).lower()})")

    def _run_js(self, code: str):
        try:
            self.window.evaluate_js(code)
        except Exception:  # noqa: BLE001 – okno ešte nemusí byť pripravené
            pass

    def quit(self):
        self.quitting = True
        self.updates.stop()
        self.commander.stop()
        self.ctl.shutdown()
        self.tray.stop()
        self.window.destroy()

    def _ipc_listen(self, sock: socket.socket):
        slots = threading.BoundedSemaphore(4)
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            if slots.acquire(blocking=False):       # overenie ciest na sieťovom disku môže trvať, ďalší nech nečakajú
                threading.Thread(target=self._ipc_serve, args=(conn, slots), daemon=True).start()
            else:
                conn.close()

    def _ipc_serve(self, conn: socket.socket, slots):
        """Cesty len ponúkne v okne „Kam poslať?“. Bez kliknutia používateľa sa nič nepošle."""
        try:
            with conn:
                paths = read_request(conn)
            if paths is None:
                return
            if paths and self.ctl.parcels.add(paths, offer=True):
                self.ctl.on_change()
            self.show()
        except Exception:  # noqa: BLE001
            core.log.exception("Druhá inštancia")
        finally:
            slots.release()

    def run(self, sock: socket.socket):
        threading.Thread(target=self._ipc_listen, args=(sock,), daemon=True).start()
        threading.Thread(target=self._watch_devices, daemon=True).start()
        self.tray.run_detached()
        self.ctl.run_background()
        self.updates.start()
        self.commander.start()
        self.window.events.loaded += lambda: self._tell_shown(self.shown)      # okno sa načíta znova pri zmene jazyka
        webview.start(gui="edgechromium", private_mode=False, http_port=free_port(),
                      storage_path=str(core.HOME / "webview"), icon=str(icon.ICO_PATH))


def main():
    core.setup_logging()
    # Bez vlastného ID by sa okno na paneli úloh zlúčilo s Pythonom a malo jeho ikonu.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WiFiShare.App")
    # Jediná inštancia: ak port obsadený, poprosíme bežiacu appku o zobrazenie okna.
    send = sys.argv[2:] if sys.argv[1:2] == ["--send"] else []
    sock = socket.socket()
    try:
        sock.bind(IPC_ADDR)
        sock.listen(8)
    except OSError:
        ask_running(send)
        return
    App(start_hidden="--tray" in sys.argv[1:2], send=send).run(sock)


if __name__ == "__main__":
    main()
