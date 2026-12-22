package app.wifishare.engine

import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.channels.FileChannel
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.FileAlreadyExistsException
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.NoSuchFileException
import java.nio.file.Path
import java.nio.file.StandardCopyOption
import java.nio.file.StandardOpenOption.READ
import java.nio.file.attribute.BasicFileAttributes
import java.nio.file.attribute.FileTime

class Entry(val name: String, val dir: Boolean, val size: Long, val mtime: Long)

interface Reader : AutoCloseable {
    val size: Long
    val mtime: Long
    fun seek(offset: Long)
    /** -1 = koniec. */
    fun read(buf: ByteArray, off: Int, len: Int): Int
}

interface Sink : AutoCloseable {
    val length: Long
    fun write(buf: ByteArray, len: Int)
}

/** Jeden zdieľaný priečinok. Cesty sú už overené časti pod jeho koreňom. Chyby sú [FastError] alebo IOException. */
interface Fs {
    fun stat(path: List<String>): Entry?
    /** Bez čiastočných súborov; odkazy len ak [links] a ak vedú dovnútra. */
    fun list(path: List<String>, links: Boolean = true): List<Entry>
    fun open(path: List<String>): Reader
    fun mkdir(path: List<String>)
    fun mkdirs(path: List<String>)
    fun delete(path: List<String>)
    fun rename(from: List<String>, to: List<String>)
    /** Voľné miesto, -1 = nevie sa. */
    fun free(): Long
    /** Dĺžka čiastočného súboru; dlhší než [size] zmaže. */
    fun partLength(dir: List<String>, part: String, size: Long): Long
    fun openPart(dir: List<String>, part: String): Sink
    fun dropPart(dir: List<String>, part: String)
    /** Dokončí súbor. Bez [replace] zlyhá s `exists`, ak tam medzitým niečo pribudlo. */
    fun commit(dir: List<String>, part: String, name: String, mtime: Long, replace: Boolean)
    fun cleanParts(olderThanSec: Long)
}

/** Priamy prístup k súborom. */
class FileFs(private val root: File, private val forbidden: String = "", private val saved: (File) -> Unit = {}) : Fs {
    @Volatile private var known: Pair<Path, Long>? = null
    /** Vyriešenie cesty je pri tisícoch malých súborov najdrahší krok, sekundu platí to isté. */
    private val rootReal: Path? get() {
        known?.let { (p, at) -> if (nowMs() - at < 1000) return p }
        return try { root.toPath().toRealPath().also { known = it to nowMs() } } catch (_: IOException) { null }
    }

    /** Cesta, ktorej rodič po vyriešení odkazov ostáva v priečinku. Posledná časť sa nesleduje. */
    private fun at(path: List<String>): Path {
        val real = rootReal ?: throw FastError("notfound")
        if (path.isEmpty()) return real
        val p = path.fold(real) { a, b -> a.resolve(b) }
        val parent = if (path.size == 1) real else try { p.parent.toRealPath() } catch (_: IOException) { throw FastError("notfound") }
        if (!parent.startsWith(real)) throw FastError("notfound")
        val at = parent.resolve(path.last())
        // Windows pozná súbor aj pod krátkym menom 8.3, čiastočný súbor sa ním nesmie dať otvoriť.
        if (Paths.windows && '~' in path.last() && try { Paths.isPart(at.toRealPath(NOFOLLOW_LINKS).fileName.toString()) } catch (_: IOException) { false }) throw FastError("notfound")
        return at
    }

    /** Priečinok, ktorý ešte nemusí celý existovať, ale nesmie viesť cez odkaz von. */
    private fun checkInside(dir: List<String>) {
        for (n in 1..dir.size) {
            val p = at(dir.subList(0, n))
            if (attrs(p) == null) return
            if (follow(p) == null) throw FastError("badpath")
        }
    }

    private fun attrs(p: Path): BasicFileAttributes? =
        try { Files.readAttributes(p, BasicFileAttributes::class.java, NOFOLLOW_LINKS) } catch (_: IOException) { null }

    private fun isLink(a: BasicFileAttributes) = a.isSymbolicLink || a.isOther

    /** Atribúty cieľa, null ak neexistuje alebo odkaz vedie von. */
    private fun follow(p: Path): BasicFileAttributes? {
        val a = attrs(p) ?: return null
        if (!isLink(a)) return a
        return try {
            val real = p.toRealPath()
            if (real.startsWith(rootReal ?: return null)) Files.readAttributes(real, BasicFileAttributes::class.java) else null
        } catch (_: IOException) { null }
    }

    private fun entry(name: String, a: BasicFileAttributes) =
        Entry(name, a.isDirectory, if (a.isDirectory) 0 else a.size(), Math.floorDiv(a.lastModifiedTime().toMillis(), 1000L))

    private fun creatable(name: String) { if (name.any { it in forbidden }) throw FastError("badpath") }

    override fun stat(path: List<String>): Entry? {
        val p = try { at(path) } catch (e: FastError) { return null }
        val a = follow(p) ?: return null
        return if (a.isDirectory || a.isRegularFile) entry(path.lastOrNull() ?: "", a) else null
    }

    override fun list(path: List<String>, links: Boolean): List<Entry> {
        val p = at(path)
        val a = follow(p) ?: throw FastError("notfound")
        if (!a.isDirectory || !links && path.isNotEmpty() && attrs(p)?.let(::isLink) == true) throw FastError("notfound")
        val out = ArrayList<Entry>()
        Files.newDirectoryStream(p).use { d ->
            for (c in d) {
                val name = c.fileName.toString()
                if (Paths.isPart(name)) continue
                val own = attrs(c) ?: continue
                val x = if (!isLink(own)) own else if (links) follow(c) ?: continue else continue
                if (x.isDirectory || x.isRegularFile) out.add(entry(name, x))
            }
        }
        return out
    }

