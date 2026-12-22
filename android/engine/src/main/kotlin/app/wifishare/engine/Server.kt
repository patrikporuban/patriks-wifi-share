package app.wifishare.engine

import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap

/** Obsluha prichádzajúcich spojení (časti 4 až 8). */
class Server(private val node: Node, private val ip: InetAddress, private val prefix: Int) {
    private class Peer(val c: Conn) {
        @Volatile var fp: String? = null
        @Volatile var ready = false
        @Volatile var share: String? = null
        @Volatile var file: String? = null
        @Volatile var up = false
        @Volatile var done = 0L
        @Volatile var total = 0L
        @Volatile var active = false
        @Volatile var sent = 0L
        @Volatile var got = 0L
    }
    private class Meter(var at: Long, var bytes: Long, var rate: Long = 0)
    private val meters = HashMap<String, Meter>()

    private val socket = ServerSocket()
    private val peers = ConcurrentHashMap.newKeySet<Peer>()
    private val ctx = node.tls.server { node.isPaired(it) }
    @Volatile private var alive = true
    val port: Int get() = socket.localPort

    fun start(port: Int) {
        socket.reuseAddress = !Paths.windows
        socket.bind(InetSocketAddress(ip, port), 32)
        Thread(::accept, "wfs-accept").apply { isDaemon = true; start() }
    }

    fun stop() {
        alive = false
        try { socket.close() } catch (_: IOException) {}
        peers.forEach { it.c.kill() }
    }

    fun drop(fp: String) { peers.forEach { if (it.fp == fp) it.c.kill() } }

    fun clients(): List<Client> = peers.filter { it.fp != null }.groupBy { it.fp!! }.flatMap { (fp, all) ->
        val who = node.find(fp) ?: return@flatMap emptyList()
        all.filter { it.active }.distinctBy { it.up }.ifEmpty { listOf(all.firstOrNull { it.file != null } ?: all[0]) }.map { p ->
            val percent = if (p.active && p.total > 0) (p.done * 100 / p.total).toInt().coerceIn(0, 100) else null
            Client(fp, who.name, who.kind, p.share, p.file, p.up, percent, p.active, rate("$fp ${p.up}", all.sumOf { if (p.up) it.got else it.sent }))
        }
    }

    /** Rýchlosť všetkých spojení zariadenia jedným smerom, meraná aspoň po pol sekunde. */
    private fun rate(key: String, bytes: Long): Long = synchronized(meters) {
        val now = System.nanoTime()
        val m = meters.getOrPut(key) { Meter(now, bytes) }
        val sec = (now - m.at) / 1e9
        if (sec >= .5) { m.rate = ((bytes - m.bytes).coerceAtLeast(0) / sec).toLong(); m.at = now; m.bytes = bytes }
        m.rate
    }

    private fun allowed(a: InetAddress): Boolean {
        if (ip.isLoopbackAddress) return a.isLoopbackAddress
        val x = a.address
        val y = ip.address
        if (x.size != y.size) return false
        return (0 until prefix).all { x[it / 8].toInt() shr (7 - it % 8) and 1 == y[it / 8].toInt() shr (7 - it % 8) and 1 }
    }

    private fun accept() {
        while (alive) {
            val s = try { socket.accept() } catch (_: IOException) { if (alive) { Thread.sleep(50); continue } else return }
            val c = Conn(s, node.dog)
            val here = c.addr
            if (!allowed(s.inetAddress) || peers.size >= 32 || peers.count { it.c.addr == here } >= 8) { shut(s); continue }
            val p = Peer(c)
            peers.add(p)
            node.run {
                try { serve(p) } catch (_: IOException) {} catch (_: RuntimeException) {}
                finally { c.close(); peers.remove(p) }
            }
        }
    }

    private fun shut(s: Socket) { try { s.close() } catch (_: IOException) {} }

