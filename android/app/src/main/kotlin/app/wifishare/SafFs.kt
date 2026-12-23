package app.wifishare

import android.content.Context
import android.net.Uri
import android.os.Environment
import android.os.ParcelFileDescriptor
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import app.wifishare.engine.Entry
import app.wifishare.engine.FastError
import app.wifishare.engine.Fs
import app.wifishare.engine.Paths
import app.wifishare.engine.Reader
import app.wifishare.engine.Sink
import java.io.File
import java.io.FileInputStream
import java.io.FileNotFoundException
import java.io.FileOutputStream
import java.io.IOException

/**
 * Priečinok vybraný systémovým výberom. SAF nevie nastaviť čas súboru, preto si appka pamätá, aký mal
 * mať, a pri ďalšom prenose ho nepošle znova. Nevie ani premenovať „len ak je meno voľné“, preto idú
 * všetky zmeny mien cez jeden zámok.
 */
class SafFs(ctx: Context, private val tree: Uri, private val times: Times) : Fs {
    private val cr = ctx.contentResolver
    private val root = DocumentsContract.getTreeDocumentId(tree)
    val local = tree.authority == "com.android.externalstorage.documents"

    private class Doc(val id: String, val entry: Entry)

    private val columns = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE, Document.COLUMN_SIZE,
        Document.COLUMN_LAST_MODIFIED, Document.COLUMN_FLAGS)

    private fun uri(id: String): Uri = DocumentsContract.buildDocumentUriUsingTree(tree, id)

    /** Poskytovatelia hlásia chyby rôznymi výnimkami, von idú len dve. */
    private inline fun <T> ask(f: () -> T): T = try { f() } catch (_: FileNotFoundException) { throw FastError("notfound") }
        catch (e: RuntimeException) { throw IOException(e.javaClass.simpleName) }

    private fun query(u: Uri): List<Doc> {
        val out = ArrayList<Doc>()
        ask {
            cr.query(u, columns, null, null, null)?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getString(0) ?: continue
                    val name = c.getString(1) ?: continue
                    val dir = c.getString(2) == Document.MIME_TYPE_DIR
                    if (!dir && (c.isNull(3) || c.getInt(5) and Document.FLAG_VIRTUAL_DOCUMENT != 0)) continue     // nemá obsah, ktorý by sa dal čítať
                    val size = if (dir) 0 else c.getLong(3)
                    val mtime = Math.floorDiv(c.getLong(4), 1000L)
                    out.add(Doc(id, Entry(name, dir, size, if (dir) mtime else times.get("$tree\n$id", size, mtime))))
                }
            } ?: throw IOException("no answer")
        }
        return out
    }

    private fun children(id: String) = query(DocumentsContract.buildChildDocumentsUriUsingTree(tree, id))

    private fun find(path: List<String>): Doc? {
        if (local) {
            // Úložisko telefónu má v ID cestu, netreba prechádzať priečinok po priečinku.
            val id = if (path.isEmpty()) root else root + (if (root.endsWith(":")) "" else "/") + path.joinToString("/")
            return try { query(uri(id)).firstOrNull() } catch (_: FastError) { null } catch (_: IOException) { null }
        }
        var d = query(uri(root)).firstOrNull() ?: return null
        for (p in path) d = children(d.id).firstOrNull { it.entry.name == p } ?: return null
        return d
    }

    private fun need(path: List<String>): Doc = find(path) ?: throw FastError("notfound")

    /** Adresa súboru pre systémové čítanie obrázkov. */
    fun document(path: List<String>): Uri = uri(need(path).id)

    override fun stat(path: List<String>): Entry? = find(path)?.entry?.takeIf { !Paths.isPart(it.name) }

    override fun list(path: List<String>, links: Boolean): List<Entry> {
        val d = need(path)
        if (!d.entry.dir) throw FastError("notfound")
        return children(d.id).map { it.entry }.filter { !Paths.isPart(it.name) }
    }

    override fun open(path: List<String>): Reader {
        val d = need(path)
        if (d.entry.dir) throw FastError("notfound")
        val fd = ask { cr.openFileDescriptor(uri(d.id), "r") } ?: throw FastError("notfound")
        return FdReader(fd, d.entry.size, d.entry.mtime)
    }

    private fun create(parent: Doc, name: String, mime: String): String {
        val u = ask { DocumentsContract.createDocument(cr, uri(parent.id), mime, name) } ?: throw IOException("create")
        val id = DocumentsContract.getDocumentId(u)
        val got = query(uri(id)).firstOrNull()?.entry?.name
        if (got == name) return id
        remove(id)                                                // systém si meno upravil, napríklad kvôli „:“
        throw FastError("badpath")
    }

    private fun remove(id: String) { ask { DocumentsContract.deleteDocument(cr, uri(id)) } }

    override fun mkdir(path: List<String>): Unit = synchronized(LOCK) {
        if (find(path) != null) throw FastError("exists")
        create(need(path.dropLast(1)), path.last(), Document.MIME_TYPE_DIR)
    }

    override fun mkdirs(path: List<String>): Unit = synchronized(LOCK) {
        val whole = find(path)
        if (whole != null) { if (!whole.entry.dir) throw FastError("exists"); return }
        for (n in 1..path.size) {
            val d = find(path.subList(0, n))
            if (d == null) create(need(path.subList(0, n - 1)), path[n - 1], Document.MIME_TYPE_DIR)
            else if (!d.entry.dir) throw FastError("exists")
        }
    }

    override fun delete(path: List<String>): Unit = synchronized(LOCK) { remove(need(path).id) }

    override fun rename(from: List<String>, to: List<String>): Unit = synchronized(LOCK) {
        val a = need(from)
        val fromDir = from.dropLast(1)
        val toDir = to.dropLast(1)
        if (to.size > from.size && to.subList(0, from.size) == from) throw FastError("badpath")
        val sameButCase = fromDir == toDir && from.last().equals(to.last(), true)
        if (!sameButCase && find(to) != null) throw FastError("exists")
        var id = a.id
        if (fromDir != toDir) {
            val target = need(toDir)
            if (find(toDir + from.last()) != null) throw FastError("exists")
            id = DocumentsContract.getDocumentId(ask { DocumentsContract.moveDocument(cr, uri(id), uri(need(fromDir).id), uri(target.id)) } ?: throw IOException("move"))
        }
        if (from.last() != to.last()) named(id, to.last())
        if (!a.entry.dir) times.put("$tree\n${need(to).id}", a.entry.size, a.entry.mtime, stamp(to))
    }

    /** Premenuje a overí, že meno je presne také; inak vráti pôvodné. */
    private fun named(id: String, name: String): String {
        val before = query(uri(id)).firstOrNull()?.entry?.name ?: throw FastError("notfound")
        val u = ask { DocumentsContract.renameDocument(cr, uri(id), name) }
        val now = if (u == null) id else DocumentsContract.getDocumentId(u)
        val got = query(uri(now)).firstOrNull()?.entry?.name
        if (got == name) return now
        try { ask { DocumentsContract.renameDocument(cr, uri(now), before) } } catch (_: IOException) {} catch (_: FastError) {}
        throw FastError(if (got?.length == name.length) "badpath" else "exists")
    }

    override fun free(): Long {
        if (!local) return -1
        val volume = root.substringBefore(':')
        val dir = if (volume == "primary") Environment.getExternalStorageDirectory() else File("/storage/$volume")
        return dir.usableSpace.takeIf { it > 0 } ?: -1
    }

    override fun partLength(dir: List<String>, part: String, size: Long): Long {
        val d = find(dir + part) ?: return 0
        if (!d.entry.dir && d.entry.size <= size) return d.entry.size
        remove(d.id)
        return 0
    }

    override fun openPart(dir: List<String>, part: String): Sink {
        val id = synchronized(LOCK) { find(dir + part)?.id ?: create(need(dir), part, "application/octet-stream") }
        times.part("$tree\n$id")
        val fd = ask { cr.openFileDescriptor(uri(id), "rw") } ?: throw IOException("open")
        val out = FileOutputStream(fd.fileDescriptor)
        return object : Sink {
            override val length = fd.statSize
            init { out.channel.position(length) }
            override fun write(buf: ByteArray, len: Int) = out.write(buf, 0, len)
            override fun close() = fd.close()
        }
    }

    override fun dropPart(dir: List<String>, part: String) { try { find(dir + part)?.let { remove(it.id) } } catch (_: IOException) {} catch (_: FastError) {} }

    override fun commit(dir: List<String>, part: String, name: String, mtime: Long, replace: Boolean): Unit = synchronized(LOCK) {
        val p = need(dir + part)
        val old = find(dir + name)
        if (old != null && (!replace || old.entry.dir)) throw FastError("exists")
        if (old == null) named(p.id, name) else {
            // SAF nevie nahradiť jedným krokom: starý súbor sa odloží a zmaže, až keď je nový na mieste.
            val aside = named(old.id, part.replace(".wfs-", ".wfs-old-"))
            try { named(p.id, name) } catch (e: Exception) { named(aside, old.entry.name); throw e }
            remove(aside)
        }
        val now = need(dir + name)
        times.put("$tree\n${now.id}", now.entry.size, mtime, stamp(dir + name))
    }

    /** Skutočný čas podľa systému, bez opravy z [times]. */
    private fun stamp(path: List<String>): Long {
        val id = need(path).id
        return ask { cr.query(uri(id), arrayOf(Document.COLUMN_LAST_MODIFIED), null, null, null)?.use { c -> if (c.moveToFirst()) Math.floorDiv(c.getLong(0), 1000L) else 0L } } ?: 0L
    }

    /** Celý strom by sa cez SAF prechádzal dlho, zmažú sa len čiastočné súbory, o ktorých appka vie. */
    override fun cleanParts(olderThanSec: Long) {
        for (key in times.oldParts("$tree\n", olderThanSec)) {
            val id = key.substringAfter('\n')
            try { if (query(uri(id)).firstOrNull()?.entry?.name?.let(Paths::isPart) == true) remove(id) } catch (_: IOException) {} catch (_: FastError) {}
        }
    }

    companion object { private val LOCK = Any() }
}

