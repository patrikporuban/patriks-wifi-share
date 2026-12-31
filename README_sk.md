# Patrik's WiFi Share

[English](README.md) | **Slovensky**

Zdieľanie priečinkov medzi počítačmi a telefónom v tej istej Wi-Fi. Bez cloudu, bez účtu a bez káblov: súbory idú priamo z jedného zariadenia na druhé.

https://github.com/user-attachments/assets/70c76260-4dbe-458c-b1a7-32f350b279cc

Hudba: [Proximity](https://pixabay.com/music/drum-n-bass-proximity-liquid-drum-and-bass-186378/) od penguinmusic z Pixabay.

![Hlavné okno s práve prebiehajúcim prenosom](docs/img/hlavne-okno.png)

**[Stiahnuť najnovšiu verziu pre Windows a Android](../../releases/latest)**

> Appka sa po prvom spustení otvorí v angličtine. Slovenčinu zapneš cez **Settings** vpravo dole, v časti **Language**. V telefóne je to na rovnakom mieste.

## Čo vie

- **Rýchly šifrovaný režim** medzi zariadeniami s appkou. Prerušený prenos pokračuje tam, kde skončil.
- **Nájde zariadenia samo.** Prepojíš ich raz, porovnaním šesťmiestneho kódu alebo naskenovaním QR kódu.
- **Pretiahni a pošli.** Súbory pustíš na zariadenie v okne alebo ich pošleš z Prieskumníka cez **Poslať do**.
- **Texty a odkazy** pošleš priamo na druhé zariadenie.
- **Náhľady fotiek a hľadanie** v priečinkoch druhého zariadenia.
- **Fotky z telefónu sa zálohujú samy** do počítača, keď si doma na Wi-Fi.
- **Synchronizácia priečinka** medzi dvoma počítačmi, so staršími verziami zmenených súborov.
- **Plugin pre Total Commander:** zariadenie otvoríš ako disk.
- **Viac zariadení naraz**, oboma smermi. Priebeh a rýchlosť vidíš v rohu okna.
- **Vlastné pravidlá pre každú sieť.** V novej sieti sa appka najprv opýta a dovtedy nič nezdieľa.
- **Práva pre každý priečinok:** iba čítať, čítať a nahrávať nové, alebo všetko.
- **Šifrované FTP** (FTPS) pre zariadenia, na ktorých appka nie je.
- **Slovenčina, angličtina a čeština**, na každom zariadení sa vyberá zvlášť.
- **3D pohľad** na zapojenie s animovanými káblami a prenosmi, vo Windows aj v mobile.
- Šesť farebných tém, animované pozadia a zvuky. Vzhľad sa vie zladiť na všetkých prepojených zariadeniach.

## Inštalácia vo Windows

1. Zo stránky [vydaní](../../releases/latest) stiahni `Patriks-WiFi-Share-…-setup.exe` a spusti ho. Nainštaluje sa len pre tvoj účet, bez práv správcu, a pridá appku do ponuky Štart.
2. Novšiu verziu nainštaluj rovnako cez starú, nastavenia aj prepojenia ostanú.

Bez inštalácie: stiahni `Patriks-WiFi-Share-…-windows.zip`, rozbaľ ho na trvalé miesto a spusti **Patriks WiFi Share.exe**. Priečinok `_internal` nechaj vedľa neho.

Program nie je podpísaný, preto môže Windows ukázať modré upozornenie. Pokračuj cez **Ďalšie informácie** a **Spustiť aj tak**. Python ani nič ďalšie inštalovať netreba. Skúšané na Windows 11 (64-bit).

Keď sa Windows opýta na **firewall**, povoľ prístup, inak sa ostatné zariadenia nepripoja. Dá sa to aj neskôr v **Nastaveniach** pri položke **Prístup cez firewall**.

## Ako sa používa

### 1. Pridaj priečinky

Klikni na **Pridať priečinok** a pri každom vyber, čo s ním môžu ostatní robiť. Pre telefóny sa hodí **Čítať a nahrávať nové**: nič sa nedá zmazať ani prepísať.

### 2. Prepoj zariadenia

Otvor appku na oboch zariadeniach v tej istej Wi-Fi. V časti **Nájdené v sieti** klikni na **Prepojiť** a porovnaj kód.

![Porovnanie kódu pri prepájaní](docs/img/prepojenie.png)

Potvrď ho, len ak je na oboch obrazovkách **rovnaký**. Práve to zaručuje, že sa medzi vás nikto nevložil.

S telefónom to ide aj bez porovnávania: v počítači klikni na **Ukázať QR kód** a v telefóne vyber **Naskenovať QR kód**. Kód platí dve minúty a dá sa použiť raz.

![QR kód na prepojenie](docs/img/qr-kod.png)

### 3. Prenášaj súbory

Klikni na prepojené zariadenie, otvor priečinok a vyber súbory. Do priečinka, ktorý to dovoľuje, môžeš aj posielať. Súbory do neho pošleš aj tak, že ich z Prieskumníka pretiahneš na zariadenie, v 2D aj v 3D pohľade.

V Prieskumníkovi funguje aj pravé tlačidlo myši, **Poslať do**, **Patrik's WiFi Share**. Vo Windows 11 je táto ponuka pod **Zobraziť ďalšie možnosti**.

| Výber súborov | Prenosy v rohu okna |
|---|---|
| ![Výber fotiek s náhľadmi](docs/img/nahlady.png) | ![Tri prenosy naraz](docs/img/prenosy.png) |

### Texty a odkazy

Pri prepojenom zariadení klikni na **Poslať text**. Na druhej strane sa ukáže karta, z ktorej sa text dá skopírovať alebo odkaz otvoriť. Nič sa neposiela, nekopíruje ani neotvára samo a prijatý text sa nikam neukladá.

![Prijatý text s odkazom](docs/img/prijaty-text.png)

### Automatická záloha fotiek z telefónu

1. V počítači pridaj priečinok na fotky a nastav mu **Čítať a nahrávať nové**.
2. V telefóne otvor **Nastavenia** a zapni **Zálohovať fotky**.
3. Vyber počítač, priečinok a albumy a povoľ prístup k fotkám.

Nové fotky, prípadne aj videá, sa potom kopírujú samy, keď je telefón v rovnakej Wi-Fi ako počítač a zdieľanie je zapnuté. Cez mobilné dáta nikdy. V počítači sa rozdelia podľa mesiacov. Nič sa nemaže ani neprepisuje, ani v telefóne, ani v počítači. Ak fotku zmažeš v telefóne, kópia v počítači ostane. Keď sa spojenie preruší, záloha pokračuje sama od miesta, kde skončila.

<p align="center"><img src="docs/img/android-zaloha.png" width="30%" alt="Nastavenie zálohovania fotiek v telefóne"></p>

### Synchronizácia medzi počítačmi

Klikni na **Synchronizácia** vľavo hore, potom na **Nová synchronizácia**, a vyber počítač a priečinok na oboch stranách. Priečinok na druhom počítači musí mať nastavené **Čítať, nahrávať aj mazať**. Nastavuje sa to len na jednom z dvoch počítačov.

Pri prvom spojení sa nič nezmaže. Potom sa každá zmena aj zmazanie prenesie na druhý počítač. Keď sa súbor zmenil na oboch, ostanú obe verzie. Zmazané a prepísané súbory ostávajú 30 dní medzi staršími verziami, najviac 5 GB. Ak by sa malo naraz zmazať alebo prepísať veľa súborov, appka sa najprv opýta.

![Potvrdenie väčšej zmeny pri synchronizácii](docs/img/synchronizacia.png)

Synchronizácia nenahrádza zálohu: čo zmažeš na jednom počítači, zmaže sa aj na druhom.

### Total Commander

Zo stránky [vydaní](../../releases/latest) stiahni `Patriks-WiFi-Share-…-total-commander.zip` a otvor ho v Total Commanderi, inštaláciu ponúkne sám. Appka musí bežať.

Zariadenia nájdeš v **Sieti** pod **Patrik's WiFi Share**. V každom sú priečinky, ktoré zdieľa, a fungujú v nich bežné klávesy ako F5 na kopírovanie, aj náhľady fotiek.

![Telefón a počítač v Total Commanderi](docs/img/total-commander.png)

Aby bolo zariadenie hore ako disk, označ ho, stlač **Alt+Enter**, potom klikni pravým tlačidlom myši na prázdne miesto v hornej lište a vyber **Prilepiť**.

### 3D pohľad

Hore v okne prepni **2D** na **3D**. Ťahaním myšou scénu otočíš, kolieskom priblížiš a dvojklikom vrátiš späť. Na priečinky, zariadenia aj konektor sa dá klikať rovnako ako v 2D. V telefóne scénu otočíš prstom, priblížiš dvoma prstami a vrátiš dvojitým ťuknutím.

![3D pohľad s priečinkami, konektorom a zariadeniami](docs/img/pohlad-3d.png)

### Zariadenie bez appky

Pripoj sa cez **FileZillu**, **WinSCP** alebo iný program, ktorý vie FTPS. Adresu, meno a heslo nájdeš dole v okne. Program sa prvý raz opýta na neznámy certifikát, pretože si ho appka vydáva sama.

Prieskumník vo Windows šifrované FTP nevie. Ak ho potrebuješ, zapni v Nastaveniach **Povoliť aj nešifrované FTP**. Heslo aj súbory potom idú po sieti čitateľne.

## Nastavenia

![Nastavenia siete a FTP](docs/img/nastavenia.png)

| Položka | Predvolene | Na čo je |
|---|---|---|
| Spúšťať s Windows | vypnuté | Appka po prihlásení čaká pri hodinách. |
| Jazyk | angličtina | Slovenčina, English alebo Čeština. |
| Vyhľadávanie v sieti | zapnuté | Zariadenia sa nájdu cez mDNS. Po vypnutí nie si v sieti vidno a adresu zadáš ručne. |
| Poslať do v Prieskumníkovi | zapnuté | Pridá appku do ponuky **Poslať do**. |
| Upozorniť na novú verziu | zapnuté | Raz za deň sa opýta GitHubu na číslo poslednej verzie. Nič nesťahuje ani neinštaluje. |
| Prístup cez FTP | zapnuté | Pre zariadenia bez appky, vždy šifrovane. |
| Povoliť aj nešifrované FTP | vypnuté | Pre Prieskumníka a staršie programy. |

### Odinštalovanie

1. V **Nastaveniach** vypni **Spúšťať s Windows** a **Poslať do v Prieskumníkovi**.
2. Ak si použil/a inštalátor, odstráň appku v **Nastavenia Windows → Aplikácie → Nainštalované aplikácie**. Pri zipe ukonči appku cez ikonu pri hodinách a zmaž jej priečinok.
3. Ak chceš zmazať aj nastavenia a prepojenia, zmaž `%APPDATA%\WiFiShare`.
4. Ak si povolil/a prístup cez firewall, pravidlá odstráň v **Windows Defender Firewall → Povoliť aplikáciu**. Pravidlo pridané z appky odstráni tento príkaz spustený ako správca: `netsh advfirewall firewall delete rule name="WiFi Share (FTP)"`
5. Plugin pre Total Commander sa odstraňuje v **Konfigurácia → Možnosti → Pluginy → Pluginy súborového systému**.

## Telefón s Androidom

<p>
  <img src="docs/img/android-hlavna.png" width="24%" alt="Hlavná obrazovka s dvoma prenosmi">
  <img src="docs/img/android-kod.png" width="24%" alt="Porovnanie kódu">
  <img src="docs/img/android-priecinok.png" width="24%" alt="Výber súborov v počítači">
  <img src="docs/img/android-laguna.png" width="24%" alt="Téma Lagúna">
</p>

Funguje rovnako ako vo Windows. Súbory môžeš do počítača poslať aj z inej appky cez **Zdieľať**, rovnako texty a odkazy. Prijaté súbory sa ukladajú do priečinka **Stiahnuté / WiFi Share**.

### Inštalácia

1. V telefóne s Androidom 10 alebo novším otvor stránku [vydaní](../../releases/latest) a stiahni súbor `Patriks-WiFi-Share-…-android.apk`.
2. Otvor ho. Ak sa telefón opýta, povoľ prehliadaču inštalovať appky. Appka nie je z Obchodu Play, preto môže telefón ukázať upozornenie.
3. Novšiu verziu nainštaluj rovnako cez starú, nastavenia aj prepojenia ostanú.

## Bezpečnosť

- Rýchly režim používa TLS 1.3 a obe strany sa preukazujú kľúčom, ktorý si vymenili pri prepojení. Neprepojené zariadenie sa k súborom nedostane.
- Appka zdieľa len v sieťach, ktoré povolíš, a len zariadeniam z tej istej siete.
- Súbory ani texty nejdú cez internet. Jediné spojenie von je otázka GitHubu na novú verziu, ktorá sa dá vypnúť.
- Telefón použije kameru, len kým máš otvorené skenovanie QR kódu. Obraz sa nikam neukladá.
- Sieť neprehľadáva. Používa bežné mDNS, rovnako ako tlačiarne alebo televízory.
- Kto je v tej istej Wi-Fi, vidí názov zariadenia a vie zdieľanie zahltiť, k súborom sa však nedostane.
- Program neprešiel nezávislým bezpečnostným auditom.

Presný opis komunikácie je v [PROTOCOL.md](PROTOCOL.md).

## Súkromie

Appka nemá účet, štatistiky ani náš server. Súbory a texty idú len medzi tvojimi zariadeniami v miestnej sieti.

- Keď je zapnuté **hľadanie v sieti**, názov tvojho zariadenia vidia ostatní v tej istej sieti.
- Vo Windows sa **Upozorniť na novú verziu** (predvolene zapnuté) raz za deň opýta GitHubu na číslo poslednej verzie. GitHub pritom vidí tvoju IP adresu ako pri každej webovej požiadavke, appka neposiela verziu ani nič o počítači. Dá sa to vypnúť v **Nastaveniach**.

## Code signing policy

Vydania **zatiaľ nie sú podpísané**. Plánujeme požiadať o bezplatné podpisovanie pre open source projekty od [SignPath.io](https://about.signpath.io), s certifikátom od [SignPath Foundation](https://signpath.org).

- Autor, kontrola zmien a schvaľovanie vydaní: [patrikporuban](https://github.com/patrikporuban)
- Súbory pre Windows zostavuje z tohto repozitára [GitHub Actions](.github/workflows/release.yml).
- Súkromie: pozri [Súkromie](#súkromie) vyššie.

## Pre vývojárov

Treba Python 3.13 a Windows.

```
pip install -r wifishare/requirements.txt pyinstaller
python wifishare/app.py
```

Testy:

```
python tests/test_ui.py
python tests/test_page.py
python tests/test_ftps.py
python tests/test_fast.py
python tests/test_app14.py
python tests/test_app15.py
python tests/test_lang.py
python tests/test_sync.py
python tests/test_commander.py
```

Mobilnú appku zostavíš v priečinku [`android`](android) s JDK 21 a Android SDK:

```
cd android
gradlew assembleDebug
```

Plugin pre Total Commander zostaví `totalcmd/build.ps1`, treba k nemu Zig 0.17.1. Skúša ho `tests/test_wfx.py`.

Samostatný program zostaví `build.ps1`, výsledok je v priečinku `dist`. Okno sa dá pozrieť aj v prehliadači s vymyslenými údajmi: `wifishare/ui/index.html#ukazka`.

### Nové vydanie

Na GitHube otvor **Actions**, **Nové vydanie**, **Run workflow** a vyber druh zmeny. Číslo verzie sa zvýši samo podľa posledného vydania, testy prebehnú a do nového vydania sa pridá zip pre Windows, APK pre Android aj plugin pre Total Commander.

| Zmena | Príklad |
|---|---|
| oprava | 1.0.0 → 1.0.1 |
| novinka | 1.0.1 → 1.1.0 |
| velka | 1.1.0 → 2.0.0 |

APK sa podpisuje kľúčom z tajomstiev repozitára `WFS_KEY_BASE64` a `WFS_KEY_PASSWORD`. Ak si repozitár skopíruješ, vytvor si vlastný kľúč s aliasom `wifishare` a v súbore `release.yml` zmeň jeho odtlačok.

## Licencia

[MIT](LICENSE)