    private fun serve(p: Peer) {
        val c = p.c
        val born = nowMs()
        c.handshake(ctx, false)
        val fp = c.peer?.let(Crypto::fp)
        p.fp = fp
        // Aj obnovená relácia sa overí znova, dôvera mohla medzitým zaniknúť.
        if (fp != null && !node.isPaired(fp)) return
        if (fp == null) {
            c.idle = 30_000
            c.lifeEnd = born + 90_000
            c.touch()
        }
        synchronized(this) {
            if (fp == null && peers.count { it.fp == null && it.ready } >= 4) return
            p.ready = true
        }
        var name = ""
        var kind = ""
        var port: Int? = null
        var greeted = false
        while (true) {
            val req = c.readJson()
            val op = req.text("op")
            if (!greeted && op != "hello") { c.send("err" to "badrequest"); return }
            if (op == "hello") {
                if (req.long("v") != 1L) { c.send("err" to "badrequest"); return }
                name = Paths.cleanName(req.text("name"))
                kind = kindOf(req.text("kind"))
                port = portOf(req)
                val o = linkedMapOf<String, Any?>("v" to 1, "name" to node.name, "kind" to node.kind, "paired" to (fp != null), "port" to this.port)
                if (fp != null) {
                    if (node.shareLook) o["look"] = node.look.json()
                    if (!greeted && peers.none { it !== p && it.fp == fp }) node.emit(Event.Activity("login", name, null))
                    node.met(fp, req, c.addr)
                }
                greeted = true
                c.send(o)
                continue
            }
            if (fp == null) {
                if (op == "pair") { if (node.pairing.serve(c, name, kind, port, req)) return } else c.send("err" to "unpaired")
                continue
            }
            try {
                when (op) {
                    "list" -> list(c, req)
                    "tree" -> tree(c, req)
                    "get" -> get(p, req, name)
                    "put" -> put(p, fp, req, name)
                    "mkdir" -> {
                        val (sh, path) = place(req.text("path"), Mode.UPLOAD)
                        if (path.isEmpty()) throw FastError("exists")
                        io { sh.fs.mkdir(path) }
                        c.send("ok" to true)
                    }
                    "delete" -> {
                        val (sh, path) = place(req.text("path"), Mode.FULL)
                        if (path.isEmpty()) throw FastError("denied")
                        c.touch(600_000)
                        io { sh.fs.delete(path) }
                        c.send("ok" to true)
                    }
                    "rename" -> {
                        val (sh, path) = place(req.text("path"), Mode.FULL)
                        val (to, target) = place(req.text("to"), Mode.FULL)
                        if (path.isEmpty() || target.isEmpty()) throw FastError("denied")
                        c.touch(600_000)
                        io { if (sh.id == to.id) sh.fs.rename(path, target) else moveAcross(sh.fs, path, to.fs, target) }
                        c.send("ok" to true)
                    }
                    "look" -> c.send("look" to node.offerLook(req.child("look")))
                    "unpair" -> {
                        c.send("ok" to true)
                        c.close()
                        node.forget(fp)
                        return
                    }
                    else -> c.send("err" to "badrequest")
                }
            } catch (e: FastError) { c.send("err" to e.code) }
        }
    }


    /** Chyby disku sa hlásia kódom, chyby siete zavrú spojenie. */
    private inline fun <T> io(f: () -> T): T =
        try { f() } catch (e: IOException) { throw FastError("io") } catch (e: SecurityException) { throw FastError("io") }

    private fun place(path: String?, need: Mode): Pair<Share, List<String>> {
        val parts = Paths.parse(path ?: throw FastError("badrequest"))
        if (parts.isEmpty()) throw FastError("denied")
        val sh = node.shares.firstOrNull { it.name == parts[0] } ?: throw FastError("notfound")
        if (sh.mode < need) throw FastError("denied")
        return sh to parts.drop(1)
    }

    /** Skladá odpoveď po najviac 500 položkách a 1 MiB. */
    private class Pages(val c: Conn) {
        private val items = ArrayList<Obj>()
        private var bytes = 0
        fun add(e: Entry, name: String = e.name, mode: Mode? = null) {
            val size = name.length * 4 + 120
            if (items.size == 500 || bytes + size > 900_000) { c.send("items" to items, "more" to true); items.clear(); bytes = 0 }
            bytes += size
            items.add(when {
                mode != null -> mapOf("name" to name, "dir" to true, "mode" to mode.id)
                e.dir -> mapOf("name" to name, "dir" to true, "mtime" to e.mtime)
                else -> mapOf("name" to name, "dir" to false, "size" to e.size, "mtime" to e.mtime)
            })
        }
        fun end() = c.send("items" to items, "more" to false)
    }

