package app.wifishare

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Test

class LangTest {
    @After fun back() { lang = DEFAULT_LANG }

    @Test fun englishFirst() {
        assertEquals("en", lang)
        assertEquals("Received", tr(INBOX))
    }

    @Test fun slovak() {
        lang = "sk"
        assertEquals("Zálohované: 3", tr("Zálohované: {0}", 3))
        assertEquals("3 súbory", files(3))
        assertEquals("1,5 MB", size(1572864))
    }

    @Test fun english() {
        lang = "en"
        assertEquals("Backed up: 3", tr("Zálohované: {0}", 3))
        assertEquals("{1} \$x wants to pair", tr("{0} sa chce prepojiť", "{1} \$x"))
        assertEquals(listOf("1 file", "3 files", "5 files"), listOf(1, 3, 5).map(::files))
        assertEquals(listOf("1 transfer", "3 transfers", "5 transfers"), listOf(1, 3, 5).map(::moving))
        assertEquals("1.5 MB", size(1572864))
        assertEquals("2 MB", size(2097152))
        assertEquals("Not enough space", why("nospace"))
        assertEquals("Waiting for charging.", backupWhy("charging"))
    }

    @Test fun czech() {
        lang = "cs"
        assertEquals(listOf("1 soubor", "3 soubory", "5 souborů"), listOf(1, 3, 5).map(::files))
        assertEquals(listOf("1 přenos", "3 přenosy", "5 přenosů"), listOf(1, 3, 5).map(::moving))
        assertEquals("1,5 MB", size(1572864))
    }

    @Test fun everyTheme() {
        lang = "en"
        for (t in THEMES.values) assert(tr(t.name) != t.name || t.name == "Grafit") { t.name }
        for (m in MODES.values) assert(tr(m) != m) { m }
        for (b in BACKGROUNDS.values) assert(tr(b) != b) { b }
    }
}
