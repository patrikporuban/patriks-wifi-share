"""Jazyky: každý text okna, programu, pluginu aj appky v telefóne musí mať anglický a český preklad.
Číta zdrojové súbory, nič nespúšťa. Spustenie: python tests/test_lang.py"""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("WIFISHARE_HOME", str(Path(tempfile.mkdtemp(prefix="wfs-lang-", dir=os.environ.get("WFS_TEST_DIR"))) / "home"))
ROOT = Path(__file__).resolve().parents[1]
UI, KT = ROOT / "wifishare" / "ui", ROOT / "android/app/src/main/kotlin/app/wifishare"
sys.path.insert(0, str(ROOT / "wifishare"))
import commander  # noqa: E402
import core  # noqa: E402
import lang  # noqa: E402

SK = re.compile("[áäčďéíľĺňóôŕšťúýžÁČĎÉÍĽŇÓŠŤÚÝŽ]")
ONLY_SK = re.compile("[äľĺôŕĽ]")                      # tieto písmená čeština nemá
LETTER = re.compile(r"[A-Za-zÀ-ž]")
ATTR = re.compile(r'\b(aria-label|title|placeholder)="([^"]*)"')


def js_lex(s):
    out=[]; i=0; n=len(s); prev=""
    def code(i,end):
        nonlocal prev
        depth=0
        while i<n:
            c=s[i]
            if c in " \t\r\n": i+=1; continue
            if s.startswith("//",i): i=s.find("\n",i); i=n if i<0 else i; continue
            if s.startswith("/*",i): i=s.index("*/",i)+2; continue
            if c in "\"'":
                j=i+1
                while s[j]!=c: j+=2 if s[j]=="\\" else 1
                out.append(("str",i,j+1,s[i+1:j])); i=j+1; prev='"'; continue
            if c=="`": i=tpl(i); prev='"'; continue
            if c=="/" and (prev in "(,=:[!&|?{};+-*%<>~^" or prev==""  or re.search(r"\b(return|typeof|case|in|of)\s*$",s[max(0,i-9):i])):
                j=i+1; cl=False
                while cl or s[j]!="/":
                    if s[j]=="\\": j+=1
                    elif s[j]=="[": cl=True
                    elif s[j]=="]": cl=False
                    j+=1
                i=j+1
                while i<n and s[i].isalpha(): i+=1
                prev='"'; continue
            if c=="{": depth+=1
            if c=="}":
                if end and depth==0: return i
                depth-=1
            prev=c; i+=1
        return i
    def tpl(i):
        nonlocal prev
        a=i; i+=1; parts=[]; st=i
        while s[i]!="`":
            if s[i]=="\\": i+=2; continue
            if s.startswith("${",i):
                parts.append(s[st:i]); prev="{"; i=code(i+2,True)+1; st=i; continue
            i+=1
        parts.append(s[st:i]); out.append(("tpl",a,i+1,parts)); return i+1
    code(0,False); return sorted(out,key=lambda x:x[1])


def pieces(parts):
    """Texty šablóny tak, ako ich hľadá T`` v ui/lang.js."""
    s = "".join(p + (f"\x01{i}\x02" if i < len(parts) - 1 else "") for i, p in enumerate(parts))
    for k, x in enumerate(re.split(r"(<[^>]*>)", s)):
        for t in [x] if k % 2 == 0 else [m[2] for m in ATTR.finditer(x)]:
            if LETTER.search(re.sub("\x01\\d+\x02|&nbsp;", "", t)):
                at = iter(range(9))
                yield " ".join(re.sub("\x01\\d+\x02", lambda _: "{%d}" % next(at), t).split())


def kt_lex(s,i=0,end=False):
    out=[]; n=len(s); depth=0
    while i<n:
        c=s[i]
        if s.startswith("//",i): i=s.find("\n",i); i=n if i<0 else i; continue
        if s.startswith("/*",i): i=s.index("*/",i)+2; continue
        if s.startswith('"""',i): i=s.index('"""',i+3)+3; continue
        if c=="'": i+=1; i+=2 if s[i]=="\\" else 1; i=s.index("'",i)+1; continue
        if c=='"':
            a=i; i+=1; t=""; v=[]
            while s[i]!='"':
                if s[i]=="\\": t+=s[i:i+2]; i+=2; continue
                if s.startswith("${",i):
                    j,sub=kt_lex(s,i+2,True); out+=sub; t+="{%d}"%len(v); v.append(s[i+2:j]); i=j+1; continue
                m=re.match(r"\$([A-Za-z_]\w*)",s[i:])
                if m: t+="{%d}"%len(v); v.append(m[1]); i+=m.end(); continue
                t+=s[i]; i+=1
            i+=1; out.append((a,i,t,v)); continue
        if c=="{": depth+=1
        if c=="}":
            if end and depth==0: return i,out
            depth-=1
        i+=1
    return i,out


def slots(text):
    return sorted(re.findall(r"\{\d\}", text))


