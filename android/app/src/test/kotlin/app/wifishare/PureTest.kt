package app.wifishare

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PureTest {
    @Test fun versions() {
        assertEquals("1.4.0", newer("v1.4.0", "1.3.0"))
        assertEquals("1.10.0", newer("1.10.0", "1.9.9"))
        assertEquals("2.0.0", newer("v2.0.0", "1.99.99"))
        assertNull(newer("v1.4.0", "1.4.0"))
        assertNull(newer("v1.3.9", "1.4.0"))
        for (bad in listOf(null, "", "v1.4", "1.4.0-beta", "1.4.0\n", " 1.4.0", "v1.4.0.1", "https://x", "99999.1.1")) assertNull(newer(bad, "1.0.0"))
        assertNull(newer("1.4.0", null))
    }

    @Test fun onceADay() {
        val now = 1_800_000_000_000
        assertTrue(due(now, 0))
        assertFalse(due(now, now))
        assertFalse(due(now, now - DAY + 1))
        assertTrue(due(now, now - DAY))
        assertTrue(due(now, now + 5000))
    }

    @Test fun findsLinks() {
        assertEquals(listOf("https://example.com"), links("https://example.com"))
        assertEquals(listOf("https://example.com/a?b=1#c"), links("Pozri (https://example.com/a?b=1#c)."))
        assertEquals(listOf("https://sk.wikipedia.org/wiki/A_(b)"), links("https://sk.wikipedia.org/wiki/A_(b)"))
        assertEquals(listOf("http://192.168.0.1:8080/"), links("HTTP://192.168.0.1:8080/"))
        assertEquals(listOf("http://[::1]:80/"), links("http://[::1]:80/"))
        assertEquals(listOf("https://a.sk", "https://b.sk", "https://c.sk"), links("https://a.sk https://a.sk\nhttps://b.sk, https://c.sk https://d.sk"))
    }

    @Test fun linksShowWhatOpens() {
        assertEquals(listOf("https://xn--ilina-tib.sk/%C5%BE"), links("https://\u017eilina.sk/\u017e"))
        assertEquals(listOf("https://xn--pple-43d.com"), links("https://\u0430pple.com"))
        assertEquals(listOf("https://a.sk/x"), links("https://a.sk/x\u202egpj.exe"))
    }

    @Test fun refusesLinks() {
        for (bad in listOf("javascript:alert(1)", "file:///sdcard/a", "intent://a#Intent;end", "ftp://a.sk", "wfs:1:a", "https://", "https:///a", "https://dobry.sk@zly.sk/",
            "https://dobry.sk\\@zly.sk/", "https://a.sk:port/", "https://..", "xhttps://a.sk", "https://a.sk/" + "a".repeat(2000)))
            assertEquals(bad, emptyList<String>(), links(bad))
    }

    @Test fun textLimit() {
        assertTrue(fits("a".repeat(TEXT_MAX)))
        assertFalse(fits("a".repeat(TEXT_MAX + 1)))
        assertFalse(fits("\u017e".repeat(TEXT_MAX / 2 + 1)))
    }

    @Test fun codes() {
        assertTrue(ourCode("wfs:1:192.168.0.2:2122:aa:bb"))
        for (bad in listOf("", "wfs:2:x", "WFS:1:x", " wfs:1:x", "https://a.sk/wfs:1:", "WIFI:S:doma;;")) assertFalse(ourCode(bad))
    }

    @Test fun nestedChoice() {
        assertEquals(listOf("a/b", "a/bc", "d.txt"), outermost(listOf("a/b", "a/b/c.jpg", "a/b/x/y.jpg", "a/bc", "d.txt")))
    }

    private fun whole(vararg b: Int) = unpacksWhole(ByteArray(b.size) { b[it].toByte() }.inputStream())
    private fun text(s: String) = s.map { it.code }.toIntArray()

    @Test fun picturesInMemory() {
        val app = intArrayOf(0xff, 0xd8, 0xff, 0xe1, 0, 4, 9, 9, 0xff, 0xff)
        assertTrue(whole(*app, 0xc2, 0, 11))
        assertFalse(whole(*app, 0xc0, 0, 11))
        assertFalse(whole(*app, 0xc4, 0, 2, 0xff, 0xda))
        val png = intArrayOf(0x89, 0x50, 0x4e, 0x47) + IntArray(24)
        assertTrue(whole(*png, 1))
        assertFalse(whole(*png, 0))
        val riff = text("RIFF") + IntArray(4) + text("WEBP")
        assertTrue(whole(*riff, *text("VP8L")))
        assertFalse(whole(*riff, *text("VP8 ")))
        val more = text("VP8X") + intArrayOf(10, 0, 0, 0) + IntArray(10)
        assertTrue(whole(*riff, *more, *text("ICCP"), 3, 0, 0, 0, 1, 2, 3, 0, *text("VP8L"), 1, 0, 0, 0))
        assertFalse(whole(*riff, *more, *text("VP8 "), 1, 0, 0, 0))
        assertFalse(whole(1, 2, 3))
        assertFalse(whole())
    }

    @Test fun pictureNames() {
        assertTrue(picture("a.b.JPG")); assertTrue(picture("x.heic"))
        assertFalse(picture("jpg")); assertFalse(picture("a.txt")); assertFalse(picture("a."))
    }
}