    private fun list(c: Conn, req: Obj) {
        val pages = Pages(c)
        if (req.text("path") == "") node.shares.forEach { pages.add(Entry(it.name, true, 0, 0), mode = it.mode) }
        else {
            val (sh, path) = place(req.text("path"), Mode.READ)
            io { sh.fs.list(path) }.forEach { if (Paths.okPart(it.name)) pages.add(it) }
        }
        pages.end()
    }

    private fun tree(c: Conn, req: Obj) {
        val pages = Pages(c)
        fun walk(fs: Fs, path: List<String>, prefix: String, first: List<Entry>) {
            for (e in first) {
                if (!Paths.okPart(e.name) || path.size >= 62) continue
                pages.add(e, prefix + e.name)
                if (!e.dir) continue
                val sub = path + e.name
                val inner = try { fs.list(sub, links = false) } catch (_: IOException) { continue } catch (_: FastError) { continue }
                walk(fs, sub, prefix + e.name + "/", inner)
            }
        }
        if (req.text("path") == "") for (sh in node.shares) {
            pages.add(Entry(sh.name, true, 0, 0), mode = sh.mode)
            walk(sh.fs, emptyList(), sh.name + "/", try { sh.fs.list(emptyList(), false) } catch (_: IOException) { continue } catch (_: FastError) { continue })
        } else {
            val (sh, path) = place(req.text("path"), Mode.READ)
            val e = io { sh.fs.stat(path) } ?: throw FastError("notfound")
            if (e.dir) walk(sh.fs, path, "", io { sh.fs.list(path, links = false) }) else pages.add(e)
        }
        pages.end()
    }

    /** Presun medzi dvoma priečinkami: skopíruje a až potom zmaže zdroj. Odkazy ostanú na mieste. */
    private fun moveAcross(a: Fs, from: List<String>, b: Fs, to: List<String>) {
        val e = a.stat(from) ?: throw FastError("notfound")
        if (b.stat(to) != null) throw FastError("exists")
        if (e.dir) {
            b.mkdir(to)
            for (x in a.list(from, links = false)) moveAcross(a, from + x.name, b, to + x.name)
        } else {
            val dir = to.dropLast(1)
            val part = Crypto.partName(node.fp, to.joinToString("/"), e.size, Crypto.random.nextLong())
            try {
                a.open(from).use { r -> b.openPart(dir, part).use { w ->
                    val buf = ByteArray(CHUNK)
                    while (true) { val n = r.read(buf, 0, buf.size); if (n < 0) break; w.write(buf, n) }
                } }
                b.commit(dir, part, to.last(), e.mtime, false)
            } catch (x: IOException) { b.dropPart(dir, part); throw x } catch (x: FastError) { b.dropPart(dir, part); throw x }
        }
        if (!e.dir || a.list(from).isEmpty()) a.delete(from)
    }

    private fun files(req: Obj): List<Obj> =
        req.objects("files")?.takeIf { it.size <= 1000 } ?: throw FastError("badrequest")

    private fun get(p: Peer, req: Obj, who: String) {
        val files = files(req)
        for ((i, f) in files.withIndex()) {
            val path = f.text("path")
            val r = try {
                val (sh, parts) = place(path, Mode.READ)
                p.share = sh.id
                io { sh.fs.open(parts) }
            } catch (e: FastError) { p.c.send("f" to i, "err" to if (e.code == "io") "notfound" else e.code); continue }
            r.use {
                val same = f.long("size") == r.size && f.long("mtime") == r.mtime
                val offset = (f.long("offset") ?: 0).takeIf { same && it in 0..r.size } ?: 0
                if (offset > 0) r.seek(offset)
                p.c.send("f" to i, "offset" to offset, "size" to r.size, "mtime" to r.mtime)
                p.begin(path!!.substringAfterLast('/'), false, offset, r.size)
                try {
                    var left = r.size - offset
                    while (left > 0) {
                        val n = p.c.sendData { b, off, max -> r.read(b, off, minOf(max.toLong(), left).toInt()) }
                        if (n <= 0) throw IOException("file shrank")
                        left -= n
                        p.done += n
                        p.sent += n
                    }
                } finally { p.active = false }
            }
            node.emit(Event.Activity("down", who, path))
        }
        p.c.send("done" to true)
    }

    private fun Peer.begin(name: String, up: Boolean, done: Long, total: Long) {
        this.file = name; this.up = up; this.done = done; this.total = total; active = true
    }

