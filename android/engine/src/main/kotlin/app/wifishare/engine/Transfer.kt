package app.wifishare.engine

import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicInteger

/** Súbor alebo priečinok na odoslanie; [path] je jeho cesta pod cieľovým priečinkom. */
interface Source {
    val path: String
    val dir: Boolean
    val size: Long
    val mtime: Long
    fun open(): Reader
}

class FsSource(private val fs: Fs, private val at: List<String>, override val path: String, e: Entry) : Source {
    override val dir = e.dir
    override val size = e.size
    override val mtime = e.mtime
    override fun open() = fs.open(at)

    companion object {
        /** Súbor alebo celý priečinok aj s obsahom. */
        fun tree(fs: Fs, at: List<String>, name: String = at.last()): List<Source> {
            val e = fs.stat(at) ?: throw FastError("notfound")
            val out = ArrayList<Source>()
            fun walk(p: List<String>, rel: String, x: Entry) {
                out.add(FsSource(fs, p, rel, x))
                if (x.dir) for (c in fs.list(p, links = false)) walk(p + c.name, "$rel/${c.name}", c)
            }
            walk(at, name, e)
            return out
        }
    }
}

/** Jeden prenos: až 3 spojenia, najväčšie súbory prvé, malé v dávkach (časť 9). */
abstract class Transfer(protected val node: Node, val id: String, val fp: String, val up: Boolean) {
    protected class Job(val path: String, val size: Long, val mtime: Long, val source: Source? = null) { var counted = 0L; var name = path }

    @Volatile protected var state = TState.RUNNING
    @Volatile protected var name = ""
    private var files = 0
    private var filesDone = 0
    private var bytes = 0L
    private var bytesDone = 0L
    /** Najviac, kde prenos kedy bol: znova prijaté bajty nie sú pokrok. */
    private var peak = 0L
    private var broken = 0
    private var skipped = 0
    private val errors = ArrayList<Pair<String, String>>()
    private var rate = 0.0
    private var markTime = nowMs()
    private var markBytes = 0L

    private val queue = ArrayDeque<Job>()
    private val conns = HashSet<Conn>()
    @Volatile private var fatal: String? = null

    protected abstract fun plan(c: Conn): List<Job>
    protected abstract fun batch(c: Conn, jobs: List<Job>, done: (Job) -> Unit)

    @Synchronized fun view(): TransferView {
        measure()
        return TransferView(id, fp, up, state, name, files, filesDone, bytes, bytesDone, if (state == TState.RUNNING) rate.toLong() else 0, skipped, errors.toList())
    }

    private fun measure() {
        val now = nowMs()
        val dt = now - markTime
        if (dt < 400) return
        val v = maxOf(0L, bytesDone - markBytes) * 1000.0 / dt
        rate = if (rate == 0.0 || dt > 3000) v else rate * 0.6 + v * 0.4
        markTime = now
        markBytes = bytesDone
    }

    @Synchronized protected fun progress(j: Job, n: Long) { j.counted += n; bytesDone += n; name = j.name; measure() }
    /** Preskočené bajty sa nerátajú do rýchlosti. */
    @Synchronized protected fun already(j: Job, n: Long) { j.counted += n; bytesDone += n; markBytes += n }
    @Synchronized protected fun uncount(j: Job) { bytesDone -= j.counted; markBytes = minOf(markBytes, bytesDone); j.counted = 0 }
    @Synchronized protected fun finished(j: Job) { val rest = j.size - j.counted; if (rest > 0) already(j, rest); filesDone++ }
    @Synchronized protected fun skip(j: Job) { uncount(j); already(j, j.size); skipped++; filesDone++ }
    @Synchronized protected fun error(path: String, code: String) { if (errors.size < 200) errors.add(path to code) }
    @Synchronized protected fun failed(j: Job, code: String) { uncount(j); bytes -= j.size; error(j.path, code) }
    @Synchronized protected fun resized(j: Job, size: Long) { bytes += size - j.size }
    protected fun fail(code: String): Nothing { fatal = code; throw FastError(code) }

    private fun open(): Conn {
        val c = node.client.open(fp) { x -> synchronized(this) { conns.add(x); if (state != TState.RUNNING) x.kill() } }
        c.idle = 120_000
        c.touch()
        return c
    }

    private fun shut(c: Conn?) { if (c == null) return; synchronized(this) { conns.remove(c) }; c.close() }

    fun cancel() {
        synchronized(this) { if (state != TState.RUNNING) return; state = TState.CANCELLED }
        synchronized(this) { conns.toList() }.forEach { it.kill() }
    }

