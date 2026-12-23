package app.wifishare

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorSpace
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Build
import android.util.LruCache
import android.util.Size
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import app.wifishare.engine.FastError
import app.wifishare.engine.Fs
import app.wifishare.engine.Item
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.nio.ByteBuffer
import kotlin.math.max
import kotlin.math.roundToInt

private const val MB = 1L shl 20

/** Náhľady vlastných obrázkov pre druhé zariadenie (PROTOCOL, časť 11). */
object Pictures {
    /** Všetky zariadenia spolu, pamäť telefónu je len jedna. */
    private val turn = java.util.concurrent.Semaphore(2, true)

    /** JPEG s dlhšou stranou najviac [max], null = nedá sa. Volá sa z vlákna enginu. */
    fun make(ctx: Context, inbox: File, fs: Fs, path: List<String>, max: Int): ByteArray? {
        val e = (if (path.isEmpty()) null else fs.stat(path)) ?: return null
        if (e.dir || e.size !in 1..100_000_000L) return null
        turn.acquire()
        try {
            val b = if (fs is SafFs) {
                val uri = fs.document(path)
                // Otvorenie by súbor z cloudu celý stiahlo, preto mimo telefónu len to, čo dá poskytovateľ.
                if (!fs.local) provided(ctx, uri, max) ?: return null
                else decode(ImageDecoder.createSource(ctx.contentResolver, uri), max) { ctx.contentResolver.openInputStream(uri) }
            } else {
                val f = File(inbox, path.joinToString("/"))            // cestu už overil stat()
                decode(ImageDecoder.createSource(f), max) { f.inputStream() }
            }
            return try { jpeg(b) } finally { b.recycle() }
        } catch (_: IOException) { return null } catch (_: FastError) { return null } catch (_: RuntimeException) { return null } catch (_: OutOfMemoryError) { return null }
        finally { turn.release() }
    }

    /** Náhľad od poskytovateľa, aby sa kvôli nemu nesťahoval celý súbor z cloudu. */
    private fun provided(ctx: Context, uri: Uri, max: Int): Bitmap? {
        val b = try { ctx.contentResolver.loadThumbnail(uri, Size(max, max), null) } catch (_: IOException) { return null } catch (_: RuntimeException) { return null }
        val k = max.toFloat() / max(b.width, b.height)
        if (k >= 1) return b
        return Bitmap.createScaledBitmap(b, side(b.width, k), side(b.height, k), true).also { if (it !== b) b.recycle() }
    }

    private fun side(n: Int, k: Float) = max(1, (n * k).roundToInt())

    /** Zmenší už pri čítaní a otočí podľa EXIF, oboje robí ImageDecoder. */
    private fun decode(src: ImageDecoder.Source, max: Int, again: () -> java.io.InputStream?): Bitmap = ImageDecoder.decodeBitmap(src) { d, info, _ ->
        val w = info.size.width
        val h = info.size.height
        val area = w.toLong() * h
        if (area > 100_000_000) throw IllegalArgumentException("too big")
        if (area > 20_000_000 && again()?.use(::unpacksWhole) != false) throw IllegalArgumentException("too big at once")
        val k = max.toFloat() / max(w, h)
        if (k < 1) d.setTargetSize(side(w, k), side(h, k))
        d.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        d.setTargetColorSpace(ColorSpace.get(ColorSpace.Named.SRGB))
    }

    private fun jpeg(b: Bitmap): ByteArray? {
        if (Build.VERSION.SDK_INT >= 34) b.gainmap = null              // jas navyše z HDR by sa pribalil ako druhý obrázok
        val flat = if (!b.hasAlpha()) b else Bitmap.createBitmap(b.width, b.height, Bitmap.Config.ARGB_8888).also { Canvas(it).apply { drawColor(Color.WHITE); drawBitmap(b, 0f, 0f, null) } }
        try {
            for (q in intArrayOf(82, 60, 35)) {
                val out = ByteArrayOutputStream(32768)
                if (flat.compress(Bitmap.CompressFormat.JPEG, q, out) && out.size() <= 262_144) return out.toByteArray()
            }
            return null
        } finally { if (flat !== b) flat.recycle() }
    }
}

/** Náhľady z druhého zariadenia, len v pamäti. */
object Thumbs {
    private class Got(val image: ImageBitmap?)
    private val cache = object : LruCache<String, Got>((12 * MB).toInt()) {
        override fun sizeOf(key: String, value: Got) = 256 + (value.image?.let { it.width * it.height * 4 } ?: 0)
    }
    private val turn = Semaphore(2)
    /** Nedostupné zariadenie sa neskúša pre každý riadok znova. */
    @Volatile private var quiet = 0L

    private fun key(fp: String, path: String, i: Item) = "$fp\n$path\n${i.size}\n${i.mtime}"
    fun ready(fp: String, path: String, i: Item): ImageBitmap? = cache[key(fp, path, i)]?.image
    fun clear() = cache.evictAll()

    suspend fun load(fp: String, path: String, i: Item): ImageBitmap? {
        val key = key(fp, path, i)
        cache[key]?.let { return it.image }
        delay(150)                                                    // riadok, ktorý len prebehol okolo, si nič nepýta
        repeat(4) { n ->
            var code = ""
            turn.withPermit {
                if (System.currentTimeMillis() < quiet) return null
                val got = withContext(Dispatchers.IO) {
                    val g = try { Got(decode(Core.node.thumb(fp, path))) }
                    catch (e: FastError) { code = e.code; if (code == "notfound") Got(null) else null }
                    catch (_: IOException) { Got(null) } catch (_: RuntimeException) { Got(null) }
                    if (g != null) cache.put(key, g)                  // tu, aby sa nestratil, keď riadok medzitým odišiel
                    g
                }
                if (got != null) return got.image
                if (code != "busy") { if (code != "denied" && code != "badpath") quiet = System.currentTimeMillis() + 5000; return null }
            }
            delay(400L * (n + 1))
        }
        return null
    }

    /** Bajty sú cudzie: prejde len JPEG v sľúbenej veľkosti. */
    private fun decode(b: ByteArray): ImageBitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(b))) { d, info, _ ->
        if (info.mimeType != "image/jpeg" || info.size.width > 512 || info.size.height > 512) throw IllegalArgumentException("thumb")
        d.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
    }.asImageBitmap()
}