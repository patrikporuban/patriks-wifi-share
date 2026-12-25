package app.wifishare.engine

import java.io.File
import java.io.IOException
import java.net.InetAddress
import java.nio.file.Files
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Záloha proti skutočnému Node cez TLS na 127.0.0.1. */
class BackupTest {
    private val home = Files.createTempDirectory("wfsb").toFile()
    private val lo = InetAddress.getByName("127.0.0.1")
    private val phoneId = newIdentity()
    private val pc = Node(newIdentity(), MemoryStore(), "PC", "windows") {}
    private var phone = newPhone(phoneId)
    private val disk = File(home, "pc").apply { mkdirs() }
    private val time = 1_766_400_000L
    private val month = "2026-12"

    private fun newPhone(id: Identity) = Node(id, MemoryStore(), "Telefón", "android", lan = { lo to 8 }) {}
    private fun know(p: Node) {
        pc.remember(Paired(p.fp, "", "Telefón", "android", 0))
        p.remember(Paired(pc.fp, "", "PC", "windows", 0, "127.0.0.1", pc.port!!))
    }
    private fun serve(mode: Mode, name: String = "Fotky") { pc.start(lo, 8, pc.port ?: 0, listOf(Share("f", name, mode, FileFs(disk)))); know(phone) }
    @After fun end() { phone.close(); pc.close(); home.deleteRecursively() }

    private fun bytes(n: Int, seed: Int = n) = ByteArray(n).also { java.util.Random(seed.toLong()).nextBytes(it) }
    private open class Mem(val b: ByteArray, override val mtime: Long) : Reader {
        var at = 0
        override val size = b.size.toLong()
        override fun seek(offset: Long) { at = offset.toInt() }
        override fun read(buf: ByteArray, off: Int, len: Int): Int { val n = minOf(len, b.size - at); if (n <= 0) return -1; b.copyInto(buf, off, at, at + n); at += n; return n }
        override fun close() {}
    }
    private fun item(name: String, b: ByteArray, mtime: Long = time, months: List<String> = listOf(month), open: (() -> Reader)? = null) =
        BackupItem(0, name, b.size.toLong(), mtime, months, open ?: { Mem(b, mtime) })

    private class Log : Backup.Watch {
        val sent = ArrayList<String>(); val there = ArrayList<String>(); val failed = ArrayList<String>()
        var onBytes: (Long) -> Unit = {}
        var total = 0L
        override fun saved(i: BackupItem, sent: Boolean) { (if (sent) this.sent else there).add(i.name) }
        override fun failed(i: BackupItem, code: String) { failed.add("${i.name} $code") }
        override fun progress(bytes: Long) { total += bytes; onBytes(total) }
    }
    private fun run(vararg i: BackupItem, share: String = "Fotky", log: Log = Log()): Log { phone.backup(pc.fp, share, "Telefón").use { it.send(i.toList(), log) }; return log }
    private fun code(f: () -> Unit) = try { f(); "ok" } catch (e: FastError) { e.code }
    private fun all() = disk.walk().filter { it.isFile }.map { it.relativeTo(disk).invariantSeparatorsPath }.sorted().toList()
    private fun at(n: String) = File(disk, "Telefón/$month/$n")

    @Test fun namesForWindows() {
        assertEquals("IMG_1.jpg", BackupNames.safe("IMG_1.jpg"))
        assertEquals("a_b_c_.jpg", BackupNames.safe("a:b?c*.jpg"))
        assertEquals("_CON.jpg", BackupNames.safe("CON.jpg"))
        assertEquals("_", BackupNames.safe("..."))
        assertEquals("_", BackupNames.safe(""))
        for (n in listOf("\u017e".repeat(300) + ".jpeg", "a." + "b".repeat(400), "x".repeat(170) + ".veľmi dlhá prípona súboru", "\ud83d\ude00".repeat(90) + ".jpg", "a. ", "nul", ".wfs-1.part", "a/b\\c", "COM1.x", " ", "a\u0001"))
            BackupNames.safe(n).let { s -> assertTrue("$n -> $s", Paths.okPart(s, true) && s.toByteArray().size <= 200 && Paths.okPart(BackupNames.numbered(s, 9999), true)) }
        assertTrue(BackupNames.safe("\u017e".repeat(300) + ".jpeg").endsWith(".jpeg"))
        assertEquals("a.tar (2).gz", BackupNames.numbered("a.tar.gz", 2)); assertEquals("a", BackupNames.numbered("a", 1)); assertEquals(".x (3)", BackupNames.numbered(".x", 3))
        assertTrue(BackupNames.same("img_1 (12).JPG", "IMG_1.jpg")); assertTrue(BackupNames.same("IMG_1.jpg", "IMG_1.jpg"))
        assertFalse(BackupNames.same("IMG_12.jpg", "IMG_1.jpg")); assertFalse(BackupNames.same("IMG_1 (x).jpg", "IMG_1.jpg")); assertFalse(BackupNames.same("IMG_1 (2).png", "IMG_1.jpg"))
        assertTrue(BackupNames.same("c\u030caj.jpg", "\u010daj.jpg"))
        val m = BackupNames.mark("IMG_1.jpg", 5, 6, "aa")
        assertTrue(BackupNames.unnamed(m, "IMG_1.jpg")); assertFalse(BackupNames.same(m, "IMG_1.jpg")); assertFalse(BackupNames.unnamed(m, "IMG_2.jpg"))
    }

