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

    private inner class Dev(name: String, id: Identity = newIdentity(), decide: Long = 60_000, all: Long = 0, one: Long = 0,
                            thumbs: ((Fs, List<String>, Int) -> ByteArray?)? = null) {
        val events = CopyOnWriteArrayList<Event>()
        val dir = File(home, name).apply { mkdirs() }
        val store = MemoryStore()
        val node = Node(id, store, name, "android", pauseAll = all, pauseAddr = one, decide = decide, thumbs = thumbs, lan = { lo to 8 }) { events.add(it) }.also { nodes.add(it) }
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
        assertEquals(v.child("qr")!!.text("proof"), Crypto.hex(Crypto.proof(Crypto.unhex(v.child("qr")!!.text("secret"), 16)!!, b("fpA"), b("fpB"))))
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

    /* ---------- voliteľné schopnosti (časť 11) ---------- */

    /** Druhá strana s vlastnými odpoveďami: staré, pokazené a zlomyseľné zariadenia. [seen] sú prijaté požiadavky. */
    private inner class Fake(val hello: Obj = mapOf("can" to listOf("note", "thumb", "find", "qr")), val id: Identity = newIdentity(), val answer: (Obj, Conn) -> Unit) : AutoCloseable {
        val seen = CopyOnWriteArrayList<Obj>()
        @Volatile var conns = 0
        private val dog = Watchdog()
        private val socket = java.net.ServerSocket(0, 9, lo)
        val port get() = socket.localPort
        init {
            Thread {
                while (true) {
                    val s = try { socket.accept() } catch (_: IOException) { break }
                    conns++
                    Thread {
                        val c = Conn(s, dog)
                        try {
                            c.handshake(Tls(id).server { true }, false)
                            while (true) {
                                val o = c.readJson().also(seen::add)
                                if (o.text("op") == "hello") c.send(mapOf("v" to 1, "name" to "Fake", "kind" to "windows", "paired" to (c.peer != null)) + hello) else answer(o, c)
                            }
                        } catch (_: IOException) {} finally { c.close() }
                    }.apply { isDaemon = true; start() }
                }
            }.apply { isDaemon = true; start() }
        }
        fun knownTo(a: Dev) = a.node.remember(Paired(id.fp, "", "Fake", "windows", 0, "127.0.0.1", port))
        fun ops() = seen.map { it.text("op") }
        override fun close() { socket.close(); dog.stop() }
    }

    private val jpeg = byteArrayOf(-1, 0xd8.toByte(), -1, 0xe0.toByte()) + ByteArray(5000) { it.toByte() }
    private fun Dev.raw(b: Dev, req: Obj): String { val c = node.client.open(b.node.fp); try { return code { node.client.ask(c, req) } } finally { c.close() } }
    private fun Dev.failed(): String? { await("failed") { node.pairView()?.stage == PairStage.FAILED }; return node.pairView()!!.error.also { node.dismiss() } }

    @Test fun extras() {
        assertEquals(setOf("note", "qr"), Extras.can(mapOf("can" to listOf("note", 5L, "teleport", null, "qr"))))
        for (bad in listOf(null, "note", 1L, mapOf("note" to true))) assertTrue(Extras.can(mapOf("can" to bad)).isEmpty())
        assertEquals("a\tb\nc", Extras.note("a\tb\r\n\u0000\u007f\u0085c"))
        for (bad in listOf(null, "", "\u0000\r", "x".repeat(65_537), "č".repeat(32_769), "\ud800")) assertNull(Extras.note(bad))
        assertEquals(65_536, Extras.note("č".repeat(32_768))!!.toByteArray().size)
        assertEquals("prilis zltucky kon", Extras.fold("PRÍLIŠ Žltučký kôň"))
        assertEquals(Extras.fold("c\u030cAJ"), Extras.fold("ČAJ"))
        assertEquals(Extras.fold("STRASSE"), Extras.fold("Straße")); assertEquals(Extras.fold("ΟΔΟΣ"), Extras.fold("οδος"))
        assertNull(Extras.wanted("")); assertNull(Extras.wanted(null)); assertNull(Extras.wanted("a".repeat(101)))
        assertNotNull(Extras.wanted("\ud83d\ude00".repeat(100)))
        fun net(a: String, p: Int, b: String) = sameNet(InetAddress.getByName(a), p, InetAddress.getByName(b))
        assertTrue(net("192.168.0.5", 24, "192.168.0.250")); assertFalse(net("192.168.0.5", 24, "192.168.1.5"))
        assertTrue(net("10.0.3.1", 22, "10.0.0.9")); assertFalse(net("10.0.3.1", 22, "10.0.4.1")); assertFalse(net("192.168.0.5", 24, "127.0.0.1"))
    }

    @Test fun qrText() {
        val fp = "ab".repeat(32); val key = "0f".repeat(16)
        val q = QrCode.parse("wfs:1:192.168.0.12:2122:$fp:$key")!!
        assertEquals("192.168.0.12", q.addr); assertEquals(2122, q.port); assertEquals(fp, q.fp); assertEquals(key, Crypto.hex(q.secret))
        for (bad in listOf("", "wfs", "https://example.com", "wfs:2:1.2.3.4:1:$fp:$key", "WFS:1:1.2.3.4:1:$fp:$key", "wfs:1:1.2.3.4:1:$fp:$key:", "wfs:1:1.2.3.4:1:$fp:$key\n",
            " wfs:1:1.2.3.4:1:$fp:$key", "wfs:1:1.2.3:1:$fp:$key", "wfs:1:1.2.3.4.5:1:$fp:$key", "wfs:1:1.2.3.256:1:$fp:$key", "wfs:1:1.2.3.04:1:$fp:$key", "wfs:1:1..3.44:1:$fp:$key",
            "wfs:1:1.2.3.9999:1:$fp:$key", "wfs:1:pc.local:1:$fp:$key", "wfs:1:::1:1:$fp:$key", "wfs:1:1.2.3.4:0:$fp:$key", "wfs:1:1.2.3.4:65536:$fp:$key", "wfs:1:1.2.3.4:-1:$fp:$key",
            "wfs:1:1.2.3.4:01:$fp:$key", "wfs:1:1.2.3.4:1:${fp.uppercase()}:$key", "wfs:1:1.2.3.4:1:${fp.drop(1)}:$key", "wfs:1:1.2.3.4:1:$fp:${key.drop(2)}", "wfs:1:1.2.3.4:1:$fp:${key}00",
            "wfs:1:1.2.3.4:1:$fp:${key.replace('0', 'g')}", "wfs:1:1.2.3.4:\u0661:$fp:$key")) assertNull(bad, QrCode.parse(bad))
    }

    @Test fun notes() {
        val a = Dev("A"); val b = Dev("B"); val x = Dev("X")
        b.serve(b.share(Mode.READ)); pair(a, b); pair(x, b)
        assertEquals(setOf("note", "find", "qr"), a.node.can(b.node.fp).ifEmpty { a.node.list(b.node.fp, ""); a.node.can(b.node.fp) })
        fun got() = b.events.filterIsInstance<Event.Note>()
        a.node.note(b.node.fp, "https://example.com/č\r\n\u0007x")
        await("note") { got().size == 1 }
        got()[0].let { assertEquals("https://example.com/č\nx", it.text); assertEquals(a.node.fp, it.fp); assertEquals("A", it.name) }
        assertEquals(setOf("note", "find", "qr"), b.node.can(a.node.fp))                       // aj server vie, čo vie klient
        for (bad in listOf("", "\u0001", "x".repeat(65_537))) {
            assertEquals("badrequest", code { a.node.note(b.node.fp, bad) })
            assertEquals("badrequest", a.raw(b, mapOf("op" to "note", "text" to bad)))
        }
        assertEquals("badrequest", a.raw(b, mapOf("op" to "note"))); assertEquals("badrequest", a.raw(b, mapOf("op" to "note", "text" to 5)))
        a.node.note(b.node.fp, "x".repeat(65_536))
        repeat(18) { a.node.note(b.node.fp, "$it") }
        assertEquals("busy", code { a.node.note(b.node.fp, "21") })
        assertEquals("busy", a.raw(b, mapOf("op" to "note", "text" to "iné spojenie")))
        x.node.note(b.node.fp, "iné zariadenie")
        await("notes") { got().size == 21 }
        assertEquals(1, a.node.list(b.node.fp, "").size)                                       // spojenie ostáva použiteľné
        // server sa medzitým reštartoval: správa ide novým spojením a neskončí chybou
        b.serve(b.share(Mode.READ)); a.sees(b); Thread.sleep(100)
        a.node.note(b.node.fp, "po reštarte")
        await("restart") { got().last().text == "po reštarte" }
    }

    @Test fun thumbs() {
        val calls = CopyOnWriteArrayList<String>()
        val hold = java.util.concurrent.CountDownLatch(1); val inside = java.util.concurrent.CountDownLatch(2)
        val a = Dev("A")
        val b = Dev("B", thumbs = { fs, p, max ->
            calls.add("${p.joinToString("/")} $max")
            when (p.last()) {
                "a.jpg" -> { fs.open(p).close(); jpeg }
                "text" -> null
                "big" -> jpeg + ByteArray(262_144)
                "most" -> jpeg.copyOf(262_144)
                "png" -> ByteArray(50)
                "bad" -> throw IllegalStateException()
                "oom" -> throw OutOfMemoryError()
                else -> { inside.countDown(); hold.await(); jpeg }
            }
        })
        val s = b.share(Mode.UPLOAD)
        val huge = object : Fs by s.fs { override fun stat(path: List<String>) = s.fs.stat(path)?.let { if (it.name == "huge") Entry(it.name, false, 100_000_001, 0) else it } }
        b.serve(Share(s.id, s.name, s.mode, huge)); pair(a, b)
        for (n in listOf("a.jpg", "text", "big", "most", "png", "bad", "oom", "huge", "x1")) file(File(b.dir, "Zdieľané/d/$n"), 10)
        val fp = b.node.fp
        assertArrayEquals(jpeg, a.node.thumb(fp, "Zdieľané/d/a.jpg")); assertEquals(listOf("d/a.jpg 256"), calls)
        assertEquals(262_144, a.node.thumb(fp, "Zdieľané/d/most", 512).size)
        for (n in listOf("text", "big", "png", "bad", "oom", "huge", "nie je")) assertEquals(n, "notfound", code { a.node.thumb(fp, "Zdieľané/d/$n") })
        assertEquals("notfound", code { a.node.thumb(fp, "Zdieľané/d") }); assertEquals("notfound", code { a.node.thumb(fp, "Zdieľané") })
        assertEquals("notfound", code { a.node.thumb(fp, "Iné/a.jpg") }); assertEquals("notfound", code { a.node.thumb(fp, "") })
        assertEquals("badpath", code { a.node.thumb(fp, "Zdieľané/../a.jpg") }); assertEquals("badpath", code { a.node.thumb(fp, "Zdieľané/.wfs-1.part") })
        assertFalse(calls.any { "huge" in it || "nie je" in it })
        for (m in listOf(63, 513, -1)) {
            assertEquals("badrequest", code { a.node.thumb(fp, "Zdieľané/d/a.jpg", m) })
            assertEquals("badrequest", a.raw(b, mapOf("op" to "thumb", "path" to "Zdieľané/d/a.jpg", "max" to m)))
        }
        assertEquals("badrequest", a.raw(b, mapOf("op" to "thumb", "path" to "Zdieľané/d/a.jpg")))
        // dve naraz sa vyrábajú, tretia nie, a prehliadanie medzitým funguje
        val done = java.util.concurrent.CountDownLatch(2)
        repeat(2) { Thread { if (a.raw(b, mapOf("op" to "thumb", "path" to "Zdieľané/d/x1", "max" to 64)) == "ok") done.countDown() }.start() }
        inside.await()
        assertEquals("busy", code { a.node.thumb(fp, "Zdieľané/d/a.jpg") }); assertEquals(1, a.node.list(fp, "").size)
        hold.countDown(); done.await()
        await("free") { code { a.node.thumb(fp, "Zdieľané/d/a.jpg") } == "ok" }
        // klient neverí dĺžke ani obsahu
        var size = 262_145L
        Fake { _, c -> c.send("size" to size); if (size == 50L) { c.sendData { b, off, _ -> b.fill(7, off, off + 50); 50 }; c.send("done" to true) } }.use { f ->
            f.knownTo(a)
            for (n in listOf(262_145L, 0L, -1L, 50L)) { size = n; assertEquals("$n", "io", code { a.node.thumb(f.id.fp, "S/a.jpg") }) }
        }
    }

    @Test fun find() {
        val a = Dev("A"); val b = Dev("B"); val x = Dev("X")
        val listed = CopyOnWriteArrayList<String>()
        val slow = java.util.concurrent.atomic.AtomicLong()
        val s = b.share(Mode.READ)
        val fs = object : Fs by s.fs { override fun list(path: List<String>, links: Boolean): List<Entry> { listed.add(path.joinToString("/")); Thread.sleep(slow.get()); return s.fs.list(path, links) } }
        val shares = listOf(Share(s.id, s.name, s.mode, fs), b.share(Mode.FULL, "Tatry foto"))
        b.serve(*shares.toTypedArray()); pair(a, b); pair(x, b)
        val fp = b.node.fp
        val root = File(b.dir, "Zdieľané")
        file(File(root, "Výlety/Vysoké TATRY/ťatry 1.jpg"), 7); file(File(root, "Výlety/more.jpg"), 8); file(File(root, ".wfs-tatry.part"), 9)
        file(File(b.dir, "Tatry foto/c\u030caj.txt"), 3)
        fun names(p: String, t: String) = a.node.find(fp, p, t).also { assertFalse(it.cut) }.items.map { it.name }.sorted()
        assertEquals(listOf("Výlety/Vysoké TATRY", "Výlety/Vysoké TATRY/ťatry 1.jpg"), names("Zdieľané", "tatry"))
        assertEquals("každý priečinok raz", listOf("", "Výlety", "Výlety/Vysoké TATRY"), listed.toList())
        assertEquals(listOf("Tatry foto", "Zdieľané/Výlety/Vysoké TATRY", "Zdieľané/Výlety/Vysoké TATRY/ťatry 1.jpg"), names("", "TÁTRY"))
        a.node.find(fp, "", "tatry").items.let { l -> assertEquals(Mode.FULL, l.first { it.name == "Tatry foto" }.mode); assertEquals(7, l.first { !it.dir }.size); assertEquals(1_766_400_000, l.first { !it.dir }.mtime) }
        assertEquals(listOf("c\u030caj.txt"), names("Tatry foto", "ČAJ")); assertEquals(listOf("more.jpg"), names("Zdieľané/Výlety/more.jpg", "MORE"))
        assertEquals(emptyList<String>(), names("Zdieľané", "nič také")); assertEquals(emptyList<String>(), names("", "\u0301"))
        assertEquals("notfound", code { names("Zdieľané/nie", "a") }); assertEquals("badpath", code { names("Zdieľané/..", "a") }); assertEquals("notfound", code { names("Iné", "a") })
        for (bad in listOf("", "a".repeat(101))) { assertEquals("badrequest", code { names("", bad) }); assertEquals("badrequest", a.raw(b, mapOf("op" to "find", "path" to "", "text" to bad))) }

        a.node.client.open(fp).let { c -> assertFalse("cut" in a.node.client.ask(c, mapOf("op" to "find", "path" to "", "text" to "tatry"))); c.close() }

        // najviac 500 výsledkov
        repeat(620) { file(File(b.dir, "Tatry foto/veľa/kus $it"), 0) }
        a.node.find(fp, "Tatry foto", "KUS").let { assertEquals(500, it.items.size); assertTrue(it.cut) }

        // pomalé úložisko: skončí po čase s tým, čo má, a prehliadanie medzitým nečaká
        repeat(40) { File(root, "pomalé/d$it").mkdirs() }
        slow.set(100); b.node.findMs = 1500
        val t0 = nowMs()
        val r = java.util.concurrent.CompletableFuture.supplyAsync { a.node.find(fp, "Zdieľané", "d") }
        Thread.sleep(300)
        val t1 = nowMs(); a.node.list(fp, ""); assertTrue("prehliadanie čakalo", nowMs() - t1 < 1000)
        r.get().let { assertTrue(it.cut); assertTrue(it.items.isNotEmpty()) }
        assertTrue(nowMs() - t0 in 1400..4000)

        // nové hľadanie nahradí staré a server prestane prechádzať priečinky
        b.node.findMs = 60_000; slow.set(300)
        val was = listed.size
        val old = java.util.concurrent.CompletableFuture.supplyAsync { code { a.node.find(fp, "Zdieľané", "zzz") } }
        await("walking") { listed.size > was + 4 }
        assertEquals(emptyList<String>(), names("Tatry foto", "zzz"))
        assertEquals("cancelled", old.get())
        Thread.sleep(900); val n = listed.size; Thread.sleep(700); assertEquals("server hľadá ďalej", n, listed.size)

        // zrušené zdieľanie: nič z neho už neodíde
        val gone = java.util.concurrent.CompletableFuture.supplyAsync { code { a.node.find(fp, "Zdieľané", "d") } }
        await("walking") { listed.size > n + 4 }
        b.node.setShares(shares.drop(1))
        assertEquals("notfound", gone.get())
        assertEquals(1, x.node.find(fp, "", "foto").items.size)

        // klient neprijme viac, než dovoľuje protokol, ani cesty von
        var many = 501
        Fake { _, c -> c.send("items" to List(many) { mapOf("name" to if (it == 0) "../x" else "n$it", "dir" to true) } + mapOf("name" to "posledný", "dir" to true), "more" to false) }.use { f ->
            f.knownTo(a)
            a.node.find(f.id.fp, "", "n").let { assertEquals(500, it.items.size); assertTrue(it.cut) }
            many = 2
            assertEquals(listOf("n1", "posledný"), a.node.find(f.id.fp, "", "n").items.map { it.name })
        }
    }

    @Test fun anonymousAndOld() {
        val a = Dev("A"); val b = Dev("B", thumbs = { _, _, _ -> jpeg })
        b.serve(b.share(Mode.FULL)); pair(a, b)
        val c = a.node.client.dial("127.0.0.1", b.node.port!!, null)
        assertEquals(setOf("note", "thumb", "find", "qr"), Extras.can(a.node.client.hello(c)))
        for (q in listOf(mapOf("op" to "note", "text" to "x"), mapOf("op" to "thumb", "path" to "Zdieľané/a", "max" to 64), mapOf("op" to "find", "path" to "", "text" to "x")))
            assertEquals("unpaired", code { a.node.client.ask(c, q) })
        c.close()
        assertTrue(b.events.none { it is Event.Note })
        // starý klient bez can
        val d = a.node.client.dial("127.0.0.1", b.node.port!!, b.node.fp)
        a.node.client.ask(d, mapOf("op" to "hello", "v" to 1, "name" to "Starý", "kind" to "windows"))
        assertEquals(emptySet<String>(), b.node.can(a.node.fp)); assertEquals("ok", code { a.node.client.ask(d, mapOf("op" to "list", "path" to "")) })
        d.close()
        // starý server: prehliadanie ide, nové operácie sa ani neodošlú
        Fake(hello = emptyMap()) { _, x -> x.send("items" to emptyList<Any>(), "more" to false) }.use { f ->
            f.knownTo(a)
            assertEquals(0, a.node.list(f.id.fp, "").size)
            assertEquals("unsupported", code { a.node.note(f.id.fp, "x") })
            assertEquals("unsupported", code { a.node.thumb(f.id.fp, "S/a.jpg") })
            assertEquals("unsupported", code { a.node.find(f.id.fp, "", "x") })
            assertEquals(setOf("hello", "list", "look"), f.ops().toSet() + "look")
        }
        // zariadenie bez náhľadov ich neohlási a odmietne ako neznámu operáciu
        val e = Dev("E"); e.serve(e.share(Mode.FULL)); pair(a, e)
        assertEquals("unsupported", code { a.node.thumb(e.node.fp, "Zdieľané/a") })
        assertEquals("badrequest", a.raw(e, mapOf("op" to "thumb", "path" to "Zdieľané/a", "max" to 64)))
    }

    /** Ukazujúca strana je tu náhradná: kód platí raz, prvý dôkaz ho minie. */
    @Test fun qrClient() {
        val a = Dev("A")
        val secret = ByteArray(16) { 7 }
        var live = true
        fun shown(f: Fake) = "wfs:1:127.0.0.1:${f.port}:${f.id.fp}:${Crypto.hex(secret)}"
        lateinit var f: Fake
        f = Fake { o, c ->
            if (o.text("op") == "pair") {
                val cert = Crypto.parseCert(java.util.Base64.getDecoder().decode(o.text("cert")))!!
                val right = live && c.peer == null && o.text("proof") == Crypto.hex(Crypto.proof(secret, Crypto.sha256(cert.encoded), Crypto.unhex(f.id.fp, 32)!!))
                live = false
                if (right) c.send("ok" to true) else c.send("err" to "rejected")
            } else c.send("look" to emptyMap<String, Any>())
        }
        f.use {
            // cudzia sieť, zlý text a iný odtlačok: neodíde ani jeden rámec
            for (bad in listOf("nezmysel", shown(f) + "0")) { a.node.pairQr(bad); assertEquals("badcode", a.failed()) }
            a.node.pairQr(shown(f).replace("127.0.0.1", "192.0.2.1")); assertEquals("foreign", a.failed())
            assertEquals(0, f.conns)
            a.node.pairQr(shown(f).replace(f.id.fp, "ab".repeat(32))); assertEquals("mismatch", a.failed())
            assertEquals(1, f.conns); assertTrue(f.seen.isEmpty()); assertTrue(live)
            a.node.pairQr(shown(f).dropLast(1) + "8"); assertEquals("rejected", a.failed())                 // zlé tajomstvo kód minie
            a.node.pairQr(shown(f)); assertEquals("rejected", a.failed()); assertTrue(a.node.paired().isEmpty())
            live = true
            a.node.pairQr(shown(f))
            await("paired") { a.events.any { it is Event.PairedWith } }
            assertNull(a.node.pairView()); assertEquals("Fake", (a.events.first { it is Event.PairedWith } as Event.PairedWith).name)
            a.node.find(f.id.fp)!!.let { assertEquals("127.0.0.1", it.addr); assertEquals(f.port, it.port); assertEquals("windows", it.kind) }
            await("reconnect") { a.node.can(f.id.fp).isNotEmpty() }                                             // hneď sa pripojí s certifikátom
            a.node.pairQr(shown(f)); assertEquals("použitý kód", "rejected", a.failed())
        }
        Fake(hello = emptyMap()) { _, c -> c.send("ok" to true) }.use { a.node.pairQr(shown(it)); assertEquals("unsupported", a.failed()); assertEquals(listOf<String?>("hello"), it.ops()) }
        val gone = Fake { _, _ -> }.also { it.close() }
        a.node.pairQr(shown(gone)); assertEquals("offline", a.failed())
        a.node.pairQr("wfs:1:127.0.0.1:1:${a.node.fp}:${Crypto.hex(secret)}"); assertTrue(a.failed() in setOf("offline", "rejected"))
        val far = Node(newIdentity(), MemoryStore(), "Bez siete", "android").also { nodes.add(it) }
        far.pairQr(shown(gone)); assertEquals("foreign", far.pairView()!!.error)
    }

    /** Telefón kód neukazuje: každý dôkaz odmietne, nič neuloží a obrazovka ostane prázdna. */
    @Test fun qrServer() {
        val a = Dev("A"); val b = Dev("B", all = 1500, one = 1500)
        b.serve()
        val cert = java.util.Base64.getEncoder().encodeToString(a.node.identity.cert.encoded)
        val proof = Crypto.hex(Crypto.proof(ByteArray(16), Crypto.unhex(a.node.fp, 32)!!, Crypto.unhex(b.node.fp, 32)!!))
        fun ask(o: Obj): String { val c = a.node.client.dial("127.0.0.1", b.node.port!!, null); try { a.node.client.hello(c); return code { a.node.client.ask(c, mapOf("op" to "pair") + o) } } finally { c.close() } }
        assertEquals("rejected", ask(mapOf("cert" to cert, "proof" to proof))); assertEquals("rejected", ask(mapOf("cert" to cert, "proof" to proof)))
        for (bad in listOf("", "00", proof.uppercase().replace('0', 'G'), 5L)) assertEquals("rejected", ask(mapOf("cert" to cert, "proof" to bad)))
        assertEquals("badrequest", ask(mapOf("cert" to "AAAA", "proof" to proof)))
        assertEquals("rejected", ask(mapOf("cert" to java.util.Base64.getEncoder().encodeToString(b.node.identity.cert.encoded), "proof" to proof)))
        a.node.pairQr("wfs:1:127.0.0.1:${b.node.port}:${b.node.fp}:${"00".repeat(16)}"); assertEquals("rejected", a.failed())
        assertNull(b.node.pairView()); assertTrue(b.events.isEmpty()); assertTrue(a.node.paired().isEmpty() && b.node.paired().isEmpty())
        // po neúspešnom porovnaní čísel platí prestávka aj pre dôkaz
        a.node.pair("127.0.0.1", b.node.port!!)
        await("compare") { b.node.pairView()?.stage == PairStage.COMPARE && a.node.pairView()?.stage == PairStage.COMPARE }
        assertEquals("busy", ask(mapOf("cert" to cert, "proof" to proof)))
        b.node.answer(false, b.node.pairView()!!.code!!); assertEquals("rejected", a.failed())
        assertEquals("busy", ask(mapOf("cert" to cert, "proof" to proof)))
    }
}