"""Jazyky textov, ktoré píše program: ponuka pri hodinách, upozornenia, aktivita, chyby a odpovede pluginu.

Kľúčom je slovenský text, hodnotou anglický a český. Texty okna sú v ui/lang.js. Predvolená je angličtina, iný jazyk si
používateľ vyberie v Nastaveniach.
"""
from __future__ import annotations

LANGS = ("sk", "en", "cs")
DEFAULT = "en"
code = DEFAULT

TEXTS = {
    # ponuka pri hodinách a upozornenia
    "Otvoriť {0}": ("Open {0}", "Otevřít {0}"),
    "Zdieľanie zapnuté": ("Sharing on", "Sdílení zapnuté"),
    "Ukončiť": ("Quit", "Ukončit"),
    "Nová sieť": ("New network", "Nová síť"),
    "Zatiaľ tu nezdieľam. Klikni a vyber, čo platí v sieti {0}.": ("Not sharing here yet. Click and choose what applies on the {0} network.", "Zatím tady nesdílím. Klikni a vyber, co platí v síti {0}."),
    "{0} sa chce prepojiť": ("{0} wants to pair", "{0} se chce propojit"),
    "Klikni a porovnaj kód na oboch zariadeniach.": ("Click and compare the code on both devices.", "Klikni a porovnej kód na obou zařízeních."),
    "Nový text": ("New text", "Nový text"),
    "Poslalo ho zariadenie {0}. Klikni a prečítaj si ho v okne.": ("Sent by {0}. Click to read it in the window.", "Poslalo ho zařízení {0}. Klikni a přečti si ho v okně."),
    "Synchronizácia čaká na teba": ("Sync is waiting for you", "Synchronizace čeká na tebe"),
    "Klikni a pozri si, čo sa má zmeniť. Dovtedy sa nič nezmaže ani neprepíše.": ("Click to see what is about to change. Until then nothing is deleted or overwritten.", "Klikni a podívej se, co se má změnit. Do té doby se nic nesmaže ani nepřepíše."),
    # stav
    "Zdieľanie je vypnuté": ("Sharing is off", "Sdílení je vypnuté"),
    "Zdieľam na sieti {0}": ("Sharing on {0}", "Sdílím v síti {0}"),
    "Nie si pripojený k žiadnej sieti": ("You are not connected to any network", "Nejsi připojený k žádné síti"),
    "Pozastavené – aktuálna sieť nie je dôveryhodná": ("Paused – the current network is not trusted", "Pozastaveno – aktuální síť není důvěryhodná"),
    "Spúšťam…": ("Starting…", "Spouštím…"),
    # aktivita a chyby
    "Odmietnuté {0} (mimo lokálnej siete)": ("Refused {0} (outside the local network)", "Odmítnuto {0} (mimo místní síť)"),
    "{0} sa pripojil": ("{0} connected", "{0} se připojil"),
    "{0} – nesprávne heslo": ("{0} – wrong password", "{0} – nesprávné heslo"),
    "{0} sa odpojil": ("{0} disconnected", "{0} se odpojil"),
    "Neprepísané, súbor už existuje: {0}": ("Not overwritten, the file already exists: {0}", "Nepřepsáno, soubor už existuje: {0}"),
    "Prerušené nahrávanie {0}": ("Upload interrupted: {0}", "Přerušené nahrávání {0}"),
    "Nie je vybraný žiadny priečinok": ("No folder is selected", "Není vybraná žádná složka"),
    "Šifrované FTP sa nepodarilo pripraviť": ("Encrypted FTP could not be prepared", "Šifrované FTP se nepodařilo připravit"),
    "Port {0} sa nedá použiť: {1}": ("Port {0} can't be used: {1}", "Port {0} nejde použít: {1}"),
    "Server beží na {0} ({1})": ("Server running at {0} ({1})", "Server běží na {0} ({1})"),
    "Server zastavený": ("Server stopped", "Server zastavený"),
    "Zdieľanie vypnuté": ("Sharing turned off", "Sdílení vypnuté"),
    "FTP vypnuté": ("FTP turned off", "FTP vypnuté"),
    "Odpojené od dôveryhodnej siete – server zastavený": ("Left the trusted network – server stopped", "Odpojeno od důvěryhodné sítě – server zastavený"),
    "Aplikácia ukončená": ("App closed", "Aplikace ukončená"),
    "Rýchly režim nie je k dispozícii": ("Fast mode is not available", "Rychlý režim není k dispozici"),
    "Rýchly režim: {0}": ("Fast mode: {0}", "Rychlý režim: {0}"),
    "Rýchly režim sa nedá spustiť: {0}": ("Fast mode can't start: {0}", "Rychlý režim nejde spustit: {0}"),
    "{0}: prišiel text": ("{0}: text received", "{0}: přišel text"),
    "{0}: zmazané {1}": ("{0}: deleted {1}", "{0}: smazáno {1}"),
    "Na adrese {0} je iné zariadenie, nie {1}": ("There is a different device at {0}, not {1}", "Na adrese {0} je jiné zařízení, ne {1}"),
    "Na adrese {0} je iné zariadenie": ("There is a different device at {0}", "Na adrese {0} je jiné zařízení"),
    "Neznáme zariadenie": ("Unknown device", "Neznámé zařízení"),
    "Zariadenie": ("Device", "Zařízení"),
    "Počítač": ("Computer", "Počítač"),
    "konflikt": ("conflict", "konflikt"),                 # v názve druhej verzie súboru
    "zariadenie": ("device", "zařízení"),
    # odpovede pluginu pre Total Commander
    "Zdieľanie v appke je vypnuté alebo v tejto sieti nepovolené.": ("Sharing is off in the app or not allowed on this network.", "Sdílení v appce je vypnuté nebo v této síti nepovolené."),
    "Zariadenie nie je dostupné.": ("The device is not available.", "Zařízení není dostupné."),
    "Zariadenie neodpovedá.": ("The device is not responding.", "Zařízení neodpovídá."),
    "Na tej adrese je iné zariadenie.": ("There is a different device at that address.", "Na té adrese je jiné zařízení."),
    "Druhé zariadenie ťa už nemá medzi prepojenými. Prepoj ich v appke znova.": ("The other device no longer has you among its paired devices. Pair them again in the app.", "Druhé zařízení tě už nemá mezi propojenými. Propoj je v appce znovu."),
    "Druhé zariadenie to nedovoľuje.": ("The other device doesn't allow it.", "Druhé zařízení to nedovoluje."),
    "Už tam nie je.": ("It is no longer there.", "Už tam není."),
    "Taký názov tam už je.": ("That name is already there.", "Takový název tam už je."),
    "Tento názov sa tu nedá použiť.": ("This name can't be used here.", "Tento název tady nejde použít."),
    "Zariadenie je zaneprázdnené, skús to o chvíľu.": ("The device is busy, try again in a moment.", "Zařízení je zaneprázdněné, zkus to za chvíli."),
    "Nie je dosť miesta.": ("Not enough space.", "Není dost místa."),
    "Priečinok nie je prázdny.": ("The folder is not empty.", "Složka není prázdná."),
    "Súbor sa počas kopírovania menil.": ("The file changed while it was being copied.", "Soubor se během kopírování měnil."),
    "Toto sa tu nedá.": ("This can't be done here.", "Tohle tady nejde."),
    "Také zariadenie medzi prepojenými nie je.": ("There is no such paired device.", "Takové zařízení mezi propojenými není."),
    "Čítanie alebo zápis zlyhal.": ("Reading or writing failed.", "Čtení nebo zápis selhal."),
}
FILES = {"sk": ("súbor", "súbory", "súborov"), "en": ("file", "files", "files"), "cs": ("soubor", "soubory", "souborů")}


def use(wanted: str | None) -> str:
    global code
    code = wanted if wanted in LANGS else DEFAULT
    return code


def tr(text: str, *values) -> str:
    if code != "sk":
        text = TEXTS[text][LANGS.index(code) - 1] if text in TEXTS else text
    return text.format(*values) if values else text


def files(n: int) -> str:
    return f"{n} {FILES[code][0 if n == 1 else 1 if 1 < n < 5 else 2]}"
