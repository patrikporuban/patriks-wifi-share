package app.wifishare.engine

import java.io.IOException
import java.text.Normalizer

/** Jeden súbor na zálohu. [months] sú priečinky, prvý je cieľ a v ostatných už môže byť uložený z iného časového pásma. */
class BackupItem(val key: Long, val name: String, val size: Long, val mtime: Long, val months: List<String>, val open: () -> Reader)

/** Mená v zálohe. Platia vo Windows a nikdy sa podľa nich nič neprepíše. */
object BackupNames {
    private const val MAX = 180                                    // ostane miesto na „ (999)“ aj dočasnú značku

    /** Meno použiteľné vo Windows; neplatné znaky nahradí podčiarkovník. */
    fun safe(name: String): String {
        val b = StringBuilder()
        var i = 0
        while (i < name.length) {
            val c = name.codePointAt(i)
            i += Character.charCount(c)
            if (c < 0x20 || c in 0x7f..0x9f || c in 0xd800..0xdfff || c < 128 && c.toChar() in "<>:\"|?*/\\") b.append('_') else b.appendCodePoint(c)
        }
        var s = b.toString().trim().trimEnd('.', ' ')
        val (stem, ext) = split(s)
        if (s.toByteArray().size > MAX) s = cut(stem, MAX - minOf(ext.toByteArray().size, 20)).trimEnd('.', ' ') + cut(ext, 20)
        if (!Paths.okPart(s, true)) s = "_$s".trimEnd('.', ' ')
        return if (Paths.okPart(s, true)) s else "_"
    }

    private fun cut(s: String, bytes: Int): String {
        var t = s
        while (t.toByteArray().size > bytes) t = t.dropLast(if (t.last().isLowSurrogate()) 2 else 1)
        return t
    }

    private fun split(name: String): Pair<String, String> {
        val dot = name.lastIndexOf('.').let { if (it <= 0) name.length else it }
        return name.take(dot) to name.drop(dot)
    }

    /** Windows nerozlišuje veľkosť písmen, telefón ani počítač nezaručujú rovnaký zápis diakritiky. */
    fun fold(name: String): String = Normalizer.normalize(name, Normalizer.Form.NFC).uppercase().lowercase()

    fun numbered(name: String, n: Int): String = if (n < 2) name else split(name).let { (stem, ext) -> "$stem ($n)$ext" }

    private val NUMBER = Regex(" \\(\\d{1,4}\\)")
    private val MARK = Regex(" \\[wfs [0-9a-f]{12}]")
    private fun between(there: String, name: String): String? {
        val (stem, ext) = split(fold(name))
        val t = fold(there)
        return if (t.length > stem.length + ext.length && t.startsWith(stem) && t.endsWith(ext)) t.substring(stem.length, t.length - ext.length) else null
    }

    /** Je to [name] alebo jeho očíslovaná podoba? */
    fun same(there: String, name: String) = fold(there) == fold(name) || between(there, name)?.let(NUMBER::matches) == true
    /** Celý súbor, ktorému záloha ešte nestihla dať konečné meno. */
    fun unnamed(there: String, name: String) = between(there, name)?.let(MARK::matches) == true
    fun mark(name: String, size: Long, mtime: Long, fp: String): String =
        split(name).let { (stem, ext) -> stem + " [wfs " + Crypto.hex(Crypto.sha256("$fp\n$name\n$size\n$mtime".toByteArray())).take(12) + "]" + ext }
}

/** Obsah jedného mesiaca v počítači, hľadá sa v ňom podľa veľkosti a podľa mena. */
internal class BackupDir(items: List<Item>) {
    private val bySize = HashMap<Long, MutableList<Item>>()
    private val names = HashSet<String>()
    init { items.forEach(::add) }

    fun add(i: Item) { names.add(BackupNames.fold(i.name)); if (!i.dir) bySize.getOrPut(i.size) { ArrayList(1) }.add(i) }
    fun has(name: String) = BackupNames.fold(name) in names

    /** Niektoré disky (FAT) ukladajú čas s presnosťou na dve sekundy. */
    private fun near(size: Long, mtime: Long) = bySize[size].orEmpty().filter { it.mtime - mtime in -2..2 }
    fun same(name: String, size: Long, mtime: Long) = near(size, mtime).firstOrNull { BackupNames.same(it.name, name) }
    fun unnamed(name: String, size: Long, mtime: Long) = near(size, mtime).firstOrNull { BackupNames.unnamed(it.name, name) }
    fun free(name: String): String { for (n in 1..9999) { val s = BackupNames.numbered(name, n); if (!has(s)) return s }; throw FastError("exists") }
}

/**
 * Pridáva súbory do priečinka <[share]>/<[phone]>/<mesiac> na spárovanom zariadení. Nič nemaže ani neprepisuje a vystačí
 * s operáciami list, put a rename z verzie 1. V režime full by `put` cudzí súbor rovnakého mena nahradil, preto tam súbor
 * najprv dostane jedinečné meno a až hotový sa premenuje; premenovanie nikdy nič nenahradí.
 *
 * Volá sa z jedného vlákna, [stop] odkiaľkoľvek. Chyby pre celý beh sú [FastError]: offline, mismatch, unpaired, timeout,
 * closed, nospace, io, folder (priečinok už nie je), readonly, cancelled.
 */