/** Čítanie cez deskriptor od iného poskytovateľa; posun funguje aj tam, kde sa nedá skákať. */
class FdReader(private val fd: ParcelFileDescriptor, override val size: Long, override val mtime: Long) : Reader {
    private val input = FileInputStream(fd.fileDescriptor)
    override fun seek(offset: Long) {
        try { input.channel.position(offset); return } catch (_: IOException) {}
        var left = offset
        val b = ByteArray(65536)
        while (left > 0) { val n = input.read(b, 0, minOf(left, b.size.toLong()).toInt()); if (n < 0) throw IOException("short"); left -= n }
    }
    override fun read(buf: ByteArray, off: Int, len: Int) = input.read(buf, off, len)
    override fun close() = fd.close()
}

/** Časy súborov prijatých cez SAF a zoznam rozrobených. Riadky: druh, veľkosť, čas v systéme, správny čas, kľúč. */
class Times(private val file: File) {
    private class Row(val size: Long, val real: Long, val wanted: Long)
    private val rows = HashMap<String, Row>()
    private val parts = HashMap<String, Long>()

    init {
        var lines = 0
        if (file.exists()) file.forEachLine { l ->
            lines++
            val p = l.split('\t', limit = 5)
            val key = p.getOrNull(4)?.replace('\u0001', '\n') ?: return@forEachLine
            if (p[0] == "p") parts[key] = p[3].toLongOrNull() ?: 0 else rows[key] = Row(p[1].toLongOrNull() ?: -1, p[2].toLongOrNull() ?: 0, p[3].toLongOrNull() ?: 0)
        }
        if (lines > 2 * (rows.size + parts.size) + 1000) rewrite()
    }