    @Synchronized private fun reset() {
        state = TState.RUNNING; fatal = null; queue.clear(); conns.clear(); errors.clear()
        files = 0; filesDone = 0; bytes = 0; bytesDone = 0; skipped = 0; peak = 0; broken = 0; rate = 0.0; markBytes = 0; markTime = nowMs()
    }

    /** Aj opakovanie začína odznova: hotové súbory sa preskočia, rozrobené pokračujú z čiastočných. */
    fun start() {
        reset()
        node.run {
            try { work() } catch (e: FastError) { end(e.code) } catch (e: IOException) { end("io") } catch (e: RuntimeException) { end("io") }
            finally { synchronized(this) { conns.toList() }.forEach { it.kill() } }
        }
    }

    private fun work() {
        var c: Conn? = open()
        val jobs = plan(c!!)
        synchronized(this) {
            files = jobs.size
            bytes = jobs.sumOf { it.size }
            queue.addAll(jobs.sortedByDescending { it.size })
        }
        val first = take()
        val extra = if (first == null) 0 else minOf(2, synchronized(this) { batchesLeft() })
        val left = CountDownLatch(extra)
        val alive = AtomicInteger(extra + 1)
        repeat(extra) { node.run { try { worker(null, null, alive) } finally { left.countDown() } } }
        if (first != null) worker(c, first, alive) else shut(c)
        c = null
        left.await()
        end(fatal)
    }

    private fun batchesLeft(): Int {
        var n = 0
        var i = 0
        while (i < queue.size && n < 2) { i += sizeOfBatch(i); n++ }
        return n
    }

    private fun sizeOfBatch(from: Int): Int {
        var n = 0
        var sum = 0L
        var text = 0
        while (from + n < queue.size && n < 500 && text < 200_000) {
            val j = queue[from + n]
            if (n > 0 && sum + j.size > 32L shl 20) break
            sum += j.size
            text += j.path.length
            n++
        }
        return n
    }

    @Synchronized private fun take(): MutableList<Job>? {
        if (queue.isEmpty() || state != TState.RUNNING || fatal != null) return null
        return MutableList(sizeOfBatch(0)) { queue.removeFirst() }
    }

    private fun worker(start: Conn?, firstJobs: MutableList<Job>?, alive: AtomicInteger) {
        var c = start
        var jobs = firstJobs ?: take()
        var tries = 0
        try {
            while (jobs != null) {
                val before = jobs.size
                try {
                    if (c == null) c = open()
                    batch(c, jobs.toList()) { jobs!!.remove(it) }
                    jobs = take()
                    tries = 0
                    continue
                } catch (e: ProtocolError) { if (state == TState.RUNNING && fatal == null) fatal = "badrequest"; return }
                catch (e: IOException) { if (state != TState.RUNNING || fatal != null) return }
                catch (e: FastError) {
                    if (state != TState.RUNNING || fatal != null) return
                    if (e.code !in setOf("offline", "timeout", "busy")) { fatal = e.code; return }
                }
                shut(c)
                c = null
                synchronized(this) {
                    if (jobs!!.size < before || bytesDone > peak) tries = 0
                    peak = maxOf(peak, bytesDone)
                    if (++broken > 60) tries = 99
                    jobs!!.forEach { uncount(it) }
                }
                // Ďalšie spojenie nemusí vyjsť; dokiaľ beží iné, nechá mu prácu.
                if (++tries > 4 || start == null && tries > 1 && alive.get() > 1) {
                    synchronized(this) { queue.addAll(0, jobs!!) }
                    if (alive.get() <= 1) fatal = "offline"
                    return
                }
                Thread.sleep(400L * (1 shl tries))
            }
        } finally { shut(c); if (alive.decrementAndGet() == 0 && fatal == null && state == TState.RUNNING && synchronized(this) { queue.isNotEmpty() }) fatal = "offline" }
    }

    private fun end(code: String?) {
        synchronized(this) {
            if (state != TState.RUNNING) return
            if (code != null) errors.add(0, "" to code)
            state = if (code != null || filesDone == 0 && errors.isNotEmpty()) TState.FAILED else TState.DONE
        }
        node.emit(Event.TransferDone(view()))
    }
}

class Download(node: Node, id: String, fp: String, private val paths: List<String>, private val dest: Fs, private val dir: List<String>) : Transfer(node, id, fp, false) {
    private class Target(val dir: List<String>, val name: String)
    private val targets = HashMap<String, Target>()
    private val made = java.util.Collections.synchronizedSet(HashSet<List<String>>())

