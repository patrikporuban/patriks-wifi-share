package app.wifishare

import app.wifishare.engine.Json
import java.time.ZoneId
import org.junit.After
import org.junit.Before
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BackupLogicTest {
    @Before fun slovak() { lang = "sk" }           // test číta slovenské texty
    @After fun back() { lang = DEFAULT_LANG }

    private val zone = ZoneId.of("Europe/Bratislava")
    private val now = 1_798_000_000_000                             // december 2026

    @Test fun settingsSurviveAndStartOff() {
        val s = BackupSet(true, "ab", "Fotky", "Telefón", true, setOf(CAMERA, "Pictures/"), true, 5, "offline", 3)
        assertEquals(s, BackupSet.parse(Json.obj(Json.bytes(s.json()))))
        assertFalse(BackupSet.parse(null).on)                      // nastavenia zo staršej verzie
        for (k in listOf("fp", "share", "phone", "albums")) assertFalse(k, BackupSet.parse(s.json() - k).on)
        assertFalse(BackupSet.parse(mapOf("on" to "true", "fp" to 5L, "albums" to "x", "fails" to -9L)).on)
    }

    @Test fun cameraIsFirst() {
        val found = listOf(Album("Pictures/Screenshots/", 50, 0), Album("Movies/", 0, 9), Album(CAMERA, 10, 2), Album("Pictures/WhatsApp/", 70, 1))
        assertEquals(listOf(CAMERA, "Pictures/WhatsApp/", "Pictures/Screenshots/"), albums(found, false).map { it.path })
        assertEquals(listOf(CAMERA, "Pictures/WhatsApp/", "Pictures/Screenshots/", "Movies/"), albums(found, true).map { it.path })
        assertEquals(listOf(Album(CAMERA, 0, 0)), albums(emptyList(), false))
        assertEquals(listOf(CAMERA, "Stary/"), albums(emptyList(), false, setOf("Stary/")).map { it.path })
    }

    /** Ten istý priečinok zapísaný dvoma spôsobmi je v zozname raz a zálohuje sa celý. */
    @Test fun oneFolderTwoSpellings() {
        val found = listOf(Album("android/media/WhatsApp Images/", 1, 0), Album("Android/media/WhatsApp Images/", 175, 2), Album("dcim/camera/", 3, 0), Album(CAMERA, 10, 0))
        val list = albums(found, false)
        assertEquals(listOf(Album(CAMERA, 13, 0), Album("Android/media/WhatsApp Images/", 176, 2)), list)
        assertEquals("WhatsApp Images", albumName(list[1].path, list))
        assertEquals("android/media/WhatsApp Images/", albums(found, false, setOf("android/media/WhatsApp Images/"))[1].path)   // vybraný zápis ostáva
        assertEquals(setOf("Android/media/WhatsApp Images/", "android/media/WhatsApp Images/"), spellings(setOf("Android/media/WhatsApp Images/"), found))
        assertEquals(setOf("Stary/"), spellings(setOf("Stary/"), found))
    }

    @Test fun computerIsBack() {
        for (r in HELD + listOf("", "user", "some", "system", "charging", "nospace", "mismatch")) assertFalse(r, back(r, 1, DAY))
        assertFalse(back("offline", 1, 9_999)); assertTrue(back("offline", 1, 10_000)); assertTrue(back("closed", 0, 10_000))
        assertFalse(back("offline", 2, 59_000)); assertTrue(back("offline", 2, 60_000))
        assertFalse(back("offline", 40, 15 * 60_000L)); assertTrue(back("offline", 40, 16 * 60_000L))
    }

    @Test fun albumNames() {
        val all = listOf(Album(CAMERA, 1, 0), Album("Pictures/Viber/", 1, 0), Album("DCIM/viber/", 1, 0), Album("Pictures/X/", 1, 0), Album("/", 1, 0))
        assertEquals(listOf("Fotoaparát", "Pictures / Viber", "DCIM / viber", "X", "Úložisko telefónu"), all.map { albumName(it.path, all) })
    }

    @Test fun monthsOfPictures() {
        val mid = 1_766_400_000_000                                 // 22. 12. 2025
        assertEquals(listOf("2025-12"), months(mid, mid / 1000, now, zone))
        // čas odfotenia má prednosť, mesiac súboru sa len prezrie
        assertEquals(listOf("2025-12", "2026-06"), months(mid, 1_781_500_000, now, zone))
        assertEquals("2026-06", months(0, 1_781_500_000, now, zone)[0])
        assertEquals("2026-06", months(now * 5, 1_781_500_000, now, zone)[0])        // nezmyselný čas odfotenia
        // Silvester: 31. 12. 2025 23:30 UTC je u nás už január
        val eve = 1_767_223_800_000
        assertEquals("2026-01", months(eve, eve / 1000, now, zone)[0]); assertTrue("2025-12" in months(eve, eve / 1000, now, zone))
        // kdekoľvek na svete sa uložila, nájde sa
        for (z in listOf("Pacific/Kiritimati", "Etc/GMT+12", "Asia/Tokyo")) assertTrue(months(eve, eve / 1000, now, ZoneId.of(z))[0] in months(eve, eve / 1000, now, zone))
        assertEquals("1970-01", months(0, 0, now, zone)[0]); assertEquals("1970-01", months(-5, -99, now, zone)[0])
        assertTrue(months(0, Long.MAX_VALUE / 2000, now, zone).all { Regex("\\d{4}-\\d{2}").matches(it) })
    }

    @Test fun smallBatches() {
        assertEquals(emptyList<List<Long>>(), batches(emptyList<Long>(), 3, 10) { it })
        assertEquals(listOf(listOf(1L, 1L, 1L), listOf(1L)), batches(listOf(1L, 1L, 1L, 1L), 3, 10) { it })
        assertEquals(listOf(listOf(4L, 4L), listOf(99L), listOf(4L)), batches(listOf(4L, 4L, 99L, 4L), 3, 10) { it })
    }

    @Test fun listOfDone() {
        val a = DoneList("k", null)
        repeat(20_000) { a.add(it.toLong(), it * 1000L, 1_766_400_000L + it) }
        val b = a.bytes()
        val c = DoneList("k", b)
        assertEquals(20_000, c.size); assertTrue(c.has(7, 7000, 1_766_400_007))
        assertFalse(c.has(7, 7001, 1_766_400_007)); assertFalse(c.has(7, 7000, 1_766_400_008)); assertFalse(c.has(20_000, 0, 0))
        // iný počítač, priečinok alebo knižnica
        assertEquals(0, DoneList("iné", b).size)
    }

    @Test fun damagedListIsEmpty() {
        val b = DoneList("k", null).apply { repeat(50) { add(it.toLong(), 5, 6) } }.bytes()
        for (cut in b.indices step 7) assertEquals(0, DoneList("k", b.copyOf(cut)).size)
        for (i in b.indices step 5) assertEquals("$i", 0, DoneList("k", b.copyOf().also { it[i] = (it[i] + 1).toByte() }).size)
        assertEquals(0, DoneList("k", ByteArray(500)).size)
        assertEquals(1, DoneList("k", ByteArray(3)).apply { add(1, 2, 3) }.size)
    }

    @Test fun whenToContinue() {
        for (r in HELD) assertNull(r, again(r, 0, false))
        assertEquals(DAY, again("", 0, false)); assertEquals(60_000L, again("", 0, true))
        val waits = (0..40).map { again("offline", it, false)!! }
        assertEquals(15 * 60_000L, waits[0]); assertEquals(waits.sorted(), waits); assertEquals(120 * 60_000L, waits.last())
        for (r in HELD + listOf("offline", "nospace", "closed", "unpaired", "some", "user", "system", "x")) assertNotNull(r, backupWhy(r))
        assertNull(backupWhy(""))
    }
}