    private fun line(kind: String, a: Long, b: Long, c: Long, key: String) = "$kind\t$a\t$b\t$c\t${key.replace('\n', '\u0001')}\n"
    private fun rewrite() = file.writeText(buildString {
        rows.forEach { (k, r) -> append(line("t", r.size, r.real, r.wanted, k)) }
        parts.forEach { (k, t) -> append(line("p", 0, 0, t, k)) }
    })

    @Synchronized fun get(key: String, size: Long, real: Long): Long = rows[key]?.takeIf { it.size == size && it.real == real }?.wanted ?: real

    @Synchronized fun put(key: String, size: Long, wanted: Long, real: Long) {
        if (real == wanted) { rows.remove(key); return }
        rows[key] = Row(size, real, wanted)
        file.appendText(line("t", size, real, wanted, key))
    }

    @Synchronized fun part(key: String) {
        val now = System.currentTimeMillis() / 1000
        if (parts.put(key, now) == null) file.appendText(line("p", 0, 0, now, key))
    }

    @Synchronized fun oldParts(tree: String, before: Long): List<String> {
        val old = parts.filter { it.key.startsWith(tree) && it.value < before }.keys.toList()
        if (old.isNotEmpty()) { parts.keys.removeAll(old.toSet()); rewrite() }
        return old
    }
}