class Lang(unittest.TestCase):
    maxDiff = None

    def pairs(self, table):
        self.assertGreater(len(table), 50)
        for sk, (en, cs) in table.items():
            with self.subTest(sk):
                self.assertTrue(en.strip() and cs.strip())
                self.assertEqual(slots(sk), slots(en))
                self.assertEqual(slots(sk), slots(cs))
                self.assertIsNone(SK.search(en), en)
                self.assertIsNone(ONLY_SK.search(cs), cs)
                for x in (en, cs):                     # medzery na okraji spájajú vety
                    self.assertEqual(sk[-1:] == " ", x[-1:] == " ", x)

    def test_window(self):
        table = json.loads("{" + re.search(r"const TEXTS = \{\n(.*?)\n\};", (UI / "lang.js").read_text("utf-8"), re.S)[1] + "}")
        self.pairs(table)
        tidy, missing = {" ".join(k.split()) for k in table}, []
        page = (UI / "index.html").read_text("utf-8")
        a, b = page.rindex("<script>") + 8, page.rindex("</script>")
        for name, js in (("index.html", page[a:b]), ("space.js", (UI / "space.js").read_text("utf-8"))):
            demo = (js.index("/* ---------- ukážka v prehliadači"), js.index("function boot(a)")) if name == "index.html" else (0, 0)
            for kind, i, j, v in js_lex(js):
                if demo[0] < i < demo[1]:
                    continue
                if kind == "tpl":
                    marked = js[i - 1] == "T"
                    missing += [(name, t) for t in pieces(v) if t not in tidy and (marked or SK.search(t)) or t in tidy and not marked and SK.search(t)]
                elif js[i - 2:i] == "_(" and js[j] == ")":
                    if " ".join(v.split()) not in tidy:
                        missing.append((name, v))
                elif SK.search(v) and v not in ("Slovenčina", "Čeština"):
                    missing.append((name, v))
        body = re.sub(r"<(script|style)\b.*?</\1>", "", page[page.index("<body>"):a - 8], flags=re.S)
        for t in [m[2] for m in ATTR.finditer(body)] + re.split(r"<[^>]*>", body):
            t = " ".join(t.split())
            if re.search(r"[A-Za-zÀ-ž]{3}", t) and t not in tidy:
                missing.append(("html", t))
        missing += [("témy", t["name"]) for t in json.loads(re.search(r'<script id="themes"[^>]*>(.*?)</script>', page, re.S)[1]).values() if t["name"] not in tidy]
        self.assertEqual(missing, [])

    def test_program(self):
        self.pairs(lang.TEXTS)
        used = set(commander.ERRORS.values())
        for f in (ROOT / "wifishare").glob("*.py"):
            used |= set(re.findall(r"""\btr\(["']([^"']+)["']""", f.read_text("utf-8")))
        self.assertEqual(used ^ set(lang.TEXTS), set())

    def test_program_speaks(self):
        self.assertEqual((lang.code, core.Config().language), ("en", "en"))       # predvolená je angličtina
        self.addCleanup(lang.use, lang.DEFAULT)
        lang.use("sk")
        self.assertEqual([lang.files(n) for n in (0, 1, 3, 5)], ["0 súborov", "1 súbor", "3 súbory", "5 súborov"])
        self.assertEqual(lang.use("en"), "en")
        self.assertEqual(lang.tr("{0} sa pripojil", "{1} {x}"), "{1} {x} connected")
        self.assertEqual([lang.files(n) for n in (0, 1, 3, 5)], ["0 files", "1 file", "3 files", "5 files"])
        lang.use("cs")
        self.assertEqual([lang.files(n) for n in (0, 1, 3, 5)], ["0 souborů", "1 soubor", "3 soubory", "5 souborů"])
        for bad in ("", None, "de", 5):
            self.assertEqual(lang.use(bad), "en")

    def test_phone(self):
        src = (KT / "Lang.kt").read_text("utf-8")
        table = {}
        for line in src[src.index("val TEXTS = mapOf("):].split("\n")[1:]:
            if '" to arrayOf(' in line:
                sk, en, cs = (json.loads(x[0]) for x in re.finditer(r'"(?:[^"\\]|\\.)*"', line.replace("\\$", "$")))
                table[sk] = (en, cs)
        self.pairs(table)
        missing = []
        for f in KT.glob("*.kt"):
            s = f.read_text("utf-8")
            if f.name == "Lang.kt":
                continue
            for i, _, t, _v in kt_lex(s)[1]:
                line = s[s.rfind("\n", 0, i) + 1:i]
                if s[i - 3:i] == "tr(":
                    if t not in table:
                        missing.append((f.name, t))
                elif re.match(r'    "\w+" to Theme\($', line) or re.match(r"val (MODES|BACKGROUNDS) = ", line):      # prekladá sa až pri použití
                    if LETTER.search(t) and SK.search(t) and t not in table:
                        missing.append((f.name, t))
                elif SK.search(t) and not re.match(r"fun files\(", line):
                    missing.append((f.name, t))
        self.assertEqual(missing, [])

    def test_phone_scene(self):
        """3D scénu má telefón z Windows, slová jej však posiela appka. Musia tam byť všetky a v rovnakom poradí."""
        html = (ROOT / "android/app/src/main/assets/space.html").read_text("utf-8")
        words = json.loads(re.search(r"const WORDS = (\[.*?\]);", html)[1])
        sent = re.search(r'"words" to listOf\((.*?)\n        "status"', (KT / "Space3D.kt").read_text("utf-8"), re.S)[1]
        self.assertEqual(re.findall(r'\btr\("([^"]+)"', sent), words)
        used = set()
        js = (UI / "space.js").read_text("utf-8")
        for kind, i, j, v in js_lex(js):
            if kind == "tpl" and js[i - 1] == "T":
                used |= set(pieces(v))
            elif kind != "tpl" and js[i - 2:i] == "_(":
                used.add(v)
        self.assertGreater(len(used), 3)
        self.assertEqual(used - set(words), set())


if __name__ == "__main__":
    unittest.main()