    override fun open(path: List<String>): Reader {
        val p = at(path)
        val a = follow(p)
        if (a == null || !a.isRegularFile) throw FastError("notfound")
        val ch = try { FileChannel.open(p, READ) } catch (_: IOException) { throw FastError("notfound") }
        return object : Reader {
            override val size = ch.size()
            override val mtime = Math.floorDiv(a.lastModifiedTime().toMillis(), 1000L)
            private val stream = java.nio.channels.Channels.newInputStream(ch)
            override fun seek(offset: Long) { ch.position(offset) }
            override fun read(buf: ByteArray, off: Int, len: Int) = stream.read(buf, off, len)
            override fun close() = ch.close()
        }
    }

    override fun mkdir(path: List<String>) {
        creatable(path.last())
        val p = at(path)
        try { Files.createDirectory(p) } catch (_: FileAlreadyExistsException) { throw FastError("exists") }
    }

    override fun mkdirs(path: List<String>) {
        for (n in 1..path.size) {
            val sub = path.subList(0, n)
            val p = at(sub)
            val a = follow(p)
            if (a != null && a.isDirectory) continue
            if (attrs(p) != null) throw FastError("exists")
            creatable(sub.last())
            try { Files.createDirectory(p) } catch (_: FileAlreadyExistsException) {}
        }
    }

    override fun delete(path: List<String>) {
        val p = at(path)
        val a = attrs(p) ?: throw FastError("notfound")
        remove(p, a)
    }

    private fun remove(p: Path, a: BasicFileAttributes) {
        if (a.isDirectory && !isLink(a)) Files.newDirectoryStream(p).use { d -> for (c in d) attrs(c)?.let { remove(c, it) } }
        try { Files.delete(p) } catch (_: NoSuchFileException) {}
    }

    override fun rename(from: List<String>, to: List<String>) {
        creatable(to.last())
        val a = at(from)
        val b = at(to)
        val own = attrs(a) ?: throw FastError("notfound")
        if (own.isDirectory && b.startsWith(a) && b != a) throw FastError("badpath")
        if (attrs(b) != null) {
            if (a != b && Files.isSameFile(a, b) && a.fileName.toString().equals(b.fileName.toString(), true)) {
                if (!a.toFile().renameTo(b.toFile())) throw IOException()      // len iná veľkosť písmen
                return
            }
            throw FastError("exists")
        }
        if (own.isDirectory) Files.move(a, b) else moveNew(a, b)
    }

    /**
     * Presun, ktorý nič neprepíše. Na Windows to stráži systém; inde sa meno najprv výlučne
     * zaberie prázdnym súborom, lebo rename() by cudzí súbor ticho nahradil.
     */
    private fun moveNew(a: Path, b: Path) {
        if (Paths.windows) {
            try { Files.move(a, b) } catch (_: FileAlreadyExistsException) { throw FastError("exists") }
            return
        }
        try { Files.createFile(b) } catch (_: FileAlreadyExistsException) { throw FastError("exists") }
        try { Files.move(a, b, StandardCopyOption.ATOMIC_MOVE) } catch (e: IOException) { Files.deleteIfExists(b); throw e }
    }

    override fun free(): Long = root.usableSpace.takeIf { it > 0 } ?: -1

    override fun partLength(dir: List<String>, part: String, size: Long): Long {
        checkInside(dir)
        val p = try { at(dir + part) } catch (_: FastError) { return 0 }
        val a = attrs(p) ?: return 0
        if (a.isRegularFile && a.size() <= size) return a.size()
        remove(p, a)
        return 0
    }

    override fun openPart(dir: List<String>, part: String): Sink {
        val f = RandomAccessFile(at(dir + part).toFile(), "rw")
        return object : Sink {
            override val length = f.length()
            init { f.seek(length) }
            override fun write(buf: ByteArray, len: Int) = f.write(buf, 0, len)
            override fun close() = f.close()
        }
    }

    override fun dropPart(dir: List<String>, part: String) { try { Files.deleteIfExists(at(dir + part)) } catch (_: Exception) {} }

    override fun commit(dir: List<String>, part: String, name: String, mtime: Long, replace: Boolean) {
        creatable(name)
        val a = at(dir + part)
        val b = at(dir + name)
        val time = FileTime.fromMillis(mtime * 1000)
        Files.setLastModifiedTime(a, time)
        if (!replace) moveNew(a, b) else {
            if (attrs(b)?.isDirectory == true) throw FastError("exists")
            try { Files.move(a, b, StandardCopyOption.ATOMIC_MOVE) }
            catch (_: AtomicMoveNotSupportedException) { Files.move(a, b, StandardCopyOption.REPLACE_EXISTING) }
        }
        // Zdieľané úložisko Androidu čas pri premenovaní zahodí, ale do prvého čítania ukazuje starý. Overiť sa to nedá, len nastaviť znova.
        if (!Paths.windows) Files.setLastModifiedTime(b, time)
        saved(b.toFile())
    }

    override fun cleanParts(olderThanSec: Long) { rootReal?.let { clean(it, olderThanSec * 1000, 0) } }

    private fun clean(d: Path, before: Long, depth: Int) {
        if (depth > 64) return
        try {
            Files.newDirectoryStream(d).use { s ->
                for (c in s) {
                    val a = attrs(c) ?: continue
                    if (isLink(a)) continue
                    if (a.isDirectory) clean(c, before, depth + 1)
                    else if (Paths.isPart(c.fileName.toString()) && a.lastModifiedTime().toMillis() < before) Files.deleteIfExists(c)
                }
            }
        } catch (_: IOException) {}
    }
}
