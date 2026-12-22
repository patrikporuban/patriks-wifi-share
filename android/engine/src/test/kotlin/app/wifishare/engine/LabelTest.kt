package app.wifishare.engine

import org.junit.Assert.*
import org.junit.Test

class LabelTest {
    @Test fun hintOnlyForNonAscii() {
        assertNull(Label.hint("Notebook"))
        val h = Label.hint("Ľubov Počítač")!!
        assertFalse(h.contains('='))
        assertEquals("Ľubov Počítač", Label.shown("ľubov počítač", h))
        assertEquals("Ľubov Počítač (2)", Label.shown("ľubov počítač (2)", h))
    }

    @Test fun hintNeverReplacesOtherName() {
        val h = Label.hint("Môj počítač")
        assertEquals("Cudzí", Label.shown("Cudzí", h))
        assertEquals("abc", Label.shown("abc", null))
        assertEquals("abc", Label.shown("abc", "%%%"))
        assertEquals("a".repeat(41), Label.shown("a".repeat(41), java.util.Base64.getUrlEncoder().encodeToString("A".repeat(41).toByteArray())))
    }

    @Test fun labelFitsDns() {
        val l = Label.of("ž".repeat(40))
        assertEquals(31, l.length)
        assertTrue(Label.of("😀".repeat(20)).toByteArray().size <= 63)
        assertEquals("Telefón", Label.of("Telefón"))
    }
}