"""WiFi Share – okno (pywebview) + ikona v tray (pystray).

Spustenie:  pythonw app.py          → otvorí okno
            pythonw app.py --tray   → štart len do tray (takto ho spúšťa autoštart)
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

import pystray
import webview

import core
import icon
import sounds

HERE = Path(__file__).resolve().parent
IPC_ADDR = ("127.0.0.1", 47821)       # druhá inštancia len povie prvej „ukáž okno“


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


# --------------------------------------------------------------------------- JS API
class Api:
    def __init__(self, ctl: core.Controller):
        self._ctl = ctl
        self._window: webview.Window | None = None
        self._dest = str(Path.home() / "Downloads")     # naposledy zvolený cieľ sťahovania
        self._dests: dict[str, str] = {}                # prenos → kam sa sťahuje

    def get_state(self):
        return self._ctl.state()

    def set_enabled(self, on):
        self._ctl.update(lambda c: setattr(c, "enabled", bool(on)))
        return self.get_state()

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
        return self._fast(lambda n: {"items": n.list(str(fp), str(path))})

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
    def __init__(self, start_hidden: bool):
        self.ctl = core.Controller()
        self.api = Api(self.ctl)
        self.quitting = False
        self.start_hidden = start_hidden
        self.window = webview.create_window(
            core.APP_TITLE, url=str(HERE / "ui" / "index.html"), js_api=self.api,
            width=1020, height=690, min_size=(900, 560), background_color=theme_of(self.ctl.cfg)["bg"],
            hidden=start_hidden,
        )
        self.api._window = self.window
        if self.ctl.cfg.autostart:        # ak sa priečinok s appkou presunul, opravíme cestu
            try:
                core.set_autostart(True)
            except OSError:
                pass
        self.window.events.shown += lambda: tint_title_bar(theme_of(self.ctl.cfg)["bg"])
        self.window.events.closing += self._on_closing
        self.tray = Tray(core.APP_NAME, icon.draw("off"), core.APP_TITLE, menu=self._menu())
        self.tray.on_balloon_click = self.show
        self._last_look = None
        self._was_on = False
        self._joined: dict[str, float] = {}         # zariadenie → kedy sme ho naposledy videli
        self._moving: set[str] = set()
        self.ctl.on_new_network = self._on_new_network
        self.ctl.on_pair_request = self._on_pair_request
        self.ctl.on_transfer_done = lambda: self._sound("done")
        self.ctl.on_change = self._on_change

    def _menu(self):
        return pystray.Menu(
            pystray.MenuItem(f"Otvoriť {core.APP_TITLE}", lambda *_: self.show(), default=True),
            pystray.MenuItem("Zdieľanie zapnuté", lambda *_: self._toggle(),
                             checked=lambda _: self.ctl.cfg.enabled),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Ukončiť", lambda *_: self.quit()),
        )

    def _toggle(self):
        self.api.set_enabled(not self.ctl.cfg.enabled)

    def _on_change(self):
        st = self.ctl.state()
        look = (st["status"], st["theme"])
        if look != self._last_look:
            theme = theme_of(self.ctl.cfg)
            self.tray.icon = icon.draw(st["status"], colors=(theme["read"], theme["write"]))
            if self._last_look and self._last_look[1] != st["theme"]:
                tint_title_bar(theme["bg"])
            self._last_look = look
        on = st["status"] == "on"
        if on != self._was_on:
            self._was_on = on
            self._sound("connect" if on else "disconnect")
        self.tray.title = f"{core.APP_TITLE} – {st['message']}" + (f"\n{st['url']}" if st["url"] else "")
        try:
            self.window.evaluate_js("window.onBackendChange && window.onBackendChange()")
        except Exception:  # noqa: BLE001 – okno ešte nemusí byť pripravené
            pass

    def _sound(self, name: str):
        if self.ctl.cfg.sounds:
            sounds.play(name)

    def _on_new_network(self, name: str):
        self._sound("network")
        self.tray.notify(f"Zatiaľ tu nezdieľam. Klikni a vyber, čo platí v sieti {name}.", "Nová sieť")

    def _on_pair_request(self, name: str):
        self._sound("pair")
        self.tray.notify("Klikni a porovnaj kód na oboch zariadeniach.", f"{name} sa chce prepojiť")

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
        try:
            self.window.evaluate_js(f"window.onShown && window.onShown({str(shown).lower()})")
        except Exception:  # noqa: BLE001 – okno ešte nemusí byť pripravené
            pass

    def quit(self):
        self.quitting = True
        self.ctl.shutdown()
        self.tray.stop()
        self.window.destroy()

    def _ipc_listen(self, sock: socket.socket):
        while True:
            try:
                conn, _ = sock.accept()
                conn.close()
                self.show()
            except OSError:
                return

    def run(self, sock: socket.socket):
        threading.Thread(target=self._ipc_listen, args=(sock,), daemon=True).start()
        threading.Thread(target=self._watch_devices, daemon=True).start()
        self.tray.run_detached()
        self.ctl.run_background()
        if self.start_hidden:
            self.window.events.loaded += lambda: self._tell_shown(False)
        webview.start(gui="edgechromium", private_mode=False,
                      storage_path=str(core.HOME / "webview"), icon=str(icon.ICO_PATH))


def main():
    core.setup_logging()
    # Bez vlastného ID by sa okno na paneli úloh zlúčilo s Pythonom a malo jeho ikonu.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WiFiShare.App")
    # Jediná inštancia: ak port obsadený, poprosíme bežiacu appku o zobrazenie okna.
    sock = socket.socket()
    try:
        sock.bind(IPC_ADDR)
        sock.listen(2)
    except OSError:
        try:
            socket.create_connection(IPC_ADDR, timeout=2).close()
        except OSError:
            pass
        return
    App(start_hidden="--tray" in sys.argv).run(sock)


if __name__ == "__main__":
    main()