    override fun plan(c: Conn): List<Job> {
        targets.clear(); made.clear()
        dest.mkdirs(dir)
        val jobs = ArrayList<Job>()
        val folders = HashMap<String, Set<String>>()
        for (p in paths) {
            val base = Paths.parse(p).last()
            name = base
            val items = try { node.client.items(c, "tree", p, bad = { error(it, "badpath") }) } catch (e: FastError) { error(p, e.code); continue }
            val single = items.size == 1 && !items[0].dir && items[0].name == base
            // Jeden súbor rovnakého mena môže byť aj obsah priečinka; rozhodne o tom rodič.
            val parent = p.substringBeforeLast('/', "")
            val file = single && parent.isNotEmpty() && base in folders.getOrPut(parent) {
                node.client.items(c, "list", parent).filter { !it.dir }.mapTo(HashSet()) { it.name }
            }
            if (!file) mkdirs(dir + base)
            for (x in items) {
                val rel = if (file) emptyList() else x.name.split('/')
                val to = if (file) dir + base else dir + base + rel
                if (x.dir) { try { mkdirs(to) } catch (e: FastError) { error(x.name, e.code) } catch (e: IOException) { error(x.name, ioCode(e)) }; continue }
                val path = if (file) p else p + "/" + x.name
                targets[path] = Target(to.dropLast(1), to.last())
                jobs.add(Job(path, x.size, x.mtime))
            }
        }
        return jobs
    }

    private fun mkdirs(d: List<String>) { if (d in made) return; dest.mkdirs(d); made.add(d) }

    /** Voľné meno, alebo null, ak tam ten istý súbor už je. Cudzí súbor sa nikdy neprepíše. */
    private fun freeName(t: Target, size: Long, mtime: Long): String? {
        val dot = t.name.lastIndexOf('.').let { if (it <= 0) t.name.length else it }
        for (n in 1..999) {
            val name = if (n == 1) t.name else t.name.take(dot) + " ($n)" + t.name.drop(dot)
            val e = dest.stat(t.dir + name) ?: return name
            if (!e.dir && e.size == size && e.mtime == mtime) return null
        }
        throw FastError("exists")
    }

    override fun batch(c: Conn, jobs: List<Job>, done: (Job) -> Unit) {
        class Ready(val j: Job, val t: Target, val part: String, val offset: Long, val key: String)
        val ready = ArrayList<Ready>()
        try {
            for (j in jobs) {
                val t = targets[j.path]!!
                j.name = t.name
                try {
                    mkdirs(t.dir)
                    if (freeName(t, j.size, j.mtime) == null) { skip(j); done(j); continue }
                    val part = Crypto.partName(fp, j.path, j.size, j.mtime)
                    val key = "in\n" + t.dir.joinToString("/") + "\n" + part
                    if (!node.writing.add(key)) throw FastError("busy")
                    ready.add(Ready(j, t, part, dest.partLength(t.dir, part, j.size), key))
                } catch (e: FastError) { failed(j, e.code); done(j) } catch (e: IOException) { failed(j, ioCode(e)); done(j) }
            }
            if (ready.isEmpty()) return
            c.send("op" to "get", "files" to ready.map { mapOf("path" to it.j.path, "offset" to it.offset, "size" to it.j.size, "mtime" to it.j.mtime) })
            val buf = ByteArray(CHUNK)
            for ((i, r) in ready.withIndex()) {
                val h = c.readJson()
                if (h.long("f") != i.toLong()) { node.client.check(h); throw ProtocolError("wrong file") }
                val err = h["err"]
                if (err != null) { failed(r.j, err as? String ?: "io"); done(r.j); continue }
                val size = h.long("size")?.takeIf { it >= 0 } ?: throw ProtocolError("size")
                val mtime = h.long("mtime") ?: throw ProtocolError("mtime")
                val offset = h.long("offset")?.takeIf { it in 0..size } ?: throw ProtocolError("offset")
                receive(c, r.j, r.t, r.part, r.offset, size, mtime, offset, buf)
                done(r.j)
            }
            if (c.readJson().bool("done") != true) throw ProtocolError("done")
        } finally { ready.forEach { node.writing.remove(it.key) } }
    }