class Backup internal constructor(private val node: Node, val fp: String, private val share: String, phone: String) : AutoCloseable {
    interface Watch {
        /** Súbor je v počítači. [sent] = false, ak tam už bol. */
        fun saved(i: BackupItem, sent: Boolean)
        /** Tento súbor sa teraz nedal uložiť, ostatné pokračujú. */
        fun failed(i: BackupItem, code: String)
        fun progress(bytes: Long) {}
    }

    private val home = "$share/${BackupNames.safe(phone)}"
    @Volatile private var stopped = false
    @Volatile private var conn: Conn? = null
    /** Posledné mesiace; ďalšie sa vypíšu znova, keď treba. */
    private val dirs = object : LinkedHashMap<String, BackupDir>(8, .75f, true) { override fun removeEldestEntry(e: Map.Entry<String, BackupDir>) = size > 8 }

    private class Job(val i: BackupItem, val dir: String, val at: BackupDir, val name: String, val put: String)
    /** Súbor v telefóne zmizol alebo sa zmenil uprostred posielania. */
    private class Lost(val i: BackupItem) : IOException("source")

    fun stop() { stopped = true; conn?.kill() }
    internal fun drop() { conn?.kill() }
    override fun close() { stop(); node.backups.remove(this) }

    /** Uloží [items]. Po výnimke ostanú neohlásené súbory na ďalší pokus, hotové sa v ňom nájdu. */
    fun send(items: List<BackupItem>, watch: Watch) {
        var left = items
        var clashes = 0
        try {
            while (left.isNotEmpty()) {
                val told = HashSet<BackupItem>()
                val w = object : Watch by watch {
                    override fun saved(i: BackupItem, sent: Boolean) { told.add(i); watch.saved(i, sent) }
                    override fun failed(i: BackupItem, code: String) { told.add(i); watch.failed(i, code) }
                }
                try {
                    val c = open()
                    val full = when (node.client.items(c, "list", "").firstOrNull { it.name == share }?.mode) {
                        null -> throw FastError("folder")
                        Mode.READ -> throw FastError("readonly")
                        Mode.UPLOAD -> false
                        Mode.FULL -> true
                    }
                    left.groupBy { it.months[0] }.forEach { (month, group) -> add(c, full, month, group, w) }
                } catch (e: Lost) { told.add(e.i); watch.failed(e.i, "changed"); shut() }
                val before = left.size
                left = left.filter { it !in told }
                if (left.isEmpty()) return
                dirs.clear()                                       // medzitým tam pribudlo niečo iné
                if (left.size < before) continue
                if (++clashes > 4) { left.forEach { watch.failed(it, "busy") }; return }
                try { Thread.sleep(300L * clashes) } catch (_: InterruptedException) { throw FastError("cancelled") }
            }
        } catch (e: IOException) {
            val late = conn?.timedOut == true
            shut()
            throw FastError(if (stopped) "cancelled" else if (e is ProtocolError) "io" else if (late) "timeout" else "closed")
        } catch (e: FastError) {
            shut()
            throw FastError(if (stopped) "cancelled" else when (e.code) { "notfound" -> "folder"; "denied" -> "readonly"; else -> e.code })
        }
    }

    private fun shut() { dirs.clear(); conn?.close(); conn = null }

    private fun open(): Conn {
        if (stopped) throw FastError("cancelled")
        conn?.takeIf { !it.closed }?.let { return it }
        dirs.clear()
        // V cudzej sieti sa na starú adresu ani neskúša volať.
        if (node.addresses(fp).none { node.near(it.first) }) throw FastError("offline")
        val c = node.client.open(fp) { conn = it; if (stopped) it.kill() }
        c.idle = 120_000
        c.touch()
        return c
    }

    private fun dir(c: Conn, month: String): BackupDir = dirs[month] ?: BackupDir(
        try { node.client.items(c, "list", "$home/$month") } catch (e: FastError) { if (e.code == "notfound") emptyList() else throw e }).also { dirs[month] = it }

    private fun add(c: Conn, full: Boolean, month: String, group: List<BackupItem>, watch: Watch) {
        val at = "$home/$month"
        val jobs = ArrayList<Job>()
        for (i in group) {
            val name = BackupNames.safe(i.name)
            val there = dir(c, month)
            if (i.months.any { dir(c, it).same(name, i.size, i.mtime) != null }) { watch.saved(i, false); continue }
            val half = there.unnamed(name, i.size, i.mtime)
            if (half != null) { if (!full || name(c, at, there, half.name, name, i)) watch.saved(i, false); continue }
            if (jobs.any { it.i.size == i.size && it.i.mtime == i.mtime && BackupNames.same(it.name, name) }) continue      // to isté dvakrát, v ďalšom kole už tam bude
            // Mená obsadené v tejto dávke sa pridajú hneď, aby sa dve rôzne fotky nestretli.
            val free = there.free(name)
            there.add(Item(free, true, 0, 0))
            jobs.add(Job(i, at, there, free, if (full) BackupNames.mark(name, i.size, i.mtime, node.fp) else free))
        }
        if (jobs.isNotEmpty()) put(c, full, at, jobs, watch)
    }