    private class Need(val i: Int, val dir: List<String>, val name: String, val path: String, val part: String, val size: Long, val mtime: Long, val offset: Long, val key: String)

    private fun put(p: Peer, fp: String, req: Obj, who: String) {
        val c = p.c
        val files = files(req)
        val base = req.text("dir") ?: throw FastError("badrequest")
        val (sh, _) = place(base, Mode.UPLOAD)
        p.share = sh.id
        val need = ArrayList<Need>()
        val skip = ArrayList<Int>()
        val deny = ArrayList<List<Any>>()
        try {
            var free = try { sh.fs.free() } catch (_: IOException) { -1 }
            for ((i, f) in files.withIndex()) {
                try {
                    val size = f.long("size")?.takeIf { it >= 0 } ?: throw FastError("badrequest")
                    val mtime = f.long("mtime")?.takeIf { it in -62_135_596_800..253_402_300_799 } ?: throw FastError("badrequest")
                    val rel = f.text("p")?.takeIf { it.isNotEmpty() } ?: throw FastError("badpath")
                    val path = "$base/$rel"
                    val parts = Paths.parse(path).drop(1)
                    val there = io { sh.fs.stat(parts) }
                    if (there != null) {
                        if (!there.dir && there.size == size && there.mtime == mtime) { skip.add(i); continue }
                        if (there.dir || sh.mode != Mode.FULL) throw FastError("exists")
                    }
                    val dir = parts.dropLast(1)
                    val part = Crypto.partName(fp, path, size, mtime)
                    val key = sh.id + "\n" + dir.joinToString("/") + "\n" + part
                    if (!node.writing.add(key)) throw FastError("busy")
                    val offset = try { io { sh.fs.partLength(dir, part, size) } } catch (e: FastError) { node.writing.remove(key); throw e }
                    if (free >= 0) {
                        if (size - offset > free) { node.writing.remove(key); throw FastError("nospace") }
                        free -= size - offset
                    }
                    need.add(Need(i, dir, parts.last(), path, part, size, mtime, offset, key))
                } catch (e: FastError) { deny.add(listOf(i, e.code)) }
            }
            c.send("need" to need.map { listOf(it.i, it.offset) }, "skip" to skip, "deny" to deny)
            val failed = ArrayList<List<Any>>()
            val buf = ByteArray(CHUNK)
            val made = HashSet<List<String>>()
            for (n in need) {
                if (c.readJson().long("f") != n.i.toLong()) throw ProtocolError("wrong file")
                p.begin(n.name, true, n.offset, n.size)
                try {
                    val err = receive(p, sh, n, buf, made)
                    if (err == null) node.emit(Event.Activity("up", who, n.path)) else failed.add(listOf(n.i, err))
                } finally { p.active = false; node.writing.remove(n.key) }
            }
            c.send("done" to true, "failed" to failed)
        } finally { need.forEach { node.writing.remove(it.key) } }
    }

    /** null = uložené, inak kód chyby. Po chybe disku sa dáta dočítajú naprázdno. */
    private fun receive(p: Peer, sh: Share, n: Need, buf: ByteArray, made: HashSet<List<String>>): String? {
        var err: String? = null
        var sink: Sink? = null
        fun guard(f: () -> Unit) {
            if (err != null) return
            try { f() } catch (e: FastError) { err = e.code } catch (e: IOException) { err = ioCode(e) } catch (e: SecurityException) { err = "io" }
        }
        guard {
            if (n.dir !in made) { sh.fs.mkdirs(n.dir); made.add(n.dir) }
            sink = sh.fs.openPart(n.dir, n.part)
            if (sink!!.length != n.offset) throw FastError("changed")
        }
        try {
            p.c.readData(n.size - n.offset, buf) { b, len -> guard { sink!!.write(b, len) }; p.done += len; p.got += len }
        } finally { val s = sink; if (s != null) try { s.close() } catch (e: IOException) { if (err == null) err = "io" } }
        guard { sh.fs.commit(n.dir, n.part, n.name, n.mtime, sh.mode == Mode.FULL) }
        if (err != null) sh.fs.dropPart(n.dir, n.part)
        return err
    }
}

internal fun ioCode(e: IOException): String {
    val m = e.message ?: ""
    return if ("ENOSPC" in m || "No space" in m || "not enough space" in m) "nospace" else "io"
}
