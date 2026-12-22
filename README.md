# Patrik's WiFi Share

Zdieľanie priečinkov medzi počítačmi a telefónom v tej istej Wi-Fi. Bez cloudu, bez účtu a bez káblov: súbory idú priamo z jedného zariadenia na druhé.

![Hlavné okno s práve prebiehajúcim prenosom](docs/img/hlavne-okno.png)

**[Stiahnuť najnovšiu verziu pre Windows a Android](../../releases/latest)**

## Čo vie

- **Rýchly šifrovaný režim** medzi zariadeniami s appkou. Prerušený prenos pokračuje tam, kde skončil.
- **Nájde zariadenia samo.** Prepojíš ich raz, porovnaním šesťmiestneho kódu na oboch obrazovkách.
- **Viac zariadení naraz**, oboma smermi. Priebeh a rýchlosť vidíš v rohu okna.
- **Vlastné pravidlá pre každú sieť.** V novej sieti sa appka najprv opýta a dovtedy nič nezdieľa.
- **Práva pre každý priečinok:** iba čítať, čítať a nahrávať nové, alebo všetko.
- **Šifrované FTP** (FTPS) pre zariadenia, na ktorých appka nie je.
- **3D pohľad** na zapojenie s animovanými káblami a prenosmi, vo Windows aj v mobile.
- Šesť farebných tém, animované pozadia a zvuky. Vzhľad sa vie zladiť na všetkých prepojených zariadeniach.

## Inštalácia vo Windows

1. Zo stránky [vydaní](../../releases/latest) stiahni súbor `Patriks-WiFi-Share-…-windows.zip`.
2. Rozbaľ ho na trvalé miesto, napríklad do Dokumentov. Nespúšťaj program priamo zo zipu.
3. Spusti **Patriks WiFi Share.exe**. Priečinok `_internal` nechaj vedľa neho.

Program nie je podpísaný, preto môže Windows ukázať modré upozornenie. Pokračuj cez **Ďalšie informácie** a **Spustiť aj tak**. Python ani nič ďalšie inštalovať netreba. Skúšané na Windows 11 (64-bit).

Keď sa Windows opýta na **firewall**, povoľ prístup, inak sa ostatné zariadenia nepripoja. Dá sa to aj neskôr v **Nastaveniach** pri položke **Prístup cez firewall**.

## Ako sa používa

### 1. Pridaj priečinky

Klikni na **Pridať priečinok** a pri každom vyber, čo s ním môžu ostatní robiť. Pre telefóny sa hodí **Čítať a nahrávať nové**: nič sa nedá zmazať ani prepísať.

### 2. Prepoj zariadenia

Otvor appku na oboch zariadeniach v tej istej Wi-Fi. V časti **Nájdené v sieti** klikni na **Prepojiť** a porovnaj kód.

![Porovnanie kódu pri prepájaní](docs/img/prepojenie.png)

Potvrď ho, len ak je na oboch obrazovkách **rovnaký**. Práve to zaručuje, že sa medzi vás nikto nevložil.

### 3. Prenášaj súbory

Klikni na prepojené zariadenie, otvor priečinok a vyber súbory. Do priečinka, ktorý to dovoľuje, môžeš aj posielať.

| Výber súborov | Prenosy v rohu okna |
|---|---|
| ![Výber súborov na telefóne](docs/img/subory.png) | ![Tri prenosy naraz](docs/img/prenosy.png) |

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
| Vyhľadávanie v sieti | zapnuté | Zariadenia sa nájdu cez mDNS. Po vypnutí nie si v sieti vidno a adresu zadáš ručne. |
| Prístup cez FTP | zapnuté | Pre zariadenia bez appky, vždy šifrovane. |
| Povoliť aj nešifrované FTP | vypnuté | Pre Prieskumníka a staršie programy. |

## Telefón s Androidom

<p>
  <img src="docs/img/android-hlavna.png" width="24%" alt="Hlavná obrazovka s dvoma prenosmi">
  <img src="docs/img/android-kod.png" width="24%" alt="Porovnanie kódu">
  <img src="docs/img/android-priecinok.png" width="24%" alt="Výber súborov v počítači">
  <img src="docs/img/android-laguna.png" width="24%" alt="Téma Lagúna">
</p>

Funguje rovnako ako vo Windows. Súbory môžeš do počítača poslať aj z inej appky cez **Zdieľať**, prijaté sa ukladajú do priečinka **Stiahnuté / WiFi Share**.

### Inštalácia

1. V telefóne s Androidom 10 alebo novším otvor stránku [vydaní](../../releases/latest) a stiahni súbor `Patriks-WiFi-Share-…-android.apk`.
2. Otvor ho. Ak sa telefón opýta, povoľ prehliadaču inštalovať appky. Appka nie je z Obchodu Play, preto môže telefón ukázať upozornenie.
3. Novšiu verziu nainštaluj rovnako cez starú, nastavenia aj prepojenia ostanú.

## Bezpečnosť

- Rýchly režim používa TLS 1.3 a obe strany sa preukazujú kľúčom, ktorý si vymenili pri prepojení. Neprepojené zariadenie sa k súborom nedostane.
- Appka zdieľa len v sieťach, ktoré povolíš, a len zariadeniam z tej istej siete.
- Sieť neprehľadáva. Používa bežné mDNS, rovnako ako tlačiarne alebo televízory.
- Kto je v tej istej Wi-Fi, vidí názov zariadenia a vie zdieľanie zahltiť, k súborom sa však nedostane.
- Program neprešiel nezávislým bezpečnostným auditom.

Presný opis komunikácie je v [PROTOCOL.md](PROTOCOL.md).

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
```

Mobilnú appku zostavíš v priečinku [`android`](android) s JDK 21 a Android SDK:

```
cd android
gradlew assembleDebug
```

Samostatný program zostaví `build.ps1`, výsledok je v priečinku `dist`. Okno sa dá pozrieť aj v prehliadači s vymyslenými údajmi: `wifishare/ui/index.html#ukazka`.

### Nové vydanie

Na GitHube otvor **Actions**, **Nové vydanie**, **Run workflow** a vyber druh zmeny. Číslo verzie sa zvýši samo podľa posledného vydania, testy prebehnú a do nového vydania sa pridá zip pre Windows aj APK pre Android.

| Zmena | Príklad |
|---|---|
| oprava | 1.0.0 → 1.0.1 |
| novinka | 1.0.1 → 1.1.0 |
| velka | 1.1.0 → 2.0.0 |

APK sa podpisuje kľúčom z tajomstiev repozitára `WFS_KEY_BASE64` a `WFS_KEY_PASSWORD`. Ak si repozitár skopíruješ, vytvor si vlastný kľúč s aliasom `wifishare` a v súbore `release.yml` zmeň jeho odtlačok.

## Licencia

[MIT](LICENSE)
