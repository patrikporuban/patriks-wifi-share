package app.wifishare.engine

import java.io.File
import java.io.IOException
import java.net.InetAddress
import java.nio.file.Files
import java.util.concurrent.CopyOnWriteArrayList
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EngineTest {
    private val home = Files.createTempDirectory("wfs").toFile()
    private val nodes = ArrayList<Node>()
    private val lo = InetAddress.getByName("127.0.0.1")

    private inner class Dev(name: String, id: Identity = newIdentity(), decide: Long = 60_000, all: Long = 0, one: Long = 0) {
        val events = CopyOnWriteArrayList<Event>()
        val dir = File(home, name).apply { mkdirs() }
        val store = MemoryStore()
        val node = Node(id, store, name, "android", pauseAll = all, pauseAddr = one, decide = decide) { events.add(it) }.also { nodes.add(it) }
        fun share(mode: Mode, sub: String = "Zdieľané") = Share(sub + mode, sub, mode, FileFs(File(dir, sub).apply { mkdirs() }))
        fun serve(vararg s: Share) = node.start(lo, 8, 0, s.toList())
        fun sees(o: Dev) { node.nearby = listOf(Nearby(o.node.fp.take(16), "x", "android", "127.0.0.1", o.node.port!!)) }
    }

    @After fun end() { nodes.forEach { it.close() }; home.deleteRecursively() }

    private fun await(what: String, f: () -> Boolean) {
        val end = System.nanoTime() + 60_000_000_000
        while (!f()) { if (System.nanoTime() > end) throw AssertionError("timeout: $what"); Thread.sleep(10) }
    }

    private fun pair(a: Dev, b: Dev) {
        a.sees(b)
        a.node.pair("127.0.0.1", b.node.port!!)
        await("compare") { a.node.pairView()?.stage == PairStage.COMPARE && b.node.pairView()?.stage == PairStage.COMPARE }
        assertEquals(a.node.pairView()!!.code, b.node.pairView()!!.code)
        assertTrue(Regex("\\d{3} \\d{3}").matches(a.node.pairView()!!.code!!))
        a.node.answer(true, a.node.pairView()?.code ?: ""); b.node.answer(true, b.node.pairView()?.code ?: "")
        await("paired") { a.node.isPaired(b.node.fp) && b.node.isPaired(a.node.fp) }
        await("closed") { a.node.pairView() == null && b.node.pairView() == null }
    }

    private fun Dev.finish(id: String): TransferView {
        await("transfer") { node.transfers().first { it.id == id }.state != TState.RUNNING }
        return node.transfers().first { it.id == id }
    }

    private fun code(f: () -> Unit): String = try { f(); "ok" } catch (e: FastError) { e.code }
    private fun file(f: File, size: Int, seed: Int = 1): File { f.parentFile.mkdirs(); f.writeBytes(ByteArray(size).also { java.util.Random(seed.toLong()).nextBytes(it) }); f.setLastModified(1_766_400_000_000); return f }

    @Test fun vectors() {
        val v = Json.obj(File(System.getProperty("vectors")).readBytes())
        fun b(k: String) = Crypto.unhex(v.text(k), 32)!!
        assertEquals(v.text("commit"), Crypto.hex(Crypto.commit(b("na"))))
        assertEquals(v.text("code"), Crypto.code(b("fpA"), b("fpB"), b("na"), b("nb")))
        val p = v.child("partial")!!
        assertEquals(p.text("name"), Crypto.partName(p.text("peer_fp")!!, p.text("target")!!, p.long("size")!!, p.long("mtime")!!))
    }

    @Test fun json() {
        val s = """{"a":[1,-2.5,true,null,"č\u0041\n\"\\"],"b":{}}"""
        assertEquals(Json.parse(s), Json.parse(Json.write(Json.parse(s))))
        for (bad in listOf("", "{", "{\"a\":1,}", "[1 2]", "01", "\"\u0001\"", "NaN", "{\"a\":1}x", "\"\\ud8\"", "[".repeat(99)))
            assertTrue(bad, try { Json.parse(bad); false } catch (e: JsonError) { true })
        assertTrue(try { Json.parse(byteArrayOf(34, -1, 34)); false } catch (e: JsonError) { true })
    }

    @Test fun paths() {
        for (p in listOf("/a", "a/", "a//b", "..", "a/../b", ".", "a\\b", "a\u0000", "a\nb", "x".repeat(256), "č".repeat(128), List(65) { "a" }.joinToString("/"),
            "a/.wfs-1.part", ".WFS-1.PART", "\ud800")) assertEquals(p, "badpath", code { Paths.parse(p, false) })
        for (p in listOf("a:b", "CON", "nul.txt", "COM1", "lpt¹.x", "CONIN$", "a.", "a ", "a?")) {
            assertEquals(p, "badpath", code { Paths.parse(p, true) })
            assertEquals(p, "ok", code { Paths.parse(p, false) })
        }
        assertEquals(listOf("Fotky", "čaj 1.jpg"), Paths.parse("Fotky/čaj 1.jpg", true))
        assertEquals("ab", Paths.cleanName("a\u0000\u202eb"))
    }

    @Test fun certificate() {
        val i = newIdentity()
        i.cert.verify(i.cert.publicKey)
        assertEquals(i.fp, Crypto.fp(Crypto.parseCert(i.cert.encoded)!!))
        assertFalse(i.cert.subjectX500Principal == newIdentity().cert.subjectX500Principal)
        assertNull(Crypto.parseCert(ByteArray(50)))
    }

    @Test fun pairBrowseTransfer() {
        val a = Dev("A"); val b = Dev("B")
        b.serve(b.share(Mode.FULL), b.share(Mode.READ, "Čítať"), b.share(Mode.UPLOAD, "Inbox"))
        pair(a, b)
        val fp = b.node.fp
        assertEquals(listOf("Zdieľané", "Čítať", "Inbox"), a.node.list(fp, "").map { it.name })
        assertEquals(Mode.UPLOAD, a.node.list(fp, "")[2].mode)

        // nahratie priečinka s prázdnym podpriečinkom, veľkým a nulovým súborom
        val src = File(a.dir, "Album")
        val big = file(File(src, "veľký.bin"), 5_000_000)
        file(File(src, "x/nula"), 0)
        repeat(300) { file(File(src, "x/m$it"), it, it) }
        File(src, "prázdny").mkdirs()
        fun up(dir: String) = a.finish(a.node.upload(fp, dir) { FsSource.tree(FileFs(a.dir), listOf("Album")) })
        var t = up("Inbox")
        assertEquals(TState.DONE, t.state); assertEquals(302, t.filesDone); assertTrue(t.errors.isEmpty()); assertEquals(t.bytes, t.bytesDone)
        val got = File(b.dir, "Inbox/Album")
        assertArrayEquals(big.readBytes(), File(got, "veľký.bin").readBytes())
        assertEquals(1_766_400_000_000, File(got, "veľký.bin").lastModified())
        assertTrue(File(got, "prázdny").isDirectory)
        assertEquals(302, up("Inbox").skipped)
        file(big, 5_000_001)
        t = up("Inbox")
        assertEquals(listOf("Album/veľký.bin" to "exists"), t.errors); assertEquals(5_000_000, File(got, "veľký.bin").length())
        up("Zdieľané"); file(big, 7); assertEquals(TState.DONE, up("Zdieľané").state)
        assertEquals(7, File(b.dir, "Zdieľané/Album/veľký.bin").length())

        // stiahnutie späť; iný obsah rovnakého mena sa neprepíše
        val dest = File(a.dir, "in")
        fun down(p: String) = a.finish(a.node.download(fp, listOf(p), FileFs(dest.apply { mkdirs() })))
        t = down("Inbox/Album")
        assertEquals(302, t.filesDone); assertTrue(t.errors.toString(), t.errors.isEmpty())
        assertArrayEquals(File(got, "veľký.bin").readBytes(), File(dest, "Album/veľký.bin").readBytes())
        assertTrue(File(dest, "Album/prázdny").isDirectory)
        assertEquals(302, down("Inbox/Album").skipped)
        file(File(got, "veľký.bin"), 9)
        down("Inbox/Album/veľký.bin"); down("Inbox/Album/veľký.bin")
        assertEquals(9, File(dest, "veľký.bin").length())
        down("Inbox/Album")
        assertEquals(9, File(dest, "Album/veľký (2).bin").length()); assertEquals(5_000_000, File(dest, "Album/veľký.bin").length())

        // režimy
        assertEquals("denied", code { a.node.mkdir(fp, "Čítať/n") })
        assertEquals("denied", code { a.node.delete(fp, "Inbox/Album") })
        assertEquals("denied", code { a.node.rename(fp, "Zdieľané/Album", "Inbox/Album2") })
        assertEquals("denied", code { a.node.delete(fp, "Zdieľané") })
        assertEquals("exists", code { a.node.mkdir(fp, "Inbox/Album") })
        assertEquals("notfound", code { a.node.list(fp, "Nie je") })
        assertEquals("badpath", code { a.node.list(fp, "Inbox/..") })
        a.node.rename(fp, "Zdieľané/Album", "Zdieľané/Nový")
        a.node.mkdir(fp, "Zdieľané/Album")
        assertEquals("exists", code { a.node.rename(fp, "Zdieľané/Album", "Zdieľané/Nový") })
        a.node.delete(fp, "Zdieľané/Nový")
        assertFalse(File(b.dir, "Zdieľané/Nový").exists())
        assertTrue(b.node.clients().any { it.fp == a.node.fp })
        assertTrue(home.walk().none { it.name.endsWith(".part") })
    }

    @Test fun resume() {
        val a = Dev("A"); val b = Dev("B")
        b.serve(b.share(Mode.FULL))
        pair(a, b)
        val f = file(File(b.dir, "Zdieľané/f.bin"), 3_000_000)
        val part = Crypto.partName(b.node.fp, "Zdieľané/f.bin", f.length(), 1_766_400_000)
        val dest = File(a.dir, "in").apply { mkdirs() }
        // zmenený prvý bajt prezradí, či sa naozaj pokračovalo
        val head = f.readBytes().copyOf(1_000_000).also { it[0] = (it[0] + 1).toByte() }
        File(dest, part).writeBytes(head)
        assertEquals(TState.DONE, a.finish(a.node.download(b.node.fp, listOf("Zdieľané/f.bin"), FileFs(dest))).state)
        assertArrayEquals(head + f.readBytes().drop(1_000_000), File(dest, "f.bin").readBytes())

        val up = file(File(a.dir, "u.bin"), 2_000_000, 5)
        val upPart = Crypto.partName(a.node.fp, "Zdieľané/u.bin", up.length(), 1_766_400_000)
        File(b.dir, "Zdieľané/$upPart").writeBytes(up.readBytes().copyOf(1_500_000))
        assertEquals(TState.DONE, a.finish(a.node.upload(b.node.fp, "Zdieľané") { FsSource.tree(FileFs(a.dir), listOf("u.bin")) }).state)
        assertArrayEquals(up.readBytes(), File(b.dir, "Zdieľané/u.bin").readBytes())
    }

    @Test fun rejectTimeoutBusy() {
        val b = Dev("B", decide = 700, all = 300, one = 900); val a = Dev("A", decide = 3000)          // lehota má vypršať u B
        b.serve()
        val port = b.node.port!!
        fun ended(d: Dev): String? { await("end") { d.node.pairView()?.let { it.stage == PairStage.FAILED } ?: true }; return d.node.pairView()?.error.also { d.node.dismiss() } }
        fun compare() { a.node.pair("127.0.0.1", port); await("compare") { a.node.pairView()?.stage == PairStage.COMPARE && b.node.pairView()?.stage == PairStage.COMPARE } }
        compare(); b.node.answer(false, b.node.pairView()?.code ?: "")
        assertEquals("rejected", ended(a)); assertNull(ended(b))
        a.node.pair("127.0.0.1", port); assertEquals("busy", ended(a))
        Thread.sleep(1000)
        compare(); a.node.answer(true, a.node.pairView()?.code ?: "")                              // B nerozhodne
        assertEquals("timeout", ended(b)); ended(a)
        assertTrue(a.node.paired().isEmpty() && b.node.paired().isEmpty())
        Thread.sleep(1000)
        pair(a, b)
    }

    @Test fun bothPairAtOnce() {
        val a = Dev("A"); val b = Dev("B")
        a.serve(); b.serve()
        val go = java.util.concurrent.CountDownLatch(1)
        Thread { go.await(); a.node.pair("127.0.0.1", b.node.port!!) }.start()
        Thread { go.await(); b.node.pair("127.0.0.1", a.node.port!!) }.start()
        go.countDown()
        await("compare") { a.node.pairView()?.stage == PairStage.COMPARE && b.node.pairView()?.stage == PairStage.COMPARE }
        assertEquals(a.node.pairView()!!.code, b.node.pairView()!!.code)
    }

    @Test fun trust() {
        val a = Dev("A"); val b = Dev("B"); val x = Dev("X")
        b.serve(b.share(Mode.FULL)); pair(a, b)
        // cudzie zariadenie, ktoré si B samo zapíše, sa nepripojí
        val stranger = Node(newIdentity(), MemoryStore(a.store.list), "Y", "android").also { nodes.add(it) }
        stranger.nearby = a.node.nearby
        assertEquals("unpaired", code { stranger.list(b.node.fp, "") })
        // iný odtlačok na známej adrese
        x.serve(x.share(Mode.FULL))
        a.node.nearby = listOf(Nearby(b.node.fp.take(16), "B", "", "127.0.0.1", x.node.port!!))
        a.node.offline()
        assertEquals("mismatch", code { a.node.list(b.node.fp, "") })
        a.sees(b)
        // anonymné spojenie nesmie nič okrem hello a pair
        val c = a.node.client.dial("127.0.0.1", b.node.port!!, null)
        assertFalse(a.node.client.hello(c).bool("paired")!!)
        assertEquals("unpaired", code { a.node.client.ask(c, mapOf("op" to "list", "path" to "")) })
        assertEquals("badrequest", code { a.node.client.ask(c, mapOf("op" to "pair", "cert" to "", "commit" to "")) })
        c.close()
        a.node.unpair(b.node.fp)
        await("unpaired") { b.node.paired().isEmpty() && a.node.paired().isEmpty() }
    }

    @Test fun firstRequestAndGarbage() {
        val a = Dev("A"); val b = Dev("B")
        b.serve(b.share(Mode.FULL)); pair(a, b)
        val c = a.node.client.dial("127.0.0.1", b.node.port!!, b.node.fp)
        assertEquals("badrequest", code { a.node.client.ask(c, mapOf("op" to "list", "path" to "")) })
        assertTrue(try { c.readJson(); false } catch (e: IOException) { true })
        val d = a.node.client.open(b.node.fp)
        d.sendData { buf, off, _ -> buf.fill(1, off, off + 10); 10 }
        assertTrue(try { d.readJson(); false } catch (e: IOException) { true })
    }

    @Test fun look() {
        val a = Dev("A"); val b = Dev("B")
        a.serve(); b.serve(b.share(Mode.READ)); pair(a, b); b.sees(a)
        a.node.changeLook(Look("dusk", "waves", false))
        await("pushed") { b.node.look.theme == "dusk" }
        assertEquals(a.node.look, b.node.look)
        Thread.sleep(50)
        b.node.changeLook(Look("forest"))
        await("back") { a.node.look.theme == "forest" }
        b.node.shareLook = false
        b.node.changeLook(Look("graphite"))
        a.node.list(b.node.fp, ""); assertEquals("forest", a.node.look.theme)
        a.node.changeLook(Look("lagoon")); Thread.sleep(300); assertEquals("graphite", b.node.look.theme)
        assertNull(Look.parse(mapOf("theme" to "royal", "at" to 100_000L), Look(), 1000))
        assertEquals("royal", Look.parse(mapOf("theme" to "zzz", "at" to 5L), Look(), 1000)!!.theme)
    }

    /** Telefón medzi dvoma počítačmi: všetko naraz a oboma smermi, spätná adresa len z hello. */
    @Test fun threePeers() {
        val phone = Dev("Telefón"); val pc = Dev("Stolný"); val nb = Dev("Notebook")
        val all = listOf(phone, pc, nb)
        all.forEach { it.serve(it.share(Mode.FULL)) }
        for ((a, b) in listOf(phone to pc, nb to phone, pc to nb)) pair(a, b)
        all.forEach { it.node.nearby = emptyList() }
        for (a in all) for (b in all) if (a !== b) {
            assertEquals("127.0.0.1" to b.node.port, a.node.find(b.node.fp)!!.let { it.addr to it.port })
            assertEquals(listOf("Zdieľané"), a.node.list(b.node.fp, "").map { it.name })
        }
        // každý každému pošle a od každého stiahne: 12 prenosov naraz
        for ((i, a) in all.withIndex()) for ((j, b) in all.withIndex()) if (a !== b) {
            file(File(b.dir, "Zdieľané/od$j-pre$i.bin"), 12_000_000, 10 * i + j)
            file(File(a.dir, "von/od$i-do$j.bin"), 12_000_000, 100 + 10 * i + j)
        }
        val jobs = ArrayList<Triple<Dev, String, Pair<File, File>>>()
        for ((i, a) in all.withIndex()) for ((j, b) in all.withIndex()) if (a !== b) {
            val down = File(b.dir, "Zdieľané/od$j-pre$i.bin")
            val up = File(a.dir, "von/od$i-do$j.bin")
            val into = File(a.dir, "in").apply { mkdirs() }
            jobs += Triple(a, a.node.download(b.node.fp, listOf("Zdieľané/${down.name}"), FileFs(into)), down to File(into, down.name))
            jobs += Triple(a, a.node.upload(b.node.fp, "Zdieľané") { FsSource.tree(FileFs(up.parentFile), listOf(up.name)) }, up to File(b.dir, "Zdieľané/${up.name}"))
        }
        var most = 0
        while (jobs.any { (d, id) -> d.node.transfers().first { it.id == id }.state == TState.RUNNING }) {
            most = maxOf(most, phone.node.clients().filter { it.active }.map { it.fp }.distinct().size)
            Thread.sleep(2)
        }
        for ((d, id, files) in jobs) {
            val t = d.node.transfers().first { it.id == id }
            assertEquals(t.errors.toString(), TState.DONE, t.state)
            assertArrayEquals(files.first.readBytes(), files.second.readBytes())
        }
        assertEquals("telefón obsluhoval oba počítače naraz", 2, most)
        assertTrue(all.all { it.node.writing.isEmpty() })
    }

    @Test fun portFromHello() {
        for (v in listOf(0L, -1L, 65536L, "22", 2.5, true, null)) assertNull(portOf(mapOf("port" to v)))
        assertEquals(2122, portOf(mapOf("port" to 2122L)))
        val a = Dev("A"); val b = Dev("B")
        b.serve(b.share(Mode.READ)); pair(a, b)
        assertNull(b.node.find(a.node.fp)!!.addr)                       // A nezdieľa, niet kam volať
        a.serve(a.share(Mode.READ))
        await("port") { a.node.offline(); a.node.list(b.node.fp, ""); b.node.find(a.node.fp)!!.addr != null }
        assertEquals(1, b.node.list(a.node.fp, "").size)
        a.node.nearby = listOf(Nearby(b.node.fp.take(16), "B", "", "127.0.0.1", 9)); a.node.offline()      // zastaraný mDNS
        assertEquals(1, a.node.list(b.node.fp, "").size)
    }

    @Test fun cancelAndRetry() {
        val a = Dev("A"); val b = Dev("B")
        b.serve(b.share(Mode.READ)); pair(a, b)
        val f = file(File(b.dir, "Zdieľané/big.bin"), 60_000_000)
        val dest = File(a.dir, "in").apply { mkdirs() }
        val id = a.node.download(b.node.fp, listOf("Zdieľané/big.bin"), FileFs(dest))
        await("some") { a.node.transfers()[0].bytesDone > 1_000_000 }
        a.node.cancel(id)
        assertEquals(TState.CANCELLED, a.node.transfers()[0].state)
        await("part") { dest.listFiles()!!.any { it.length() > 0 } && a.node.writing.isEmpty() }
        a.node.retry(id)
        assertEquals(TState.DONE, a.finish(id).state)
        assertArrayEquals(f.readBytes(), File(dest, "big.bin").readBytes())
        assertEquals(1, dest.list()!!.size)
        assertNotNull(a.events.firstOrNull { it is Event.TransferDone })
    }
}