    @Test fun addsOnlyOnceAndNeverReplaces() {
        for (mode in listOf(Mode.UPLOAD, Mode.FULL)) {
            disk.deleteRecursively(); disk.mkdirs()
            serve(mode)
            val a = bytes(700_000); val b = bytes(700_001); val c = bytes(700_000, 9)
            assertEquals(listOf("a.jpg", "b.jpg"), run(item("a.jpg", a), item("b.jpg", b)).sent)
            assertArrayEquals(a, at("a.jpg").readBytes()); assertEquals(time * 1000, at("a.jpg").lastModified())
            // to isté znova, aj po strate zoznamu a s inou veľkosťou písmen
            assertEquals(listOf("a.jpg", "B.JPG"), run(item("a.jpg", a), item("B.JPG", b)).there)
            // iný obsah s rovnakým menom, iný čas s rovnakou veľkosťou, dvakrát to isté naraz
            val log = run(item("a.jpg", b), item("a.jpg", c, time + 100), item("a.jpg", c, time + 100))
            assertEquals(2, log.sent.size); assertEquals(1, log.there.size)
            assertEquals(3, run(item("a.jpg", a), item("a.jpg", b), item("a.jpg", c, time + 100)).there.size)
            assertEquals("$mode", listOf("a (2).jpg", "a (3).jpg", "a.jpg", "b.jpg").map { "Telefón/$month/$it" }, all())
            assertArrayEquals(a, at("a.jpg").readBytes()); assertArrayEquals(b, at("a (2).jpg").readBytes()); assertArrayEquals(c, at("a (3).jpg").readBytes())
        }
    }

    @Test fun neighbourMonthCounts() {
        serve(Mode.UPLOAD)
        val a = bytes(1000)
        run(item("a.jpg", a, months = listOf("2026-11", "2026-12")))
        assertEquals(listOf("a.jpg"), run(item("a.jpg", a, months = listOf("2026-12", "2026-11"))).there)
        assertEquals(listOf("Telefón/2026-11/a.jpg"), all())
    }

    /** Medzi výpisom priečinka a uložením pribudne cudzí súbor rovnakého mena. */
    @Test fun strangerAppearsMeanwhile() {
        for (mode in listOf(Mode.UPLOAD, Mode.FULL)) {
            disk.deleteRecursively(); disk.mkdirs()
            serve(mode)
            val a = bytes(3_000_000); val other = bytes(50)
            val log = Log().apply { onBytes = { if (!at("a.jpg").exists()) { at("a.jpg").parentFile.mkdirs(); at("a.jpg").writeBytes(other) } } }
            run(item("a.jpg", a), log = log)
            assertArrayEquals("$mode", other, at("a.jpg").readBytes()); assertArrayEquals(a, at("a (2).jpg").readBytes())
            assertEquals(2, all().size); assertEquals(listOf("a.jpg"), log.sent + log.there); assertTrue(log.failed.isEmpty())   // v režime full ho dokončí až ďalšie kolo
        }
    }

    @Test fun continuesAfterInterruption() {
        for (mode in listOf(Mode.UPLOAD, Mode.FULL)) {
            disk.deleteRecursively(); disk.mkdirs()
            serve(mode)
            val small = List(5) { item("s$it.jpg", bytes(1000 + it)) }
            val big = bytes(8_000_000)
            val all = (small + item("v.mp4", big) + item("z.jpg", bytes(77))).toTypedArray()
            val first = Log()
            val b = phone.backup(pc.fp, "Fotky", "Telefón")
            first.onBytes = { if (it > 4_000_000) b.stop() }
            assertEquals("cancelled", code { b.send(all.toList(), first) }); b.close()
            assertTrue(first.sent.isEmpty())                       // počítač dávku ešte nepotvrdil, hotové súbory v nej však sú
            while (pc.writing.isNotEmpty()) Thread.sleep(10)
            val part = disk.walk().single { Paths.isPart(it.name) }
            assertTrue(part.length() in 1..7_999_999)
            // appka medzitým skončila, telefón má nový proces a nič si nepamätá
            phone.close(); phone = newPhone(phoneId); know(phone)
            val second = run(*all)
            assertEquals(7, second.sent.size + second.there.size); assertTrue(second.failed.isEmpty())
            assertTrue("pokračuje", second.total < 8_000_000)
            assertEquals("$mode", (List(5) { "s$it.jpg" } + "v.mp4" + "z.jpg").map { "Telefón/$month/$it" }, all())
            assertArrayEquals(big, at("v.mp4").readBytes())
        }
    }