    /** Hotový súbor dostane konečné meno. False = nevyšlo to, ďalšie kolo sa pozrie znova. */
    private fun name(c: Conn, at: String, there: BackupDir, from: String, wanted: String, i: BackupItem): Boolean {
        val to = there.free(wanted)
        try { node.client.ask(c, mapOf("op" to "rename", "path" to "$at/$from", "to" to "$at/$to")) }
        catch (e: FastError) { if (e.code == "exists" || e.code == "notfound") return false; throw e }
        there.add(Item(to, false, i.size, i.mtime))
        return true
    }

    private fun put(c: Conn, full: Boolean, at: String, jobs: List<Job>, watch: Watch) {
        for (j in jobs) try { j.i.open().close() } catch (_: Exception) { throw Lost(j.i) }        // skôr, než naň počítač začne čakať
        val plan = PutPlan(node.client.ask(c, mapOf("op" to "put", "dir" to at, "files" to jobs.map { mapOf("p" to it.put, "size" to it.i.size, "mtime" to it.i.mtime) })), jobs.map { it.i.size })
        fun there(j: Job, sent: Boolean) {
            if (!full) j.at.add(Item(j.put, false, j.i.size, j.i.mtime))
            else {
                try { node.client.ask(c, mapOf("op" to "rename", "path" to "$at/${j.put}", "to" to "$at/${j.name}")) }
                catch (e: FastError) { if (e.code == "exists" || e.code == "notfound") return; throw e }
                j.at.add(Item(j.name, false, j.i.size, j.i.mtime))
            }
            watch.saved(j.i, sent)
        }
        var space = false
        fun refuse(j: Job, code: String) = when (code) {
            "exists", "busy" -> {}                                 // niekto bol rýchlejší alebo doznieva staré spojenie, skúsi to ďalšie kolo
            "nospace" -> space = true
            "denied" -> throw FastError("readonly")
            else -> watch.failed(j.i, code)
        }
        for ((n, offset) in plan.need) {
            val j = jobs[n]
            val src = try { j.i.open() } catch (_: Exception) { throw Lost(j.i) }
            src.use {
                try { if (offset > 0) it.seek(offset) } catch (_: Exception) { throw Lost(j.i) }
                c.send("f" to n)
                var left = j.i.size - offset
                while (left > 0) {
                    // Posledný kus sa pošle, až keď zdroj potvrdí, že sa pri čítaní nezmenil.
                    val k = c.sendData { b, off, max -> try { it.read(b, off, minOf(max.toLong(), left).toInt()) } catch (_: Exception) { -1 } }
                    if (k <= 0) throw Lost(j.i)
                    left -= k
                    watch.progress(k.toLong())
                }
            }
        }
        val bad = plan.failed(node.client.check(c.readJson()))
        for (n in plan.skip) there(jobs[n], false)
        for ((n, _) in plan.need) { val code = bad[n]; if (code == null) there(jobs[n], true) else refuse(jobs[n], code) }
        for ((n, code) in plan.deny) refuse(jobs[n], code)
        if (space) throw FastError("nospace")
    }
}

/** Odpoveď na `put`, overená: každý súbor v nej je práve raz. */
internal class PutPlan(r: Obj, private val sizes: List<Long>) {
    val need: List<Pair<Int, Long>>
    val skip: List<Int>
    val deny: List<Pair<Int, String>>

    init {
        fun rows(k: String) = r[k] as? List<*> ?: throw ProtocolError(k)
        fun pairs(k: String) = rows(k).map { x -> (x as? List<*>)?.let { index(it.getOrNull(0)) to it.getOrNull(1) } ?: throw ProtocolError(k) }
        skip = rows("skip").map(::index)
        deny = pairs("deny").map { (n, code) -> n to (code as? String ?: "io") }
        need = pairs("need").map { (n, o) -> n to ((o as? Long)?.takeIf { it in 0..sizes[n] } ?: throw ProtocolError("offset")) }
        val all = skip + deny.map { it.first } + need.map { it.first }
        if (all.size != sizes.size || all.toSet().size != sizes.size) throw ProtocolError("plan")
    }

    private fun index(x: Any?) = (x as? Long)?.takeIf { it in sizes.indices }?.toInt() ?: throw ProtocolError("index")

    /** Čo sa z poslaných súborov neuložilo, z posledného rámca. */
    fun failed(end: Obj): Map<Int, String> {
        if (end.bool("done") != true) throw ProtocolError("done")
        val sent = need.mapTo(HashSet()) { it.first }
        return (end["failed"] as? List<*>).orEmpty().mapNotNull { it as? List<*> }.associate { index(it.getOrNull(0)) to (it.getOrNull(1) as? String ?: "io") }.filterKeys { it in sent }
    }
}