    private fun receive(c: Conn, j: Job, t: Target, oldPart: String, have: Long, size: Long, mtime: Long, offset: Long, buf: ByteArray) {
        var part = oldPart
        if (size != j.size || mtime != j.mtime) {                 // na serveri sa medzitým zmenil
            dest.dropPart(t.dir, oldPart)
            if (offset != 0L) throw ProtocolError("offset")
            part = Crypto.partName(fp, j.path, size, mtime)
            dest.dropPart(t.dir, part)
            resized(j, size)
        } else if (offset == 0L && have > 0) dest.dropPart(t.dir, part)
        else if (offset != have) throw ProtocolError("offset")
        already(j, offset)
        try {
            val sink = try { dest.openPart(t.dir, part) } catch (e: IOException) { throw DiskError(e) }
            sink.use { s ->
                if (s.length != offset) throw IOException("part")
                c.readData(size - offset, buf) { b, n ->
                    try { s.write(b, n) } catch (e: IOException) { throw DiskError(e) }
                    progress(j, n.toLong())
                }
            }
            while (true) {
                val name = freeName(t, size, mtime)
                if (name == null) { dest.dropPart(t.dir, part); break }
                try { dest.commit(t.dir, part, name, mtime, false); break }
                catch (e: FastError) { if (e.code != "exists") throw e }
                catch (e: IOException) { throw FastError(ioCode(e)) }
            }
            finished(j)
        } catch (e: DiskError) {
            dest.dropPart(t.dir, part)
            fail(ioCode(e.why))
        } catch (e: FastError) { dest.dropPart(t.dir, part); failed(j, e.code) }
    }

    private class DiskError(val why: IOException) : RuntimeException(why)
}

class Upload(node: Node, id: String, fp: String, private val dir: String, private val sources: () -> List<Source>) : Transfer(node, id, fp, true) {
    override fun plan(c: Conn): List<Job> {
        val all = sources()
        val parents = all.mapTo(HashSet()) { it.path.substringBeforeLast('/', "") }
        for (d in all) if (d.dir && d.path !in parents) {           // prázdne priečinky by inak zanikli
            val parts = d.path.split('/')
            for (n in 1..parts.size) try { node.client.ask(c, mapOf("op" to "mkdir", "path" to dir + "/" + parts.take(n).joinToString("/"))) }
            catch (e: FastError) { if (e.code != "exists") { error(d.path, e.code); break } }
        }
        return all.filter { !it.dir }.map { Job(it.path, it.size, it.mtime, it).apply { name = it.path.substringAfterLast('/') } }
    }

    override fun batch(c: Conn, jobs: List<Job>, done: (Job) -> Unit) {
        val r = node.client.ask(c, mapOf("op" to "put", "dir" to dir, "files" to jobs.map { mapOf("p" to it.path, "size" to it.size, "mtime" to it.mtime) }))
        fun rows(k: String) = r[k] as? List<*> ?: throw ProtocolError(k)
        fun job(x: Any?) = (x as? Long)?.takeIf { it in jobs.indices }?.let { jobs[it.toInt()] } ?: throw ProtocolError("index")
        fun pairs(k: String) = rows(k).map { x -> (x as? List<*>)?.let { job(it.getOrNull(0)) to it.getOrNull(1) } ?: throw ProtocolError(k) }
        val skips = rows("skip").map(::job)
        val denies = pairs("deny")
        val need = pairs("need").map { (j, o) -> j to ((o as? Long)?.takeIf { it in 0..j.size } ?: throw ProtocolError("offset")) }
        val all = skips + denies.map { it.first } + need.map { it.first }
        if (all.size != jobs.size || all.toSet().size != jobs.size) throw ProtocolError("plan")      // každý súbor práve raz
        skips.forEach { skip(it); done(it) }
        denies.forEach { (j, code) -> failed(j, code as? String ?: "io"); done(j) }
        val sent = ArrayList<Job>()
        for ((j, offset) in need) {
            val src = try { j.source!!.open() } catch (e: Exception) {
                failed(j, "notfound"); done(j)
                throw IOException("source")                         // server čaká presne tento súbor, treba nové spojenie
            }
            src.use {
                try { if (offset > 0) it.seek(offset) } catch (e: IOException) { failed(j, "io"); done(j); throw e }
                already(j, offset)
                c.send("f" to jobs.indexOf(j))
                var left = j.size - offset
                while (left > 0) {
                    val n = c.sendData { b, off, max ->
                        try { it.read(b, off, minOf(max.toLong(), left).toInt()) } catch (e: IOException) { -1 }
                    }
                    if (n <= 0) { failed(j, "changed"); done(j); throw IOException("source shrank") }
                    left -= n
                    progress(j, n.toLong())
                }
            }
            sent.add(j)
        }
        val end = node.client.check(c.readJson())
        if (end.bool("done") != true) throw ProtocolError("done")
        val bad = (end["failed"] as? List<*>).orEmpty().mapNotNull { it as? List<*> }.associate { job(it.getOrNull(0)) to (it.getOrNull(1) as? String ?: "io") }.filterKeys { it in sent }
        for (j in sent) { val e = bad[j]; if (e != null) failed(j, e) else finished(j); done(j) }
        if ("nospace" in bad.values) fail("nospace")
    }
}