    /** V režime full spadne spojenie medzi uložením a premenovaním. */
    @Test fun namesLeftoversLater() {
        serve(Mode.FULL)
        val a = bytes(5000)
        val left = at(BackupNames.mark("a.jpg", 5000, time, "iný telefón")).apply { parentFile.mkdirs(); writeBytes(a); setLastModified(time * 1000) }
        assertEquals(listOf("a.jpg"), run(item("a.jpg", a)).there)
        assertFalse(left.exists()); assertEquals(listOf("Telefón/$month/a.jpg"), all())
    }

    @Test fun changedSourceIsNotSaved() {
        serve(Mode.UPLOAD)
        val a = bytes(2_000_000)
        // zistí sa až pri poslednom kuse, ten už nesmie odísť
        val moving = item("m.jpg", a) { object : Mem(a, time) { override fun read(buf: ByteArray, off: Int, len: Int) = super.read(buf, off, len).also { if (at == a.size) throw IOException("changed") } } }
        val gone = item("g.jpg", bytes(10)) { throw FastError("notfound") }
        val log = run(item("ok1.jpg", bytes(11)), moving, gone, item("ok2.jpg", bytes(12)))
        assertEquals(setOf("m.jpg changed", "g.jpg changed"), log.failed.toSet())
        assertEquals(setOf("ok1.jpg", "ok2.jpg"), (log.sent + log.there).toSet())
        assertEquals(listOf("ok1.jpg", "ok2.jpg").map { "Telefón/$month/$it" }, all().filter { !Paths.isPart(it.substringAfterLast('/')) })
    }

    @Test fun saysWhyItCannot() {
        val a = item("a.jpg", bytes(10))
        serve(Mode.READ); assertEquals("readonly", code { run(a) })
        serve(Mode.FULL, "Iné"); assertEquals("folder", code { run(a) })
        assertTrue(all().isEmpty())
        serve(Mode.FULL); assertEquals("ok", code { run(a) })
        val b = phone.backup(pc.fp, "Fotky", "Telefón")
        b.send(listOf(a), Log())
        pc.setShares(listOf(Share("f", "Fotky", Mode.READ, FileFs(disk)))); assertEquals("readonly", code { b.send(listOf(item("b.jpg", bytes(5))), Log()) })
        pc.setShares(emptyList()); assertEquals("folder", code { b.send(listOf(a), Log()) })
        pc.stop(); code { b.send(listOf(a), Log()) }.let { assertTrue(it, it in setOf("closed", "offline")) }
        assertEquals("offline", code { b.send(listOf(a), Log()) })
        phone.forget(pc.fp); assertEquals("cancelled", code { b.send(listOf(a), Log()) })
    }

    /** Po vypnutí zdieľania sa už neobslúži ani spojenie, ktoré prišlo v tej istej chvíli. */
    @Test fun nothingIsServedAfterStop() {
        val ends = ArrayList<String>()
        repeat(40) {
            serve(Mode.FULL)
            pc.stop()
            ends.add(code { phone.list(pc.fp, "") })
        }
        assertEquals(setOf("offline"), ends.toSet())
    }

    @Test fun otherDeviceAndOtherNetwork() {
        serve(Mode.FULL)
        val a = item("a.jpg", bytes(10))
        // na známej adrese odpovedá niekto iný
        phone.remember(Paired("0".repeat(64), "", "PC", "windows", 0, "127.0.0.1", pc.port!!))
        assertEquals("mismatch", code { phone.backup("0".repeat(64), "Fotky", "Telefón").use { it.send(listOf(a), Log()) } })
        phone.remember(Paired(pc.fp, "", "PC", "windows", 0, "192.0.2.1", 2122))
        assertEquals("offline", code { run(a) })
        assertTrue(all().isEmpty())
    }

    @Test fun noSpaceStops() {
        val fs = object : Fs by FileFs(disk) { override fun free() = 1_000_000L }
        pc.start(lo, 8, 0, listOf(Share("f", "Fotky", Mode.UPLOAD, fs))); know(phone)
        val log = Log()
        assertEquals("nospace", code { run(item("a.jpg", bytes(10)), item("b.jpg", bytes(2_000_000)), item("c.jpg", bytes(20)), log = log) })
        assertEquals(listOf("a.jpg", "c.jpg"), log.sent)
        assertNull(disk.walk().firstOrNull { it.name == "b.jpg" })
    }

    @Test fun sharingMayChangeMeanwhile() {
        serve(Mode.UPLOAD)
        val a = bytes(6_000_000)
        val log = Log()
        var on = false
        log.onBytes = { if (!on && it > 1_000_000) { on = true; phone.start(lo, 8, 0, emptyList()) } else if (on && it > 3_000_000 && phone.port != null) phone.stop() }
        run(item("a.jpg", a), log = log)
        assertNull(phone.port); assertTrue(on)
        assertArrayEquals(a, at("a.jpg").readBytes()); assertTrue(phone.transfers().isEmpty())
    }
}
